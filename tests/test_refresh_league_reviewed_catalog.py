"""A refresh publishes only what the seller's importer accepted; every failure publishes nothing."""

import importlib.util
import json
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "refresh_league_reviewed_catalog", ROOT / "scripts/refresh_league_reviewed_catalog.py"
)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)

RECORDS = [{"operation": "get-standings", "query": {"league": "epl"}, "data": {}}]


def grants(tmp_path, value):
    path = tmp_path / "grants.json"
    path.write_text(json.dumps(value))
    return path


def accept(records, grants, output, now):
    output.write_text(json.dumps([dict(r, data_class="licensed") for r in records]))
    return {"records": len(records), "events": 0}


def test_accepted_file_is_published_verbatim(tmp_path):
    sent = []
    report = MODULE.run(grants(tmp_path, [{"approval_ref": "x"}]), lambda: RECORDS, accept, sent.append)
    assert json.loads(sent[0])[0]["data_class"] == "licensed"
    assert report == {"records": 1, "events": 0, "bytes": len(sent[0].encode())}


@pytest.mark.parametrize("value", [[], {}, "none"])
def test_without_operator_grants_nothing_is_built_or_published(tmp_path, value):
    def build():
        raise AssertionError("must not build without grants")

    with pytest.raises(ValueError):
        MODULE.run(grants(tmp_path, value), build, accept, pytest.fail)


def test_missing_grants_file_publishes_nothing(tmp_path):
    with pytest.raises(OSError):
        MODULE.run(tmp_path / "absent.json", lambda: RECORDS, accept, pytest.fail)


def test_importer_rejection_publishes_nothing(tmp_path):
    def reject(records, grants, output, now):
        raise ValueError("source or freshness gate")

    with pytest.raises(ValueError):
        MODULE.run(grants(tmp_path, [{"approval_ref": "x"}]), lambda: RECORDS, reject, pytest.fail)


def test_oversize_catalog_is_not_published(tmp_path):
    with pytest.raises(ValueError):
        MODULE.run(grants(tmp_path, [{"approval_ref": "x"}]), lambda: RECORDS, accept, pytest.fail, max_bytes=10)


def test_manifest_starts_suspended_with_a_role_limited_to_one_configmap():
    docs = list(yaml.safe_load_all((ROOT / "agent-templates/league-intelligence/ops/league-catalog-refresh.yaml").read_text()))
    kinds = {d["kind"]: d for d in docs}
    assert kinds["CronJob"]["spec"]["suspend"] is True
    assert kinds["CronJob"]["spec"]["concurrencyPolicy"] == "Forbid"
    assert kinds["ConfigMap"]["data"] == {"reviewed.json": "[]"}
    assert "immutable" not in kinds["ConfigMap"]
    (rule,) = kinds["Role"]["rules"]
    assert rule == {"apiGroups": [""], "resources": ["configmaps"],
                    "resourceNames": ["league-reviewed-catalog"], "verbs": ["get", "patch"]}
    container = kinds["CronJob"]["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]
    assert "--configmap=league-reviewed-catalog" in container["args"]
    assert "@sha256:" in container["image"]
