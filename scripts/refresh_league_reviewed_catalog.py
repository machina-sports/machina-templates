"""One refresh of the reviewed /leagues/v1 catalog: build, gate, publish.

Meant to run as a Kubernetes CronJob in the client-api image, every five minutes:

1. build the records from sports-skills (build_league_reviewed_records);
2. pass them through the seller's own importer (core.sports.markets.reviewed_feed)
   with the operator's grants file, which applies the source and freshness gate;
3. replace one key of one ConfigMap with the accepted file. The client-api mounts
   that ConfigMap and re-reads the file on every request.

Any failure exits 2 and publishes nothing. The previous file then stays mounted and
its records stop being served by themselves 15 minutes after their as_of. This
script never writes grants and never changes a source's commercial_use.
"""

from __future__ import annotations

import argparse
import importlib
import importlib.util
import json
import ssl
import sys
import tempfile
import urllib.request
from datetime import date, datetime, timezone
from pathlib import Path

# A ConfigMap holds 1 MiB in total; leave room for the object's own metadata.
MAX_BYTES = 900_000
SERVICE_ACCOUNT = Path("/var/run/secrets/kubernetes.io/serviceaccount")
API = "https://kubernetes.default.svc"


def load_builder():
    path = Path(__file__).with_name("build_league_reviewed_records.py")
    spec = importlib.util.spec_from_file_location("build_league_reviewed_records", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def build_records(leagues, days):
    builder = load_builder()
    flows = builder.Workflows(builder.load_connector())
    records, _ = builder.build(flows, leagues, date.today(), days)
    return records


def seller_refresh(records, grants, output, now):
    """The seller's importer. Raises when a record fails the gate or no grant matches."""
    feed = importlib.import_module("core.sports.markets.reviewed_feed")
    return feed.refresh(records, grants, output, now)


def publish_configmap(namespace, name, key, text, root=SERVICE_ACCOUNT, api=API):
    """Merge-patch one key. The role only needs get and patch on this one ConfigMap."""
    request = urllib.request.Request(
        f"{api}/api/v1/namespaces/{namespace}/configmaps/{name}",
        data=json.dumps({"data": {key: text}}).encode(),
        method="PATCH",
        headers={
            "Authorization": "Bearer " + (root / "token").read_text().strip(),
            "Content-Type": "application/merge-patch+json",
        },
    )
    context = ssl.create_default_context(cafile=str(root / "ca.crt"))
    with urllib.request.urlopen(request, context=context, timeout=20) as response:
        if response.status != 200:
            raise OSError(f"ConfigMap patch answered {response.status}")


def run(grants_path, build, refresh, publish, now=None, max_bytes=MAX_BYTES):
    """Returns the report. Raises ValueError/OSError/KeyError/TypeError on any rejection."""
    grants = json.loads(Path(grants_path).read_text(encoding="utf-8"))
    if not isinstance(grants, list) or not grants:
        raise ValueError("no operator grants")
    records = build()
    if not records:
        raise ValueError("no records produced")
    with tempfile.TemporaryDirectory() as folder:
        output = Path(folder) / "reviewed.json"
        report = refresh(records, grants, output, now or datetime.now(timezone.utc))
        text = output.read_text(encoding="utf-8")
    size = len(text.encode())
    if size > max_bytes:
        raise ValueError(f"catalog is {size} bytes, over {max_bytes}")
    publish(text)
    return dict(report, bytes=size)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--grants", type=Path, required=True)
    parser.add_argument("--namespace", required=True)
    parser.add_argument("--configmap", required=True)
    parser.add_argument("--key", default="reviewed.json")
    parser.add_argument("--leagues", default="epl,ucl,nfl,nba")
    parser.add_argument("--days", type=int, default=1)
    args = parser.parse_args()
    leagues = [k for k in args.leagues.split(",") if k]
    try:
        report = run(
            args.grants,
            lambda: build_records(leagues, args.days),
            seller_refresh,
            lambda text: publish_configmap(args.namespace, args.configmap, args.key, text),
        )
    except (ValueError, KeyError, TypeError, OSError, AttributeError, OverflowError, ImportError) as exc:
        # The reason class is enough for the job log; record contents stay out of it.
        parser.exit(2, f"Catalog not refreshed ({type(exc).__name__}: {str(exc)[:120]})\n")
    json.dump(report, sys.stdout)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
