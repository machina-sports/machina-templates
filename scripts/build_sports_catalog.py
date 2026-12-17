"""Build a review-only OpenAPI bundle. No network, import or pricing mutation."""

import argparse
import json
from copy import deepcopy
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "agent-templates"
LIVE = ROOT / "world-cup-intelligence/docs/openapi-zeroclick-combined.json"
LEAGUES = ROOT / "league-intelligence/docs/openapi-import-source.json"
TREND_KEYS = {
    "market-history": ["venue", "market_id", "outcome"],
    "market-movers": ["venue", "market_id", "outcome"],
    "player-trend": ["league", "player_id", "stat"],
}


def trend(name, keys):
    fields = {"observed_at": {"type": "string"}, "value": {"type": "number"}}
    if name == "player-trend":
        fields["game_id"] = {"type": "string"}
    result = {
        "points": {
            "type": "array",
            "minItems": 2,
            "items": {"type": "object", "required": list(fields), "properties": fields},
        },
        "selector": {"type": "object"},
        "as_of": {"type": "string"},
        "sources": {"type": "array", "items": {"type": "string"}},
        "unit": {"type": "string"},
    }
    if name != "market-history":
        result["mean" if name == "player-trend" else "change_pp"] = {"type": "number"}
    return {
        "summary": {
            "market-history": "Observed prices for one market outcome",
            "market-movers": "First-to-last change in percentage points for one outcome",
            "player-trend": "Recent verified game values and their mean",
        }[name],
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {
                    "schema": {
                        "type": "object",
                        "required": keys,
                        "additionalProperties": False,
                        "properties": {
                            key: {"type": "string", "minLength": 1, "maxLength": 120}
                            for key in keys
                        },
                    }
                }
            },
        },
        "responses": {
            "200": {
                "description": "Verified observations",
                "content": {
                    "application/json": {
                        "schema": {
                            "type": "object",
                            "required": ["status", "data", "meta", "billable"],
                            "properties": {
                                "status": {"const": "success"},
                                "billable": {"const": True},
                                "meta": {"type": "object"},
                                "data": {
                                    "type": "object",
                                    "required": list(result),
                                    "properties": result,
                                },
                            },
                        }
                    }
                },
            },
            "default": {"description": "No usage on error"},
        },
    }


def priced(doc, op, service, meter, price):
    payment = deepcopy(doc["paths"]["/world-cup/v1/resolve"]["post"]["x-payment-info"])
    payment["access"] = "payg"
    payment["price"]["amount"] = price
    payment["rates"][0].update(service=service, meter=meter, priceUsd=price)
    payment["offers"][0].update(
        amount=str(int(Decimal(price) * 1_000_000)),
        description=f"${price} per call ({meter}, service {service})",
    )
    op.update({"x-zeroclick-services": [service], "x-payment-info": payment})


def analysis_draft(contract):
    """This launch can be reviewed independently of provider-fed products."""
    doc = json.loads(LIVE.read_text())
    doc["info"].update(
        title="Machina market analysis (unpublished draft)",
        version="1.7.0-analysis-draft",
        description="Existing services plus one proposed customer-input operation. No new feed.",
    )
    doc["x-publication"] = {"status": "draft", "approved": False}
    op = {
        "operationId": "machina_market_analysis",
        "summary": "Compare two customer-supplied binary sports markets",
        "description": "USD 1 YES contracts. Supply authorized inputs, matching settlement terms and UTC observations within 120 seconds. Fees are additive basis points of payout. Cost gap is first minus second. Threshold crossings use the latest interval. No trading, venue lookup or background monitoring.",
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": contract["request"]}},
        },
        "responses": {
            "200": {
                "description": "Comparison based on supplied observations",
                "content": {"application/json": {"schema": contract["response"]}},
            },
            "default": {"description": "Rejected or unavailable. No usage."},
        },
    }
    priced(doc, op, "market-analysis", "market_analysis", "0.020000")
    doc["paths"]["/markets/v1/analyze"] = {"post": op}
    return doc


