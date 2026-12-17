"""The import source ZeroClick would read: every example validates and no price is active.

The 200 examples are real bodies from a live run on 2026-12-14 (sports-skills /
ESPN), wrapped in the transport envelope {status, meta, data} the World Cup
endpoints use.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import jsonschema
import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = json.loads((ROOT / "docs" / "openapi-import-source.json").read_text(encoding="utf-8"))
PATHS = sorted(SPEC["paths"])


def _validate(schema, instance):
    jsonschema.Draft202012Validator({**schema, "components": SPEC["components"]}).validate(instance)


def test_publication_is_an_unimported_source_on_the_upstream_api():
    assert SPEC["x-publication"]["status"] == "import_source_awaiting_dashboard_import"
    assert SPEC["servers"][0]["url"] == "https://api.machina.gg"
    assert SPEC["security"] == [{"payPerUse": []}]
    assert PATHS == [f"/leagues/v1/{name}" for name in
                     ("get-event-context", "get-injuries", "get-schedule", "get-standings", "resolve")]


def test_no_price_is_active():
    assert "x-payment-info" not in json.dumps(SPEC)


@pytest.mark.parametrize("path", PATHS)
def test_request_examples_validate_and_one_is_captured(path):
    body = SPEC["paths"][path]["post"]["requestBody"]["content"]["application/json"]
    assert "captured" in body["examples"], path
    for example in body["examples"].values():
        _validate(body["schema"], example["value"])


@pytest.mark.parametrize("path", PATHS)
def test_every_200_is_the_transport_envelope_and_examples_validate(path):
    ok = SPEC["paths"][path]["post"]["responses"]["200"]["content"]["application/json"]
    schema = ok["schema"]
    assert schema["required"] == ["status", "data", "meta"], path
    assert schema["properties"]["status"] == {"const": "success"}, path
    assert ok["examples"], path
    for name, example in ok["examples"].items():
        value = example["value"]
        _validate(schema, value)
        assert value["meta"] == {"code": 200}, (path, name)
        assert {"league", "provenance", "warnings"} <= set(value["data"]), (path, name)


@pytest.mark.parametrize("path", PATHS)
def test_response_commercial_use_follows_its_sources(path):
    for name, example in SPEC["paths"][path]["post"]["responses"]["200"]["content"]["application/json"]["examples"].items():
        prov = example["value"]["data"]["provenance"]
        flags = [s["commercial_use_status"] for s in prov["sources"]]
        if prov["status"] != "ok" or not flags:
            expected = "no_data"
        elif "not_allowed" in flags:
            expected = "not_allowed"
        else:
            expected = "allowed" if all(f == "allowed" for f in flags) else "unverified"
        assert prov["commercial_use_status"] == expected, (path, name)
        assert prov["commercial_use"] is (expected == "allowed"), (path, name)


@pytest.mark.parametrize("path", PATHS)
def test_each_path_names_a_workflow_that_ships_in_the_package(path):
    description = SPEC["paths"][path]["post"]["description"]
    workflow = re.search(r"Runs workflow `([a-z-]+)`", description).group(1)
    assert workflow == "league-" + path.rsplit("/", 1)[1]
    assert (ROOT / "workflows" / f"{workflow}.yml").exists()


HTTP_FOR_REASON = {"fixture_selector_required": 400, "fixture_ambiguous": 400, "unsupported_parameter": 400,
                   "fixture_not_found": 404, "team_not_found": 404, "provider_unavailable": 503}


@pytest.mark.parametrize("path", PATHS)
def test_only_served_answers_are_200(path):
    for name, example in SPEC["paths"][path]["post"]["responses"]["200"]["content"]["application/json"]["examples"].items():
        assert example["value"]["data"]["provenance"]["status"] == "ok", (path, name)


@pytest.mark.parametrize("path", PATHS)
def test_unserved_answers_are_unbilled_gateway_errors(path):
    op = SPEC["paths"][path]["post"]
    fixture = "event_urn" in json.dumps(op["requestBody"]["content"]["application/json"]["schema"]) or \
        op["requestBody"]["content"]["application/json"]["schema"] == {"$ref": "#/components/schemas/FixtureSelector"}
    expected = {"400", "503"} | ({"404"} if fixture or path.endswith("get-standings") else set())
    assert expected <= set(op["responses"]), path
    for code in expected:
        response = op["responses"][code]
        assert "Never billed" in response["description"], (path, code)
        content = response["content"]["application/json"]
        assert content["schema"] == {"$ref": "#/components/schemas/GatewayError"}, (path, code)
        for name, example in content.get("examples", {}).items():
            value = example["value"]
            _validate(content["schema"], value)
            assert value["meta"]["code"] == value["error"]["code"] == int(code), (path, code, name)
            assert HTTP_FOR_REASON[value["error"]["reason_code"]] == int(code), (path, code, name)
            assert value["error"]["billed"] is False and value["error"]["provenance"]["commercial_use"] is False


def test_reason_codes_match_the_connector():
    import importlib.util

    spec = importlib.util.spec_from_file_location("league_intelligence_contract", ROOT / "league-intelligence.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    declared = set(SPEC["components"]["schemas"]["Provenance"]["properties"]["reason_code"]["enum"])
    extra = {"fixture_selector_required", "unsupported_parameter", "team_not_found"}
    assert set(module._DEFAULT_REASON.values()) | extra == declared == set(HTTP_FOR_REASON)


def test_every_operation_binds_the_service_slug_the_runtime_guards():
    """machina-client-api core/sports/markets/league_catalog.py guards /leagues/v1 as
    ``league-intelligence``. ``match-context`` is the World Cup service on the storefront,
    with other meters: importing under it would bind league calls to the wrong service."""
    for path in PATHS:
        assert SPEC["paths"][path]["post"]["x-zeroclick-services"] == ["league-intelligence"], path
