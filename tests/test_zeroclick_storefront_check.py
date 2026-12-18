import copy
import importlib.util
import io
import json
import threading
import unittest
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check = _load("storefront_check", REPO / "scripts/zeroclick-storefront-check.py")
builder = _load("storefront_check_builder", REPO / "scripts/build_sports_catalog.py")
DOCS = REPO / "agent-templates/world-cup-intelligence/docs"
STORE = "https://agents.machina.gg"
API = "https://api.machina.gg"
POD = "https://pod.example.test"


def config():
    return check.load_config(check.DEFAULT_CONFIG)


def published(cfg):
    return [r for r in cfg["routes"] if r["status"] == "published"]


class FakeStorefront:
    """The live picture today: everything published except POST /markets/v1/analyze in the spec."""

    def __init__(self, cfg, listed_analyze=False):
        self.cfg = cfg
        self.calls = []
        paths = {}
        for route in published(cfg):
            if route["path"] == "/markets/v1/analyze" and not listed_analyze:
                continue
            paths.setdefault(route["path"], {})[route["method"].lower()] = {
                "responses": {}
            }
        services = {}
        for route in published(cfg):
            if route.get("meter"):
                services.setdefault(route["service"], set()).add(route["meter"])
        self.spec = {"openapi": "3.1.0", "paths": paths}
        self.manifest = {
            "services": [
                {"slug": slug, "meters": [{"key": m} for m in sorted(meters)]}
                for slug, meters in services.items()
            ],
            "plans": [
                {
                    "slug": plan,
                    "prices": [
                        {
                            "serviceSlug": slug,
                            "priceUsd": cfg["services"][slug]["price_usd"] + "0000",
                        }
                        for slug in services
                    ],
                }
                for plan in ("starter", "growth")
            ],
        }
        self.responses = {}
        for route in published(cfg):
            self.responses[(route["method"], STORE + route["path"])] = (
                401,
                {"error": "bearer_required"},
            )
        unsigned = {"error": "zeroclick_signature_required"}
        self.responses[("POST", API + "/markets/v1/link-snapshot")] = (401, unsigned)
        self.responses[("POST", API + "/markets/v1/analyze")] = (
            401,
            dict(unsigned, billable=False),
        )
        self.responses[("GET", POD + "/markets/v1/link-snapshot")] = (
            200,
            {
                "contract": "sports-market-link-snapshot/2",
                "price": {"amount": "0.05"},
                "price_status": "approved",
            },
        )
        self.responses[("POST", POD + "/markets/v1/link-snapshot")] = (401, unsigned)
        self.responses[("POST", POD + "/markets/v1/analyze")] = (
            401,
            dict(unsigned, billable=False),
        )

    def __call__(self, method, url, body):
        self.calls.append((method, url, body))
        if url == STORE + "/openapi.json":
            return 200, json.dumps(self.spec), None
        if url == STORE + "/manifest.json":
            return 200, json.dumps(self.manifest), None
        status, doc = self.responses.get((method, url), (404, {"error": "not_found"}))
        return status, json.dumps(doc), None


def run(cfg, fake, pod=POD):
    out = io.StringIO()
    code = check.run(cfg, fake, pod, out)
    return code, out.getvalue()


def lines(output, tag):
    return [
        line.strip()[len(tag) :].strip()
        for line in output.splitlines()
        if line.strip().startswith(tag + " ")
    ]


