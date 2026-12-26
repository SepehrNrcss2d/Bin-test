from pathlib import Path
import shutil
import tempfile
import unittest
import zipfile

from bintest.config import RULES, read_json, sha256_file, validate_team
from bintest.planning import build_plan
from bintest.records import aggregate
from bintest.runner import run_batch


class OfflineRunner(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        fixtures = Path(__file__).parent / "fixtures"
        self.server = self.root / "stub-server"
        shutil.copyfile(fixtures / "fake_server.py", self.server)
        self.server.chmod(0o755)
        shutil.copyfile(RULES.with_name("rc26-reference.json"), self.root / "rc26-reference.json")
        self.catalog = {}
        for key in ("alpha", "beta"):
            package = self.root / f"teams/packages/{key}.zip"
            package.parent.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(package, "w") as file:
                file.write(fixtures / "fake_player.py", "fake_player.py")
                file.writestr("start.sh", 'exec python3 fake_player.py "$@"\n')
                if key == "alpha":
                    file.writestr("fail-on-first", "")
            self.catalog[key] = validate_team(key, {
                "name": key.title(), "archive": {"path": str(package.relative_to(self.root))},
                "sha256": sha256_file(package), "start": "start.sh",
                "args": ["--host", "{host}", "--port", "{port}", "--name", "{name}"],
                "release_confirmed": True,
            })
        self.rules = read_json(RULES) | {"startup_timeout": 7, "match_timeout": 7}

    def test_lifecycle_retry_and_continuous_memory(self):
        plan = build_plan({"team_a": "alpha", "team_b": "beta", "games": 2, "logs": "all",
                           "memory": "continuous"}, self.catalog, self.rules)
        output = self.root / "incoming/batch-b001"
        self.assertEqual(run_batch(self.server, plan, "b001", self.root, output), 0)
        first = read_json(output / "result-m0001.json")
        second = read_json(output / "result-m0002.json")
        self.assertEqual([r["status"] for r in first["attempts"]], ["team_exit", "ok"])
        self.assertEqual([r["status"] for r in second["attempts"]], ["team_exit", "ok"])
        self.assertEqual([first["winner"], second["winner"]], ["alpha", "beta"])
        self.assertEqual(first["physics_seed"], 9876)
        self.assertEqual(first["player_seed"], 9876)
        self.assertEqual(first["registered_players"], 22)
        self.assertEqual(first["verified_parameters"], 209)
        self.assertEqual(first["missing_play_on"], 0)
        self.assertTrue(first["auto_mode"])
        self.assertFalse(first["synch_mode"])
        self.assertEqual(first["halftime_cycle"], 3000)
        self.assertEqual(first["end_cycle"], 6000)
        self.assertEqual(first["fouls_called_right"], 1)
        self.assertEqual(first["yellow_cards_right"], 1)
        self.assertEqual(first["kick_commands_left"], 1)
        self.assertEqual(first["possession_left_pct"], 100)
        self.assertIn("local memory count 1", (output / "m0001/attempt-2/left.stderr.log").read_text())
        self.assertIn("local memory count 2", (output / "m0002/attempt-2/right.stderr.log").read_text())
        self.assertTrue((output / "m0002/attempt-2/match.rcg.gz").is_file())
        report = self.root / "report"
        self.assertEqual(aggregate(plan, self.root/"incoming", report), 0)
        self.assertIn("بذر فیزیک مشترک", (report / "report.md").read_text())
        self.assertEqual({row["points"] for row in read_json(report/"standings.json")}, {3})

    def test_missing_results_do_not_count_as_draws(self):
        plan = build_plan({"team_a": "alpha", "team_b": "beta", "games": 1}, self.catalog, self.rules)
        report = self.root / "report"
        self.assertEqual(aggregate(plan, self.root/"absent", report), 1)
        self.assertEqual(read_json(report/"results.json")[0]["status"], "missing")
        self.assertEqual({r["played"] for r in read_json(report/"standings.json")}, {0})

    def test_failed_setup_keeps_result_and_marks_batch_unsuccessful(self):
        (self.root / "teams/packages/alpha.zip").unlink()
        plan = build_plan({"team_a": "alpha", "team_b": "beta", "games": 1}, self.catalog, self.rules)
        output = self.root / "incoming"
        self.assertEqual(run_batch(self.server, plan, "b001", self.root, output), 1)
        row = read_json(output / "result-m0001.json")
        self.assertEqual(row["status"], "setup_error")
        self.assertEqual(aggregate(plan, output, self.root / "report"), 1)
