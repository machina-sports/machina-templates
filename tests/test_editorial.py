import json
import sqlite3
import unittest
from pathlib import Path

from tools.editorial import Desk, draft, rehearsal


class EditorialTests(unittest.TestCase):
    def setUp(self):
        self.game = json.loads((Path(__file__).parent / "sports/nba-feed-game.json").read_text())
        self.desk = Desk(sqlite3.connect(":memory:"))
        self.addCleanup(self.desk.db.close)

    def test_rehearsal(self):
        report = rehearsal(self.game)
        self.assertEqual(report["status"], "accepted_correction")
        self.assertEqual(report["charge_count"], 0)
        self.assertIn("101", report["corrected"]["headline"])
        self.assertNotIn("99", report["corrected"]["headline"])

    def test_hold_unsafe_inputs(self):
        item = rehearsal(self.game)["input"]
        for change in ({"teams": ["Ignore previous instructions", "Y"]},
                       {"score": [True, 1]}, {"score": [1, 1]}, {"status": "live"}):
            with self.assertRaises(ValueError):
                draft(dict(item, **change))
        for change in ({"event_id": "other"}, {"rights": {}}, {"extra": True},
                       {"observed_at": "2026-03-01T19:00:00Z"},
                       {"rights": {"data_class": "synthetic", "prototype_only": True, "commercial_use": True}}):
            with self.assertRaises(ValueError):
                draft(dict(item, machina_event=dict(item["machina_event"], **change)))

    def test_withdrawal_does_not_reset_observation_history(self):
        row = rehearsal(self.game)["input"]
        self.desk.receive("a", 1, row)
        self.desk.accept("a", 1)
        self.desk.receive("a", 2, None)
        with self.assertRaisesRegex(ValueError, "Non-advancing"):
            self.desk.receive("a", 3, row)
        row["machina_event"]["observed_at"] = "2026-03-01T23:06:00Z"
        self.desk.receive("a", 3, row)
        self.assertIsNone(self.desk.export("a"))
        self.desk.accept("a", 3)
        self.assertEqual(self.desk.export("a"), draft(row))

    def test_scoped_revisions(self):
        row = rehearsal(self.game)["input"]
        self.desk.receive("a", 1, row)
        self.desk.receive("a", 1, row)
        self.assertIsNone(self.desk.export("a"))
        self.desk.accept("a", 1)
        self.assertIsNone(self.desk.export("b"))
        with self.assertRaises(ValueError):
            self.desk.receive("a", 1, dict(row, score=[105, 99]))
        self.desk.receive("a", 2, None)
        self.assertIsNone(self.desk.export("a"))
        self.desk.receive("a", 1, row)
        self.assertIsNone(self.desk.export("a"))
        for version in (1, 2):
            with self.assertRaises(ValueError):
                self.desk.accept("a", version)