class ConfigMatchesSources(unittest.TestCase):
    def test_world_cup_routes_match_the_live_import_source(self):
        spec = json.loads((DOCS / "openapi-zeroclick-combined.json").read_text())
        expected = set()
        for path, item in spec["paths"].items():
            if not path.startswith("/world-cup/v1/"):
                continue
            for method, op in item.items():
                (rate,) = op["x-payment-info"]["rates"]
                expected.add(
                    (
                        method.upper(),
                        path,
                        rate["service"],
                        rate["meter"],
                        Decimal(rate["priceUsd"]),
                    )
                )
        cfg = config()
        got = {
            (
                r["method"],
                r["path"],
                r["service"],
                r["meter"],
                Decimal(cfg["services"][r["service"]]["price_usd"]),
            )
            for r in published(cfg)
            if r["path"].startswith("/world-cup/v1/")
        }
        self.assertEqual(len(expected), 11)
        self.assertEqual(got, expected)

    def test_market_routes_match_the_markets_import_source(self):
        spec = json.loads((DOCS / "openapi-zeroclick-markets.json").read_text())
        cfg = config()
        by_key = {(r["method"], r["path"]): r for r in cfg["routes"]}
        for path in ("/markets/v1/link-snapshot", "/markets/v1/analyze"):
            store = spec["paths"][path]["post"]["x-machina-storefront"]
            route = by_key[("POST", path)]
            self.assertEqual(route["status"], "published")
            self.assertEqual(route["service"], store["service_slug"])
            self.assertEqual(route["meter"], store["meter_slug"])
            self.assertEqual(
                Decimal(cfg["services"][route["service"]]["price_usd"]),
                Decimal(store["price"]["amount"]),
            )
        # The storefront spec does not list the anonymous GET discovery, so it is not a storefront route here.
        self.assertNotIn(("GET", "/markets/v1/link-snapshot"), by_key)

    def test_league_and_trend_routes_match_the_review_draft(self):
        doc = builder.build()
        cfg = config()
        by_key = {(r["method"], r["path"]): r for r in cfg["routes"]}
        drafted = [
            p for p in doc["paths"] if p.startswith(("/leagues/v1/", "/trends/v1/"))
        ]
        self.assertEqual(len(drafted), 8)
        for path in drafted:
            op = doc["paths"][path]["post"]
            route = by_key[("POST", path)]
            self.assertEqual(route["status"], "pending")
            rates = op["x-payment-info"].get("rates")
            if rates is None:
                self.assertEqual(op["x-payment-info"], {"access": "free"})
                self.assertIsNone(route["meter"])
                continue
            (rate,) = rates
            self.assertEqual(
                (route["service"], route["meter"]), (rate["service"], rate["meter"])
            )
            self.assertEqual(
                Decimal(cfg["services"][route["service"]]["price_usd"]),
                Decimal(rate["priceUsd"]),
            )

    def test_route_groups_named_by_the_task_are_covered(self):
        cfg = config()
        pending = {r["path"] for r in cfg["routes"] if r["status"] == "pending"}
        for prefix, count in (
            ("/leagues/v1/", 5),
            ("/trends/v1/", 3),
            ("/markets/v1/events", 4),
            ("/fantasy/v1/", 2),
        ):
            self.assertEqual(sum(p.startswith(prefix) for p in pending), count, prefix)
        self.assertEqual(len(published(cfg)), 13)

    def test_config_holds_no_pod_host_or_credentials(self):
        text = check.DEFAULT_CONFIG.read_text()
        cfg = json.loads(text)
        self.assertEqual({p["target"] for p in cfg["probes"]}, {"upstream", "pod"})
        self.assertNotIn("pod", cfg)
        for word in (
            "org.machina.gg",
            "token",
            "secret",
            'signature":',
            "authorization",
            "bearer ",
        ):
            self.assertNotIn(word, text.lower())


class TodayAndAfterImport(unittest.TestCase):
    def test_today_only_the_analyze_listing_fails(self):
        cfg = config()
        code, output = run(cfg, FakeStorefront(cfg))
        self.assertEqual(code, 1)
        self.assertEqual(
            lines(output, "FAIL"), ["storefront spec lists POST /markets/v1/analyze"]
        )
        self.assertEqual(len(lines(output, "WAIT")), 14)
        self.assertEqual(lines(output, "NOTE"), [])
        self.assertIn("NOT YET: 1 of", output)

    def test_after_import_everything_passes(self):
        cfg = config()
        code, output = run(cfg, FakeStorefront(cfg, listed_analyze=True))
        self.assertEqual(code, 0, output)
        self.assertEqual(lines(output, "FAIL"), [])
        self.assertIn("ALL GOOD", output)

    def test_a_pending_route_showing_up_is_a_note_not_a_failure(self):
        cfg = config()
        fake = FakeStorefront(cfg, listed_analyze=True)
        fake.spec["paths"]["/leagues/v1/get-schedule"] = {"post": {}}
        code, output = run(cfg, fake)
        self.assertEqual(code, 0, output)
        self.assertEqual(
            lines(output, "NOTE"),
            [
                "POST /leagues/v1/get-schedule is now in the storefront spec: mark it published in the config"
            ],
        )

    def test_unknown_spec_operations_are_reported(self):
        cfg = config()
        fake = FakeStorefront(cfg, listed_analyze=True)
        fake.spec["paths"]["/something/v1/new"] = {"post": {}, "parameters": []}
        code, output = run(cfg, fake)
        self.assertEqual(code, 0)
        self.assertEqual(
            lines(output, "INFO"),
            [
                "storefront spec lists POST /something/v1/new, which is not in the config"
            ],
        )

    def test_without_pod_the_pod_checks_are_skipped(self):
        cfg = config()
        fake = FakeStorefront(cfg, listed_analyze=True)
        code, output = run(cfg, fake, pod=None)
        self.assertEqual(code, 0)
        self.assertEqual(len(lines(output, "SKIP")), 3)
        self.assertIn("3 pod checks skipped", output)
        self.assertFalse(any(url.startswith(POD) for _, url, _ in fake.calls))

    def test_every_published_route_is_probed_unsigned_on_the_storefront(self):
        cfg = config()
        fake = FakeStorefront(cfg, listed_analyze=True)
        run(cfg, fake)
        probed = {
            (m, u)
            for m, u, _ in fake.calls
            if u.startswith(STORE) and not u.endswith(".json")
        }
        expected = {(r["method"], STORE + r["path"]) for r in published(cfg)}
        self.assertEqual(probed, expected)
        self.assertEqual(len(expected), 13)
        self.assertFalse(
            any(
                u.startswith(STORE + p)
                for _, u, _ in fake.calls
                for p in ("/leagues", "/trends", "/fantasy")
            )
        )


