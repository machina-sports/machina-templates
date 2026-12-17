import json
import unittest
from pathlib import Path
import importlib.util

spec = importlib.util.spec_from_file_location(
    "builder", Path(__file__).resolve().parents[1] / "scripts/build_sports_catalog.py"
)
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)


class Draft(unittest.TestCase):
    def test_existing_operations_and_local_references(self):
        doc = builder.build()
        self.assertEqual(doc, builder.build())
        live = json.loads(builder.LIVE.read_text())
        self.assertEqual(len(live["paths"]), 12)
        for path, op in live["paths"].items():
            self.assertEqual(doc["paths"][path], op)

        def check(x):
            if isinstance(x, dict):
                if "$ref" in x:
                    self.assertTrue(x["$ref"].startswith("#/"))
                    target = doc
                    for part in x["$ref"][2:].split("/"):
                        target = target[part.replace("~1", "/").replace("~0", "~")]
                for v in x.values():
                    check(v)
            if isinstance(x, list):
                for item in x:
                    check(item)

        check(doc)
        self.assertFalse(doc["x-publication"]["approved"])

    def test_prices_and_free_route(self):
        paths = builder.build()["paths"]
        self.assertEqual(len(paths), 20)
        self.assertEqual(paths["/leagues/v1/resolve"]["post"]["security"], [])
        meters = set()
        for path, item in paths.items():
            if path.startswith(("/leagues/", "/trends/")) and not path.endswith(
                "/resolve"
            ):
                op = item["post"]
                payment = op["x-payment-info"]
                (rate,) = payment["rates"]
                self.assertEqual(rate["service"], op["x-zeroclick-services"][0])
                self.assertEqual(
                    rate["priceUsd"],
                    "0.020000" if path.startswith("/trends/") else "0.010000",
                )
                self.assertEqual(payment["price"]["amount"], rate["priceUsd"])
                meters.add(rate["meter"])
        self.assertEqual(len(meters), 7)

    def test_analysis_is_independent(self):
        contract = {"request": {"type": "object"}, "response": {"type": "object"}}
        draft = builder.analysis_draft(contract)
        self.assertFalse(draft["x-publication"]["approved"])
        post = draft["paths"].pop("/markets/v1/analyze")["post"]
        self.assertEqual(draft["paths"], json.loads(builder.LIVE.read_text())["paths"])
        self.assertEqual(
            post["requestBody"]["content"]["application/json"]["schema"],
            contract["request"],
        )
        self.assertEqual(post["x-payment-info"]["offers"][0]["amount"], "20000")
        self.assertEqual(post["x-payment-info"]["rates"][0]["meter"], "market_analysis")
