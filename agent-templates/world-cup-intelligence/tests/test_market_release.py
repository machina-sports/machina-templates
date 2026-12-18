import json
import re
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
    binding = operation["x-machina-storefront"]
    assert operation["tags"] == operation["x-zeroclick-services"] == [binding["service_slug"]]
    assert binding["meter_slug"] == payment["rates"][0]["meter"]
    assert binding["price"] == {"amount": "0.02", "currency": "USD", "per": "call"}


def test_market_release_import_url_points_at_the_document_with_analysis():
    docs = Path(__file__).resolve().parents[1] / "docs"
    release = json.loads((docs / "openapi-zeroclick-markets.json").read_text())
    url = release["x-publication"]["openApiUrl_after_merge"]
    prefix = "https://raw.githubusercontent.com/machina-sports/machina-templates/main/"
    assert url.startswith(prefix)
    target = Path(__file__).resolve().parents[3] / url[len(prefix):]
    imported = json.loads(target.read_text())
    # The storefront builds each service document from the imported paths.
    services = {
        service
        for ops in imported["paths"].values()
        for op in ops.values()
        if isinstance(op, dict)
        for service in op.get("x-zeroclick-services", op.get("tags", []))
    }
    assert "/markets/v1/analyze" in imported["paths"]
    assert {"market-analysis", "market-link-snapshot"} <= services


def test_public_world_cup_docs_name_no_private_repository():
    docs = Path(__file__).resolve().parents[1] / "docs"
    for name in (
        "openapi-zeroclick-markets.json",
        "openapi-zeroclick-combined.json",
        "api-contracts.md",
        "zeroclick-combined-import.md",
    ):
        text = (docs / name).read_text()
        # Only this public repository may be named; no upstream file paths.
        assert set(re.findall(r"machina-sports/[\w.-]+", text)) <= {"machina-sports/machina-templates"}
        assert not re.search(r"machina-\w+-api|docs/contracts/|core/worldcup/", text), name