class Failures(unittest.TestCase):
    def setUp(self):
        self.cfg = config()
        self.fake = FakeStorefront(self.cfg, listed_analyze=True)

    def assertOnlyFailure(self, fragment):
        code, output = run(self.cfg, self.fake)
        failures = lines(output, "FAIL")
        self.assertEqual(code, 1, output)
        self.assertTrue(failures and all(fragment in f for f in failures), failures)
        return failures

    def test_wrong_price_on_one_plan(self):
        self.fake.manifest["plans"][1]["prices"][0]["priceUsd"] = "0.03"
        self.assertEqual(len(self.assertOnlyFailure("plan growth prices")), 1)

    def test_every_price_of_a_service_on_a_plan_must_match(self):
        self.fake.manifest["plans"][0]["prices"].append(
            {"serviceSlug": "match-context", "priceUsd": "0.02"}
        )
        self.assertEqual(
            len(self.assertOnlyFailure("plan starter prices match-context")), 1
        )

    def test_extra_meter_alone_fails(self):
        service = next(
            s for s in self.fake.manifest["services"] if s["slug"] == "forecasts"
        )
        service["meters"].append({"key": "surprise"})
        self.assertOnlyFailure("manifest sells forecasts")

    def test_right_error_with_wrong_status_fails(self):
        self.fake.responses[("POST", STORE + "/markets/v1/analyze")] = (
            403,
            {"error": "bearer_required"},
        )
        self.fake.responses[("POST", API + "/markets/v1/link-snapshot")] = (
            400,
            {"error": "zeroclick_signature_required"},
        )
        failures = lines(run(self.cfg, self.fake)[1], "FAIL")
        self.assertEqual(len(failures), 2, failures)

    def test_missing_price_on_a_plan(self):
        self.fake.manifest["plans"][0]["prices"] = [
            p
            for p in self.fake.manifest["plans"][0]["prices"]
            if p["serviceSlug"] != "forecasts"
        ]
        (failure,) = self.assertOnlyFailure("plan starter prices forecasts")
        self.assertIn("no price", failure)

    def test_manifest_without_plans(self):
        self.fake.manifest["plans"] = []
        self.assertEqual(len(self.assertOnlyFailure("no plans in the manifest")), 5)

    def test_meter_missing_or_extra(self):
        service = next(
            s for s in self.fake.manifest["services"] if s["slug"] == "match-context"
        )
        service["meters"] = service["meters"][1:] + [{"key": "surprise"}]
        (failure,) = self.assertOnlyFailure("manifest sells match-context")
        self.assertIn("found", failure)

    def test_service_missing_from_manifest(self):
        self.fake.manifest["services"] = [
            s for s in self.fake.manifest["services"] if s["slug"] != "market-analysis"
        ]
        self.assertOnlyFailure(
            "market-analysis on meters market_analysis (service missing)"
        )

    def test_world_cup_path_dropped_from_the_spec(self):
        del self.fake.spec["paths"]["/world-cup/v1/get-squads"]
        self.assertOnlyFailure("storefront spec lists POST /world-cup/v1/get-squads")

    def test_storefront_route_missing_instead_of_gated(self):
        self.fake.responses[("POST", STORE + "/world-cup/v1/resolve")] = (
            404,
            {"error": "not_found"},
        )
        (failure,) = self.assertOnlyFailure("POST /world-cup/v1/resolve is gated")
        self.assertIn("got 404 not_found", failure)

    def test_upstream_billable_must_be_false_not_falsy(self):
        self.fake.responses[("POST", API + "/markets/v1/analyze")] = (
            401,
            {"error": "zeroclick_signature_required", "billable": 0},
        )
        self.assertOnlyFailure("billable false")

    def test_upstream_without_billable_fails(self):
        self.fake.responses[("POST", API + "/markets/v1/analyze")] = (
            401,
            {"error": "zeroclick_signature_required"},
        )
        self.assertOnlyFailure("billable false")

    def test_pod_discovery_with_wrong_contract_or_price(self):
        doc = self.fake.responses[("GET", POD + "/markets/v1/link-snapshot")][1]
        for change in (
            {"contract": "other/1"},
            {"price": {"amount": "0.06"}},
            {"price_status": "pending"},
        ):
            self.fake.responses[("GET", POD + "/markets/v1/link-snapshot")] = (
                200,
                dict(doc, **change),
            )
            self.assertOnlyFailure("pod serves the Snapshot discovery")

    def test_pod_unreachable(self):
        fake = self.fake

        def broken(method, url, body):
            if url.startswith(POD):
                return None, "", "timed out"
            return fake(method, url, body)

        code, output = run(self.cfg, broken)
        self.assertEqual(code, 1)
        self.assertEqual(len(lines(output, "FAIL")), 3)
        self.assertIn("got no response: timed out", output)

    def test_unreadable_spec_or_manifest_exits_2(self):
        for name, response in (
            ("/openapi.json", (503, "{}", None)),
            ("/manifest.json", (200, "not json", None)),
            ("/manifest.json", (200, "[]", None)),
            ("/openapi.json", (None, "", "dns failure")),
        ):
            fake = self.fake

            def failing(method, url, body, name=name, response=response, fake=fake):
                return response if url == STORE + name else fake(method, url, body)

            code, output = run(self.cfg, failing)
            self.assertEqual(code, 2, (name, response))
            self.assertIn("cannot read " + STORE + name, output)


