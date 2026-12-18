#!/usr/bin/env python3
"""Check what a buyer sees on the ZeroClick storefront for every catalog route.

Read-only and free. The script fetches the public storefront spec and manifest,
then sends unpaid, unsigned probes. It never pays, never creates an agent
identity and never sends a signed or authenticated request: the only headers it
sends are Accept, Content-Type and User-Agent.

Routes, services, meters, prices and probes come from a JSON config
(default: zeroclick-storefront-check.json next to this file). Each route is
either "published" (every check must pass) or "pending" (reported as not
published yet, never a failure).

The pod checks run only when --pod is given. Pass the pod base URL on the
command line; it is not stored in the config.

Exit codes: 0 when every check on published routes passes, 1 when one fails,
2 when the config is invalid or the storefront spec or manifest cannot be read.

Not covered: the priced 402 and a paid call, which need a registered agent
credential (https://agents.machina.gg/auth.md).
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable

DEFAULT_CONFIG = Path(__file__).resolve().with_name("zeroclick-storefront-check.json")
HEADERS = {"Accept": "application/json", "User-Agent": "machina-storefront-check/1"}
METHODS = ("GET", "POST")
MAX_BYTES = 10 * 1024 * 1024

# fetch(method, url, body) -> (status or None, response text, transport error or None)
Fetch = Callable[[str, str, Any], "tuple[int | None, str, str | None]"]


class ConfigError(ValueError):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def http_fetch(timeout: float) -> Fetch:
    opener = urllib.request.build_opener(_NoRedirect)

    def fetch(method: str, url: str, body: Any) -> tuple[int | None, str, str | None]:
        if method not in METHODS:
            raise ValueError(f"method not allowed: {method}")
        headers = dict(HEADERS)
        data = None
        if method == "POST":
            data = json.dumps({} if body is None else body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with opener.open(request, timeout=timeout) as response:
                return (
                    response.status,
                    response.read(MAX_BYTES).decode("utf-8", "replace"),
                    None,
                )
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, exc.read(MAX_BYTES).decode("utf-8", "replace"), None
        except (urllib.error.URLError, OSError, ValueError) as exc:
            return None, "", str(getattr(exc, "reason", exc))

    return fetch


def base_url(value: Any, name: str) -> str:
    if not isinstance(value, str):
        raise ConfigError(f"{name} must be a URL")
    parts = urllib.parse.urlsplit(value)
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.username
        or parts.password
        or parts.query
        or parts.fragment
        or parts.path not in ("", "/")
    ):
        raise ConfigError(f"{name} must be a bare https base URL, got {value!r}")
    return value.rstrip("/")


def load_config(path: Path) -> dict[str, Any]:
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError(f"cannot read config {path}: {exc}") from exc
    if not isinstance(config, dict):
        raise ConfigError("config must be a JSON object")
    config["storefront"] = base_url(config.get("storefront"), "storefront")
    config["upstream"] = base_url(config.get("upstream"), "upstream")
    gate = config.get("storefront_gate")
    if not isinstance(gate, dict) or "status" not in gate:
        raise ConfigError("storefront_gate needs an expected status")
    services = config.get("services")
    if not isinstance(services, dict) or not services:
        raise ConfigError("services must be a non-empty object")
    for slug, service in services.items():
        price = service.get("price_usd") if isinstance(service, dict) else None
        if not isinstance(service, dict) or not (
            price is None or _decimal(price) is not None
        ):
            raise ConfigError(
                f"service {slug}: price_usd must be a decimal string or null"
            )
    routes = config.get("routes")
    if not isinstance(routes, list) or not routes:
        raise ConfigError("routes must be a non-empty list")
    seen = set()
    for route in routes:
        if not isinstance(route, dict):
            raise ConfigError(f"every route must be an object, got {route!r}")
        key = (route.get("method"), route.get("path"))
        if route.get("status") not in ("published", "pending"):
            raise ConfigError(f"route {key}: status must be published or pending")
        if route.get("method") not in METHODS or not str(
            route.get("path", "")
        ).startswith("/"):
            raise ConfigError(
                f"route {key}: needs method GET or POST and a path starting with /"
            )
        if route.get("service") not in services:
            raise ConfigError(f"route {key}: unknown service {route.get('service')!r}")
        if key in seen:
            raise ConfigError(f"route {key} is listed twice")
        seen.add(key)
        if (
            route["status"] == "published"
            and route.get("meter")
            and services[route["service"]].get("price_usd") is None
        ):
            raise ConfigError(
                f"route {key}: a published metered route needs a service price"
            )
    probes = config.setdefault("probes", [])
    if not isinstance(probes, list):
        raise ConfigError("probes must be a list")
    for probe in probes:
        if not isinstance(probe, dict):
            raise ConfigError(f"every probe must be an object, got {probe!r}")
        if probe.get("target") not in ("upstream", "pod"):
            raise ConfigError(
                f"probe {probe.get('label')!r}: target must be upstream or pod"
            )
        if probe.get("method") not in METHODS or not str(
            probe.get("path", "")
        ).startswith("/"):
            raise ConfigError(
                f"probe {probe.get('label')!r}: needs method GET or POST and a path"
            )
        if not isinstance(probe.get("expect"), dict) or "status" not in probe["expect"]:
            raise ConfigError(f"probe {probe.get('label')!r}: needs an expected status")
    return config


def _decimal(value: Any) -> Decimal | None:
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _json(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return None


def _lookup(doc: Any, dotted: str) -> tuple[bool, Any]:
    for part in dotted.split("."):
        if not isinstance(doc, dict) or part not in doc:
            return False, None
        doc = doc[part]
    return True, doc


def _same(actual: Any, expected: Any) -> bool:
    if isinstance(expected, bool) or isinstance(actual, bool):
        return type(actual) is type(expected) and actual == expected
    return actual == expected


def matches(status: int | None, text: str, expect: dict[str, Any]) -> bool:
    if status != expect["status"]:
        return False
    doc = _json(text)
    for key, want in expect.get("json", {}).items():
        found, value = _lookup(doc, key)
        if not found or not _same(value, want):
            return False
    for key, prefix in expect.get("json_prefix", {}).items():
        found, value = _lookup(doc, key)
        if not found or not isinstance(value, str) or not value.startswith(prefix):
            return False
    return True


def _got(status: int | None, text: str, error: str | None) -> str:
    if status is None:
        return f"got no response: {error}"
    doc = _json(text)
    code = doc.get("error") if isinstance(doc, dict) else None
    return f"got {status}" + (f" {code}" if isinstance(code, str) else "")


class Report:
    def __init__(self, out) -> None:
        self.out = out
        self.failed = 0
        self.passed = 0
        self.skipped = 0

    def section(self, title: str) -> None:
        print(f"--- {title}", file=self.out)

    def check(self, label: str, ok: bool) -> None:
        if ok:
            self.passed += 1
        else:
            self.failed += 1
        print(("  PASS  " if ok else "  FAIL  ") + label, file=self.out)

    def line(self, tag: str, label: str) -> None:
        if tag == "SKIP":
            self.skipped += 1
        print(f"  {tag:<4}  {label}", file=self.out)


def run(
    config: dict[str, Any], fetch: Fetch, pod: str | None = None, out=sys.stdout
) -> int:
    report = Report(out)
    storefront = config["storefront"]
    documents = {}
    for name in ("openapi.json", "manifest.json"):
        status, text, error = fetch("GET", f"{storefront}/{name}", None)
        doc = _json(text) if status == 200 else None
        if not isinstance(doc, dict):
            print(
                f"cannot read {storefront}/{name} ({_got(status, text, error)})",
                file=out,
            )
            return 2
        documents[name] = doc
    spec, manifest = documents["openapi.json"], documents["manifest.json"]
    paths = spec.get("paths") if isinstance(spec.get("paths"), dict) else {}
    listed = {
        (method.upper(), path)
        for path, item in paths.items()
        if isinstance(item, dict)
        for method in item
        if method.upper() in METHODS
    }
    routes = config["routes"]
    published = [r for r in routes if r["status"] == "published"]
    pending = [r for r in routes if r["status"] == "pending"]

    report.section(
        f"the catalog the buyer sees ({len(paths)} paths in the storefront spec)"
    )
    for route in published:
        report.check(
            f"storefront spec lists {route['method']} {route['path']}",
            (route["method"], route["path"]) in listed,
        )

    services = {
        s.get("slug"): s for s in manifest.get("services", []) if isinstance(s, dict)
    }
    plans = [p for p in manifest.get("plans", []) if isinstance(p, dict)]
    sold = sorted({r["service"] for r in published if r.get("meter")})
    for slug in sold:
        want = sorted(
            {r["meter"] for r in published if r["service"] == slug and r.get("meter")}
        )
        service = services.get(slug)
        if service is None:
            report.check(
                f"manifest sells {slug} on meters {', '.join(want)} (service missing)",
                False,
            )
        else:
            got = sorted(
                m.get("key") for m in service.get("meters", []) if isinstance(m, dict)
            )
            report.check(
                f"manifest sells {slug} on meters {', '.join(want)}"
                + (
                    ""
                    if got == want
                    else f" (found {', '.join(map(str, got)) or 'none'})"
                ),
                got == want,
            )
        price = config["services"][slug]["price_usd"]
        if not plans:
            report.check(
                f"manifest prices {slug} at USD {price} (no plans in the manifest)",
                False,
            )
        for plan in plans:
            values = [
                p.get("priceUsd")
                for p in plan.get("prices", [])
                if isinstance(p, dict) and p.get("serviceSlug") == slug
            ]
            ok = bool(values) and all(_decimal(v) == _decimal(price) for v in values)
            report.check(
                f"plan {plan.get('slug')} prices {slug} at USD {price} ({values or 'no price'})",
                ok,
            )

    report.section("the identity gate in front of pricing (storefront, unsigned)")
    gate = config["storefront_gate"]
    for route in published:
        body = route.get("body", {}) if route["method"] == "POST" else None
        status, text, error = fetch(route["method"], storefront + route["path"], body)
        report.check(
            f"{route['method']} {route['path']} is gated, not missing ({_got(status, text, error)})",
            matches(status, text, gate),
        )

    bases = {"upstream": config["upstream"], "pod": pod}
    for target, title in (
        ("upstream", "the upstream the ZeroClick importer probes (unsigned)"),
        ("pod", "our own pod, behind it (unsigned)"),
    ):
        probes = [p for p in config["probes"] if p["target"] == target]
        if not probes:
            continue
        report.section(title)
        for probe in probes:
            if bases[target] is None:
                report.line("SKIP", f"{probe['label']} (no --pod given)")
                continue
            body = probe.get("body", {}) if probe["method"] == "POST" else None
            status, text, error = fetch(
                probe["method"], bases[target] + probe["path"], body
            )
            report.check(
                f"{probe['label']} ({_got(status, text, error)})",
                matches(status, text, probe["expect"]),
            )

    report.section("expected not published yet (never a failure)")
    for route in pending:
        if (route["method"], route["path"]) in listed:
            report.line(
                "NOTE",
                f"{route['method']} {route['path']} is now in the storefront spec: mark it published in the config",
            )
        else:
            report.line(
                "WAIT", f"{route['method']} {route['path']} is not published yet"
            )
    known = {(r["method"], r["path"]) for r in routes}
    for method, path in sorted(listed - known):
        report.line(
            "INFO", f"storefront spec lists {method} {path}, which is not in the config"
        )

    print(file=out)
    if report.failed:
        print(
            f"NOT YET: {report.failed} of {report.passed + report.failed} checks failed, see the FAIL lines",
            file=out,
        )
    else:
        print(f"ALL GOOD: {report.passed} checks passed", file=out)
    if report.skipped:
        print(f"{report.skipped} pod checks skipped: pass --pod to run them", file=out)
    return 1 if report.failed else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_CONFIG,
        help="routes, services, meters, prices and probes",
    )
    parser.add_argument(
        "--pod", help="pod base URL (https); pod checks are skipped without it"
    )
    parser.add_argument(
        "--timeout", type=float, default=30.0, help="seconds per request (default 30)"
    )
    args = parser.parse_args(argv)
    if not args.timeout > 0:
        parser.error("--timeout must be greater than 0")
    try:
        config = load_config(args.config)
        pod = base_url(args.pod, "--pod") if args.pod is not None else None
    except ConfigError as exc:
        print(exc, file=sys.stderr)
        return 2
    return run(config, http_fetch(args.timeout), pod)


if __name__ == "__main__":
    sys.exit(main())
