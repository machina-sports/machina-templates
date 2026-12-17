import runpy
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import yaml

ROOT = Path(__file__).resolve().parents[1] / "agent-templates/world-cup-intelligence"


def load(file):
    return yaml.safe_load((ROOT / file).read_text())


class SportsIntelligence(unittest.TestCase):
    def test_disabled_schedule_and_commands(self):
        paths = {
            entry["path"]
            for entry in load("_install.yml")["datasets"]
            if "path" in entry
        }
        for name in (
            "sports-intelligence",
            "agents/sports-intelligence-agent",
            "workflows/sports-intelligence-collect",
            "workflows/sports-intelligence-rankings",
        ):
            self.assertIn(name + ".yml", paths)
        agent = load("agents/sports-intelligence-agent.yml")["agent"]
        self.assertEqual(agent["status"], "inactive")
        self.assertEqual(agent["context"], {"status": "inactive"})
        # config-frequency drives a second, legacy scheduler; with the job it
        # would run the monitor twice per minute.
        self.assertNotIn("config-frequency", repr(agent))
        self.assertEqual(
            [w["name"] for w in agent["workflows"]], ["sports-intelligence-collect"]
        )
        (job,) = agent["jobs"]
        self.assertEqual(
            (job["target"], job["type"], job["interval"], job["enabled"]),
            (agent["name"], "agent", 60, True),
        )
        connector = load("sports-intelligence.yml")["connector"]
        commands = {c["value"] for c in connector["commands"]}
        self.assertEqual(commands, {"collect_market_batch", "paper_rankings"})
        ns = runpy.run_path(str(ROOT / connector["filename"]))
        for suffix in ("collect", "rankings"):
            workflow = load(f"workflows/sports-intelligence-{suffix}.yml")["workflow"]
            self.assertEqual(len(workflow["tasks"]), 1)
            task = workflow["tasks"][0]
            self.assertEqual(task["type"], "connector")
            self.assertEqual(task["connector"]["name"], connector["name"])
            command = task["connector"]["command"]
            self.assertIn(command, commands)
            self.assertTrue(callable(ns[command]))

    def test_fail_closed_without_snapshot_retention(self):
        fn = runpy.run_path(str(ROOT / "sports-intelligence.py"))[
            "collect_market_batch"
        ]
        monitor, collection = Mock(), Mock()
        monitor.SNAPSHOT = "sports:market-snapshot"
        ttl = {"key": [("created", 1)], "expireAfterSeconds": 90 * 86400}
        collection.index_information.return_value = {"expire_snapshots_90d": ttl}
        with patch.dict(fn.__globals__, _runtime=lambda: (monitor, collection)):
            with self.assertRaises(RuntimeError):
                fn({})
            monitor.cycle.assert_not_called()
            ttl["partialFilterExpression"] = {"name": monitor.SNAPSHOT}
            monitor.cycle.return_value = {"baseline": 1}
            self.assertEqual(fn({})["data"]["counts"], {"baseline": 1})

    def test_runtime_imports_mounted_scripts_from_app_directory_only(self):
        try:
            import celery.utils.imports  # noqa: F401
        except ImportError:
            self.skipTest("celery is not installed")
        import os
        import sys
        import tempfile
        import types

        runtime = runpy.run_path(str(ROOT / "sports-intelligence.py"))["_runtime"]
        database = types.ModuleType("core.system.database")
        database.MongoDBConnection = Mock()
        stubs = {
            "core": types.ModuleType("core"),
            "core.system": types.ModuleType("core.system"),
            "core.system.database": database,
        }
        previous = os.getcwd()
        with tempfile.TemporaryDirectory() as app:
            (Path(app) / "scripts").mkdir()
            (Path(app) / "scripts/__init__.py").write_text("")
            (Path(app) / "scripts/market_mongo.py").write_text("COLLECTION = 'si'\n")
            os.chdir(app)
            # Celery drops the working directory from sys.path after -A core.
            path = [p for p in sys.path if p not in ("", ".", app)]
            try:
                with patch.dict(sys.modules, stubs), patch.object(sys, "path", path):
                    sys.modules.pop("scripts", None)
                    sys.modules.pop("scripts.market_mongo", None)
                    with self.assertRaises(RuntimeError):
                        runtime()
                    with patch("pathlib.Path.cwd", return_value=Path("/usr/src/app")):
                        monitor, _ = runtime()
                    self.assertEqual(monitor.COLLECTION, "si")
                    self.assertEqual(
                        Path(monitor.__file__).resolve().parent, (Path(app) / "scripts").resolve()
                    )
                    self.assertNotIn(app, sys.path)
                    database.MongoDBConnection.return_value.get_collection.assert_called_with("si")
            finally:
                os.chdir(previous)
                sys.modules.pop("scripts", None)
                sys.modules.pop("scripts.market_mongo", None)

    def test_patch_keeps_service_selector_and_api_image(self):
        renderer = runpy.run_path(
            str(ROOT / "infrastructure/sports-intelligence/render.py")
        )
        with patch("subprocess.check_output", return_value="# offline"):
            bundle, delta = renderer["render"](ROOT)
        self.assertTrue(bundle["immutable"])
        self.assertEqual(set(delta["spec"]), {"template"})
        template = delta["spec"]["template"]
        self.assertEqual(
            template["metadata"]["labels"],
            {"machina.gg/capability": "sports-intelligence"},
        )
        api, worker = template["spec"]["containers"]
        self.assertNotIn("image", api)
        self.assertTrue(worker["name"].endswith("-worker-normal"))
        self.assertRegex(worker["image"], r"@sha256:[0-9a-f]{64}$")
        self.assertTrue(all(x["volumeMounts"][0]["readOnly"] for x in (api, worker)))