class ConfigValidation(unittest.TestCase):
    def write(self, cfg):
        import tempfile

        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
            json.dump(cfg, handle)
        self.addCleanup(Path(handle.name).unlink)
        return Path(handle.name)

    def raw(self):
        return json.loads(check.DEFAULT_CONFIG.read_text())

    def assertRejected(self, cfg, fragment):
        with self.assertRaises(check.ConfigError) as ctx:
            check.load_config(self.write(cfg))
        self.assertIn(fragment, str(ctx.exception))

    def test_rejections(self):
        cases = []
        cfg = self.raw()
        cfg["storefront"] = "http://agents.machina.gg"
        cases.append((cfg, "storefront"))
        cfg = self.raw()
        cfg["upstream"] = "https://user:pw@api.machina.gg"
        cases.append((cfg, "upstream"))
        cfg = self.raw()
        cfg["upstream"] = "https://api.machina.gg/v1"
        cases.append((cfg, "upstream"))
        cfg = self.raw()
        cfg["routes"].append(copy.deepcopy(cfg["routes"][1]))
        cases.append((cfg, "listed twice"))
        cfg = self.raw()
        cfg["routes"][1]["service"] = "nope"
        cases.append((cfg, "unknown service"))
        cfg = self.raw()
        cfg["routes"][1]["status"] = "live"
        cases.append((cfg, "published or pending"))
        cfg = self.raw()
        cfg["routes"][1]["method"] = "DELETE"
        cases.append((cfg, "GET or POST"))
        cfg = self.raw()
        cfg["services"]["fantasy"]["price_usd"] = "free"
        cases.append((cfg, "decimal string"))
        cfg = self.raw()
        next(r for r in cfg["routes"] if r["path"] == "/fantasy/v1/changes")[
            "status"
        ] = "published"
        cases.append((cfg, "needs a service price"))
        cfg = self.raw()
        cfg["probes"][0]["target"] = "elsewhere"
        cases.append((cfg, "upstream or pod"))
        cfg = self.raw()
        cfg["probes"][0]["method"] = "PUT"
        cases.append((cfg, "GET or POST"))
        cfg = self.raw()
        del cfg["probes"][0]["expect"]["status"]
        cases.append((cfg, "expected status"))
        cfg = self.raw()
        del cfg["storefront_gate"]
        cases.append((cfg, "storefront_gate"))
        cfg = self.raw()
        cfg["routes"].append("POST /x")
        cases.append((cfg, "every route must be an object"))
        cfg = self.raw()
        cfg["probes"] = {"target": "pod"}
        cases.append((cfg, "probes must be a list"))
        cfg = self.raw()
        cfg["probes"].append(None)
        cases.append((cfg, "every probe must be an object"))
        for cfg, fragment in cases:
            with self.subTest(fragment=fragment):
                self.assertRejected(cfg, fragment)

    def test_pod_argument_must_be_a_bare_https_url(self):
        for bad in (
            "http://pod.example.test",
            "https://pod.example.test/markets",
            "https://a:b@pod.example.test",
            "pod",
        ):
            with self.subTest(bad=bad), self.assertRaises(check.ConfigError):
                check.base_url(bad, "--pod")
        self.assertEqual(
            check.base_url("https://pod.example.test/", "--pod"),
            "https://pod.example.test",
        )

    def test_timeout_must_be_positive(self):
        import contextlib

        for bad in ("0", "-1", "nan"):
            with self.subTest(bad=bad), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as ctx:
                    check.main(["--timeout", bad])
                self.assertEqual(ctx.exception.code, 2)

    def test_config_without_probes_runs_storefront_checks_only(self):
        cfg = self.raw()
        del cfg["probes"]
        loaded = check.load_config(self.write(cfg))
        fake = FakeStorefront(loaded, listed_analyze=True)
        code, output = run(loaded, fake)
        self.assertEqual(code, 0, output)
        self.assertNotIn("--- the upstream", output)
        self.assertNotIn("--- our own pod", output)
        self.assertFalse(any(url.startswith((API, POD)) for _, url, _ in fake.calls))

    def test_main_exits_2_on_a_bad_pod_without_any_request(self):
        import contextlib

        calls = []
        original = check.http_fetch
        check.http_fetch = lambda timeout: lambda *a: calls.append(a)
        try:
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(check.main(["--pod", "http://pod.example.test"]), 2)
        finally:
            check.http_fetch = original
        self.assertEqual(calls, [])


