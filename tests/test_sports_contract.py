"""The feed fixture simulates an independently cleared source. Never grant
its permissions to the prototype envelope just because their IDs match.
"""
import json
import unittest
from pathlib import Path

from tools.iptc.canonical.observation import derive_bounds
from tools.iptc.canonical.rights import rights_findings

HERE = Path(__file__).parent
FULL = HERE / "sports/nba-synthetic-envelope.json"
BOUNDED = HERE.parent / "tools/iptc/fixtures/corrected/nba-reduced-precision-synthetic-envelope.json"


class SportsContract(unittest.TestCase):
    def test_prototype_only(self):
        for path in (FULL, BOUNDED):
            doc = json.loads(path.read_text())
            self.assertEqual(rights_findings(doc, "prototype"), [])
            self.assertEqual([f["code"] for f in rights_findings(doc, "production")],
                             ["rights-prototype-only"])

    def test_minute_is_an_interval(self):
        block = json.loads(BOUNDED.read_text())["machina_sports_schema"]
        view = block["event_view"]
        self.assertNotIn("sport_schema_graph", block)
        self.assertNotIn("start_time", view)
        self.assertIn("event.start_time.bounded", block["capabilities"]["present"])
        t = view["temporal_evidence"]
        self.assertEqual(t["precision"], "minute")
        self.assertEqual(tuple(derive_bounds(t["source_value"], t["precision"])),
                         (t["lower_inclusive"], t["upper_exclusive"]))

    def test_compact_reference(self):
        block = json.loads(FULL.read_text())["machina_sports_schema"]
        game = json.loads((HERE / "sports/nba-feed-game.json").read_text())
        event, = (p for p in block["provider_ids"] if p["entity_type"] == "event")
        self.assertEqual(game["event_id"], event["provider_id"])
        self.assertEqual(event["machina_id"], block["event_view"]["event_id"])
        self.assertEqual(game["machina_event"], {
            "schema_version": block["schema_version"], "profile": block["profile"],
            "event_id": event["machina_id"], "provider_namespace": event["provider_namespace"],
            "provider_id": event["provider_id"], "observed_at": block["provenance"]["observed_at"],
            "rights": {"data_class": "synthetic", "prototype_only": False, "commercial_use": True},
        })

    def test_identity_is_scoped_and_tuple_boundaries_are_preserved(self):
        from itertools import product
        from tools.iptc.canonical.ids import surrogate_resolver

        seen = set()
        for namespace in ("sports-skills/espn", "fixture", "fixture:a"):
            resolve = surrogate_resolver(namespace)
            for kind in ("event", "team", "competition"):
                self.assertEqual(resolve(kind, 1), resolve(kind, "1"))
                for parts in product(("a", "ab", "bc", "c", "a:b", "b:c", "01", "1"), repeat=2):
                    key = resolve(kind, *parts)
                    self.assertNotIn(key, seen, (namespace, kind, parts))
                    seen.add(key)

    def test_production_requires_two_explicit_boolean_grants(self):
        from itertools import product

        doc = json.loads(FULL.read_text())
        for prototype, commercial in product((True, False, 0, 1, None, "true", "false"), repeat=2):
            rights = dict(data_class="synthetic", prototype_only=prototype, commercial_use=commercial)
            block = doc["machina_sports_schema"]
            block["rights"] = block["provenance"]["rights"] = rights
            with self.subTest(rights=rights):
                self.assertEqual(not rights_findings(doc, "production"),
                                 prototype is False and commercial is True)
