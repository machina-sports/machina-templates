"""Stub the provider at the HTTP boundary and pin the Client evaluator input."""

import json
import runpy
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

TESTS = Path(__file__).parent
CONNECTOR = TESTS.parent / "connectors/sociavault"


class CreditsContract(unittest.TestCase):
    def test_task_and_connector(self):
        workflow = (CONNECTOR / "test-credentials.yml").read_bytes()
        task, = yaml.safe_load(workflow)["workflow"]["tasks"]
        command = runpy.run_path(str(CONNECTOR / "sociavault.py"))[task["connector"]["command"]]
        for raw, expected in [
            ({"credits": 7}, 7),
            ({"success": True, "credits_used": 0, "data": {"credits": 0}}, 0),
            ({"success": True, "data": {"credits": 5}}, 5),
            ({"success": True, "credits": 5}, 5),
            ({"credits": None}, None),
            ({"success": True, "data": {}}, None),
            ({"success": False, "credits": 5}, None),
        ]:
            with self.subTest(raw=raw), patch("urllib.request.urlopen") as http:
                http.return_value.__enter__.return_value.read.return_value = json.dumps(raw).encode()
                result = command({"headers": {"api_key": "fixture"}})
                http.assert_called_once()
                self.assertIs(result["status"], expected is not None)
                if expected is None:
                    self.assertIsNone(result["data"])
                else:
                    self.assertEqual(result["data"]["credits"], expected)