class RealHttp(unittest.TestCase):
    """http_fetch against a local server: headers sent, body, no redirects, errors."""

    @classmethod
    def setUpClass(cls):
        seen = cls.seen = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _answer(self):
                length = int(self.headers.get("Content-Length") or 0)
                seen.append(
                    (
                        self.command,
                        self.path,
                        dict(self.headers),
                        self.rfile.read(length),
                    )
                )
                if self.path == "/redirect":
                    self.send_response(302)
                    self.send_header("Location", "/elsewhere")
                    self.end_headers()
                    return
                status = 401 if self.path == "/gated" else 200
                payload = json.dumps(
                    {"error": "bearer_required"} if status == 401 else {"ok": True}
                ).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            do_GET = do_POST = _answer

        cls.server = HTTPServer(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.fetch = staticmethod(check.http_fetch(5))

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.seen.clear()

    def test_post_sends_json_and_only_plain_headers(self):
        status, text, error = self.fetch("POST", self.base + "/gated", {"url": "x"})
        self.assertEqual(
            (status, json.loads(text), error), (401, {"error": "bearer_required"}, None)
        )
        ((method, path, headers, body),) = self.seen
        self.assertEqual(
            (method, path, json.loads(body)), ("POST", "/gated", {"url": "x"})
        )
        sent = {k.lower() for k in headers}
        self.assertLessEqual(
            sent,
            {
                "accept",
                "user-agent",
                "content-type",
                "content-length",
                "host",
                "connection",
                "accept-encoding",
            },
        )
        for forbidden in ("authorization", "cookie", "zc-signature", "x-api-key"):
            self.assertNotIn(forbidden, sent)

    def test_get_sends_no_body(self):
        status, _, _ = self.fetch("GET", self.base + "/spec", {"ignored": True})
        self.assertEqual(status, 200)
        ((method, _, headers, body),) = self.seen
        self.assertEqual((method, body), ("GET", b""))
        self.assertNotIn("content-type", {k.lower() for k in headers})

    def test_redirects_are_not_followed(self):
        status, _, _ = self.fetch("GET", self.base + "/redirect", None)
        self.assertEqual(status, 302)
        self.assertEqual([p for _, p, _, _ in self.seen], ["/redirect"])

    def test_connection_error_is_reported(self):
        self.server_port_closed = HTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
        port = self.server_port_closed.server_address[1]
        self.server_port_closed.server_close()
        status, _text, error = self.fetch("GET", f"http://127.0.0.1:{port}/", None)
        self.assertIsNone(status)
        self.assertTrue(error)

    def test_other_methods_are_refused(self):
        for method in ("PUT", "DELETE", "PATCH"):
            with self.assertRaises(ValueError):
                self.fetch(method, self.base + "/gated", None)
        self.assertEqual(self.seen, [])

    def test_headers_constant_carries_no_credential(self):
        self.assertEqual(set(check.HEADERS), {"Accept", "User-Agent"})


if __name__ == "__main__":
    unittest.main()
