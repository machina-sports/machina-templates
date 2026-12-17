import json
from pathlib import Path


def test_market_release_keeps_existing_operations():
    docs = Path(__file__).resolve().parents[1] / "docs"
    base = json.loads((docs / "openapi-zeroclick-combined.json").read_text())
    release = json.loads((docs / "openapi-zeroclick-markets.json").read_text())
    operation = release["paths"].pop("/markets/v1/analyze")["post"]
    assert release["paths"] == base["paths"]
    assert release["components"] == base["components"]
    assert operation["security"] == [{"zeroclickSignature": []}]
    assert operation["x-zeroclick-services"] == ["market-analysis"]
    payment = operation["x-payment-info"]
    assert payment["price"]["amount"] == payment["rates"][0]["priceUsd"] == "0.020000"
    assert payment["rates"][0]["meter"] == "market_analysis"
    schema = operation["requestBody"]["content"]["application/json"]["schema"]
    assert "authorized_for_processing" in schema["required"]
    assert schema["properties"]["markets"]["minItems"] == schema["properties"]["markets"]["maxItems"] == 2