def build():
    doc = json.loads(LIVE.read_text())
    league = json.loads(LEAGUES.read_text())
    doc["info"].update(
        title="Machina sports catalog (unpublished draft)",
        version="1.7.0-draft",
        description="Review only. Existing World Cup and market snapshot operations plus free fixture identity, four proposed league calls at $0.01 and three proposed trend calls at $0.02.",
    )
    doc["x-publication"] = {"approved": False, "status": "draft"}
    schemas = doc["components"]["schemas"]

    # Namespace only schema references, not examples or provider values.
    def namespace(obj):
        if isinstance(obj, dict):
            return {
                k: v.replace("#/components/schemas/", "#/components/schemas/LeagueV1")
                if k == "$ref"
                else namespace(v)
                for k, v in obj.items()
            }
        return [namespace(x) for x in obj] if isinstance(obj, list) else obj

    for key, schema in league["components"]["schemas"].items():
        schemas["LeagueV1" + key] = namespace(schema)
    paths = namespace(league["paths"])
    for name, keys in TREND_KEYS.items():
        paths["/trends/v1/" + name] = {"post": trend(name, keys)}
    for path, item in paths.items():
        op = item["post"]
        op.pop("x-zeroclick-services", None)
        name = path.split("/")[-1]
        op["operationId"] = "machina_" + name.replace("-", "_")
        body = op["requestBody"]["content"]["application/json"]
        selector = body["schema"]
        if "$ref" in selector:
            selector = schemas[selector["$ref"].split("/")[-1]]
            selector["description"] = (
                "Specify league and either event_urn alone or a unique team or event selector."
            )
            selector["properties"]["date"].pop("description", None)
            selector["if"] = {"required": ["event_urn"]}
            selector["then"] = {"maxProperties": 2}
        selector["additionalProperties"] = False
        if "league" in selector["properties"]:
            selector["properties"]["league"] = {
                "type": "string",
                "enum": ["epl", "ucl", "nfl", "nba"],
            }
        if name not in TREND_KEYS:
            body.pop("examples", None)
            op["description"] = (
                "Requires one fresh reviewed record matching the selector. No provider fallback."
            )
            op["responses"] = {
                "200": op["responses"]["200"],
                "default": {
                    "description": "Invalid, unavailable or ambiguous result. No usage."
                },
            }
        if name == "resolve":
            op["security"] = []
            op["description"] = (
                "Returns only the matched fixture identity for a reviewed selector. No usage charge."
            )
            op["x-payment-info"] = {"access": "free"}
            op["summary"] = "Resolve a fixture without scores or market prices"
            op["responses"]["200"]["content"]["application/json"] = {
                "schema": {
                    "type": "object",
                    "required": ["status", "data", "meta", "billable"],
                    "properties": {
                        "status": {"const": "success"},
                        "billable": {"const": False},
                        "meta": {"type": "object"},
                        "data": {
                            "type": "object",
                            "required": ["event_urn", "league", "name", "start_time"],
                        },
                    },
                }
            }
            continue
        trends = name in TREND_KEYS
        service = "sports-trends" if trends else "league-intelligence"
        meter = (
            name.replace("-", "_") if trends else "league_" + name[4:].replace("-", "_")
        )
        price = "0.020000" if trends else "0.010000"
        priced(doc, op, service, meter, price)
        # Captured league examples explicitly disallow commercial use.
        op["responses"]["200"]["content"]["application/json"].pop("examples", None)
    assert not paths.keys() & doc["paths"].keys()
    doc["paths"].update(paths)
    return doc


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "--analysis-contract",
        type=Path,
        help="Build only the market analysis expansion from the Client API schema",
    )
    args = parser.parse_args()
    doc = (
        analysis_draft(json.loads(args.analysis_contract.read_text()))
        if args.analysis_contract
        else build()
    )
    args.output.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n")
