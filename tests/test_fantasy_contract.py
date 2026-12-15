import json
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator

from tools.iptc.canonical.rights import rights_findings

HERE = Path(__file__).parent


class FantasyContract(unittest.TestCase):
    def test_round_companions(self):
        schema = json.loads((HERE.parent / "tools/iptc/fantasy.schema.json").read_text())
        Draft202012Validator.check_schema(schema)
        validator = Draft202012Validator(schema)
        for league in ("nfl", "fpl"):
            row = json.loads((HERE / f"sports/fantasy-{league}.json").read_text())
            validator.validate(row)
            envelope = {"machina_sports_schema": row}
            self.assertFalse(rights_findings(envelope, "prototype"))
            self.assertTrue(rights_findings(envelope, "production"))
            for wrong in ({"rights": {}}, {"scoring": "custom"}, {"manager": "private"},
                          {"projections": [{"points": 2}]}, {"position": "unknown"},
                          {"competition": "fpl" if league == "nfl" else "nfl"}):
                self.assertFalse(validator.is_valid({**row, **wrong}))
