"""The /markets/v1/analyze examples must validate and agree with each other.

ZeroClick builds the sample an agent receives from the request schema in
docs/openapi-zeroclick-markets.json. Without an `examples` entry on a field,
the Market Link Snapshot sample shipped "url": "example". The same body is
therefore given three ways: as the named media-type example, as the schema's
own `examples`, and field by field on every free request field. The 200
example is the service's response to the request example at
2026-10-20T18:01:10Z. The checks below keep all of them in step when any one
is edited.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import jsonschema
import pytest

DOCS = Path(__file__).resolve().parents[1] / "docs"
SPEC = json.loads((DOCS / "openapi-zeroclick-markets.json").read_text(encoding="utf-8"))
OPERATION = SPEC["paths"]["/markets/v1/analyze"]["post"]
REQUEST = OPERATION["requestBody"]["content"]["application/json"]
OK = OPERATION["responses"]["200"]["content"]["application/json"]


def _validate(schema, instance):
    full = dict(schema)
    full["components"] = SPEC["components"]
    jsonschema.Draft202012Validator(full).validate(instance)


def _stamp(value):
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")


def _pairs():
    assert REQUEST["examples"].keys() == OK["examples"].keys()
    return [
        (name, REQUEST["examples"][name]["value"], OK["examples"][name]["value"])
        for name in REQUEST["examples"]
    ]


@pytest.mark.parametrize("name", sorted(REQUEST["examples"]))
def test_request_example_validates_against_the_request_schema(name):
    _validate(REQUEST["schema"], REQUEST["examples"][name]["value"])


@pytest.mark.parametrize("name", sorted(OK["examples"]))
def test_200_example_validates_against_the_200_schema(name):
    _validate(OK["schema"], OK["examples"][name]["value"])


@pytest.mark.parametrize("name,request_body,response", _pairs())
def test_request_example_follows_the_runtime_rules(name, request_body, response):
    first, second = request_body["markets"]
    assert first["venue"] != second["venue"], name
    for key in ("event_urn", "outcome", "resolution_source", "terms"):
        assert first[key] == second[key], (name, key)
    for market in (first, second):
        stamps = [_stamp(p["at"]) for p in market["points"]]
        assert stamps == sorted(set(stamps)), name
        assert (stamps[-1] - stamps[0]).total_seconds() <= 86400, name
        factor = 100 if market["unit"] == "cents" else 1
        for point in market["points"]:
            assert 0 <= point["bid"] * factor <= point["ask"] * factor <= 10000, name
        if market["terms"]["period"] == "regulation":
            assert not market["terms"]["extra_time_counts"], name
            assert not market["terms"]["penalties_count"], name
    latest = [_stamp(m["points"][-1]["at"]) for m in (first, second)]
    assert abs((latest[0] - latest[1]).total_seconds()) <= 30, name


@pytest.mark.parametrize("name,request_body,response", _pairs())
def test_200_example_is_the_result_of_the_request_example(name, request_body, response):
    assert response["billable"] is True, name
    data = response["data"]
    assert data["event_urn"] == request_body["markets"][0]["event_urn"], name
    assert data["outcome"] == request_body["markets"][0]["outcome"], name
    assert data["threshold_bps"] == request_body["threshold_bps"], name
    expected_crossings = []
    for market, result in zip(request_body["markets"], data["markets"], strict=True):
        factor = 100 if market["unit"] == "cents" else 1
        points = market["points"]
        assert result["venue"] == market["venue"], name
        assert result["market_id"] == market["market_id"], name
        assert result["as_of"] == points[-1]["at"], name
        assert result["window_start"] == points[0]["at"], name
        assert result["samples"] == len(points), name
        assert result["bid_bps"] == points[-1]["bid"] * factor, name
        assert result["ask_bps"] == points[-1]["ask"] * factor, name
        assert result["cost_bps"] == result["ask_bps"] + market["fee_bps"], name
        assert result["change_bps"] == result["ask_bps"] - points[0]["ask"] * factor, name
        previous, limit = points[-2]["ask"] * factor, request_body["threshold_bps"]
        if previous < limit <= result["ask_bps"] or previous > limit >= result["ask_bps"]:
            expected_crossings.append(
                {
                    "venue": result["venue"],
                    "direction": "up" if previous < limit else "down",
                    "at": result["as_of"],
                }
            )
    first, second = data["markets"]
    assert data["cost_gap_bps"] == first["cost_bps"] - second["cost_bps"], name
    assert data["crossings"] == expected_crossings, name


def test_schema_examples_repeat_the_named_examples():
    for content in (REQUEST, OK):
        named = [example["value"] for example in content["examples"].values()]
        assert content["schema"]["examples"] == named
        for value in content["schema"]["examples"]:
            _validate(content["schema"], value)


def _free_fields(schema, path=()):
    """Yield (path, schema) for each string, integer or boolean field without enum or const."""
    if schema.get("type") == "object":
        for key, child in schema["properties"].items():
            yield from _free_fields(child, path + (key,))
    elif schema.get("type") == "array":
        yield from _free_fields(schema["items"], path + (0,))
    elif schema.get("type") in {"string", "integer", "boolean"} and not {"enum", "const"} & schema.keys():
        yield path, schema


FREE_FIELDS = list(_free_fields(REQUEST["schema"]))


def test_free_request_fields_are_the_expected_ones():
    names = {path[-1] for path, _ in FREE_FIELDS}
    assert names == {
        "event_urn",
        "outcome",
        "venue",
        "market_id",
        "resolution_source",
        "fee_bps",
        "extra_time_counts",
        "penalties_count",
        "at",
        "bid",
        "ask",
        "threshold_bps",
    }


@pytest.mark.parametrize("path,schema", FREE_FIELDS, ids=lambda v: "/".join(map(str, v)) if isinstance(v, tuple) else "")
def test_every_free_request_field_has_an_example_from_the_body(path, schema):
    assert schema["examples"], path
    value = REQUEST["schema"]["examples"][0]
    for step in path:
        value = value[step]
    for example in schema["examples"]:
        jsonschema.Draft202012Validator(schema).validate(example)
        assert example == value, (path, example, value)


def test_examples_carry_no_placeholder_values():
    def strings(value):
        if isinstance(value, dict):
            for item in value.values():
                yield from strings(item)
        elif isinstance(value, list):
            for item in value:
                yield from strings(item)
        elif isinstance(value, str):
            yield value

    def examples(node):
        if isinstance(node, dict):
            for key, item in node.items():
                if key == "examples":
                    yield item
                else:
                    yield from examples(item)
        elif isinstance(node, list):
            for item in node:
                yield from examples(item)

    found = list(examples(OPERATION))
    assert len(found) == 4 + len(FREE_FIELDS)
    for block in found:
        for text in strings(block):
            assert text.lower() not in {"example", "string", "placeholder"}, text
            assert "example.com" not in text, text
