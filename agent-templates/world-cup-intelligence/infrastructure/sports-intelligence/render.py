"""Render an immutable worker module bundle and an additive Kubernetes strategic merge patch."""

import argparse
import json
import subprocess
from pathlib import Path

REVISION = "943ae57694a0918fe0d480dc07e667d6bcfaa95b"
MODULES = (
    "market_mongo",
    "market_watch",
    "market_edge",
    "market_live",
    "market_event",
    "repair_cases",
)
WORKER_IMAGE = "machinacr.azurecr.io/machina-client-api@sha256:402670984a9b61e0f545b91092e38edc09a569884a8607168c1a5858dd56bfa3"
PREFIX = "tenant-machina-drops-world-cup-2"
LABELS = {"machina.gg/capability": "sports-intelligence"}


def render(checkout):
    files = {"__init__.py": ""}
    for module in MODULES:
        name = module + ".py"
        files[name] = subprocess.check_output(
            ["git", "-C", str(checkout), "show", f"{REVISION}:scripts/{name}"],
            text=True,
        )
    name = "sports-intelligence-" + REVISION[:12]
    bundle = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "immutable": True,
        "metadata": {
            "name": name,
            "namespace": "tenant-machina-drops",
            "labels": LABELS,
        },
        "data": files,
    }
    volume = {"name": "sports-intelligence", "configMap": {"name": name}}
    mounts = [
        {"name": volume["name"], "mountPath": "/usr/src/app/scripts", "readOnly": True}
    ]
    containers = [
        {"name": PREFIX + "-" + role, "volumeMounts": mounts}
        for role in ("client-api", "worker-normal")
    ]
    # The current normal worker has SDK 0.37.2. Use the tested API digest with 0.45.6.
    containers[1]["image"] = WORKER_IMAGE
    patch = {
        "metadata": {"labels": LABELS},
        "spec": {
            "template": {
                "metadata": {"labels": LABELS},
                "spec": {"volumes": [volume], "containers": containers},
            }
        },
    }
    return bundle, patch


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkout", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    for filename, doc in zip(("modules.json", "patch.json"), render(args.checkout)):
        (args.output / filename).write_text(json.dumps(doc, indent=2) + "\n")
