"""Regression cases for the public 2026 logs and the match supervisor."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from bintest.config import ConfigError, ROOT, RULES, load_catalog, read_json
from bintest.launch_players import TEAM_INTERVAL, launch
from bintest.planning import build_plan, plan_retry
from bintest.protocol import RED, TIME_OVER, MonitorFrame
from bintest.records import sample_possession
from bintest.rules import profile_label
from bintest.runner import MatchError, model_warnings, play_periods, server_arguments
from bintest.verification import LogAudit


class Profiles(unittest.TestCase):
    def setUp(self):
        self.rules = read_json(RULES)
        self.catalog = load_catalog(ROOT / "teams/catalog.json")

    def test_form_defaults_and_advanced_options(self):
        simple = {"main_team": "YuShan2026", "opponent_1": "HELIOS2026"}
        advanced = {"team_a": "yushan2026", "team_b": "helios2026",
                    "seed": "1200", "seed_policy": "server", "sync": "false"}
        for options in (simple, advanced):
            plan = build_plan(options, self.catalog, self.rules)
            self.assertEqual(profile_label(plan), "گروهی ۲۰۲۶")
            self.assertTrue(all(m["seed"] is None for m in plan["matches"]))
            args = server_arguments("server", plan["rules"], plan["matches"][0],
                                    plan["sync"], (6000, 6001, 6002), ROOT)
            self.assertFalse(any("random_seed" in arg for arg in args))
            for flag in ("auto_mode=true", "synch_mode=false", "connect_wait=5000",
                         "kick_off_wait=100", "game_over_wait=100", "simulator_step=100"):
                self.assertIn("server::" + flag, args)
        cup = advanced | dict(extra_time=True, penalties=True)
        self.assertEqual(profile_label(build_plan(cup, self.catalog, self.rules)), "حذفی ۲۰۲۶")
        for updates in (dict(sync=True), dict(seed_policy="fixed"), dict(penalties=False)):
            self.assertEqual(profile_label(build_plan(cup | updates, self.catalog, self.rules)),
                             "تنظیمات سفارشی")

    def test_fra_guard_targets_only_affected_archive_and_sync(self):
        options = dict(team_a="fra-united", team_b="yushan2026")
        self.assertFalse(build_plan(options, self.catalog, self.rules)["sync"])
        with self.assertRaisesRegex(ConfigError, "done"):
            build_plan(options | dict(sync=True), self.catalog, self.rules)
        self.catalog["fra-united"]["sha256"] = "a" * 64
        self.assertTrue(build_plan(options | dict(sync=True), self.catalog, self.rules)["sync"])

    def test_retry_cannot_mix_old_clock_with_current_runner(self):
        old = build_plan(dict(team_a="fra-united", team_b="yushan2026"), self.catalog, self.rules)
        del old["rules"]["timing"]
        with self.assertRaisesRegex(ConfigError, "زمان‌بندی"):
            plan_retry(old, [], self.catalog, self.rules)


class ClientLifecycle(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)

    @patch("bintest.launch_players.time.sleep")
    @patch("bintest.launch_players.subprocess.Popen")
    def test_twelve_foreground_clients_with_original_arguments(self, popen, sleep):
        children = [Mock() for _ in range(12)]
        popen.side_effect = children
        for n, child in enumerate(children, 1):
            child.poll.side_effect = [None, 0] if n < 12 else [0]
        cmd = ["./start", "172.20.0.1", "."]
        launch(cmd, self.folder)
        self.assertEqual([c.args[0] for c in popen.call_args_list],
                         [cmd + [str(n)] for n in range(1, 13)])
        self.assertEqual([c.args[0] for c in sleep.call_args_list[:11]], [2] * 11)
        self.assertEqual(TEAM_INTERVAL, 25)
        self.assertTrue((self.folder / "12").is_file())

    def play_with_exit(self, status):
        names = ("Alpha", "Beta")
        server, monitor = Mock(), Mock()
        server.poll.return_value = None
        (self.folder / "7").touch()
        frames = [MonitorFrame(n, 3, names, {("l", 7): status}) for n in range(50, 55)]
        monitor.frame.side_effect = frames + [MonitorFrame(6000, TIME_OVER, names, {})]
        with patch("bintest.runner.time.monotonic", side_effect=range(100)):
            play_periods(monitor, server, (), names, read_json(RULES), [("l", self.folder)])

    def test_dismissed_player_can_exit(self):
        self.play_with_exit(RED)

    def test_active_player_exit_fails(self):
        with self.assertRaisesRegex(MatchError, "client 7"):
            self.play_with_exit(1)

    def test_model_warning_is_preserved_without_binary_output(self):
        log = self.folder / "stderr"
        log.write_bytes(b"Neither \x01 nor \x01.net can be opened\nplayer ready\n")
        self.assertEqual(model_warnings(log), 1)


class RecordingIntegrity(unittest.TestCase):
    def setUp(self):
        self.names = ("A", "B")
        self.audit = LogAudit(dict(name_left="A", name_right="B", seed=None),
                              read_json(RULES), False, self.names, 77)
        self.score = dict(end_cycle=6000, extra_time_played=False, penalties_played=False)
        self.scores = [(6000, self.names, (0, 0), (0, 0, 0, 0))]
        self.roster = {(s, n): 9 if n == 1 else 1 for s in "lr" for n in range(1, 12)}

    def fill(self, seed=77, drift=None):
        for name, fields in self.audit.expected.items():
            settings = dict(fields)
            if name == "player_param":
                settings["random_seed"] = seed
            if name == "server_param" and drift:
                settings.update(drift)
            self.audit.header(name, "".join(f"({k} {v})" for k, v in settings.items()))
        self.audit.frame(1, self.roster)
        self.audit.last = 5999
        self.audit.frame(6000, self.roster)
        for cycle, event in [(0, "kick_off_l"), (3000, "kick_off_r"), (6000, "time_up"),
                             (6000, "time_over")]:
            self.audit.referee(cycle, event)
        for team in self.names:
            self.audit.client(f"0,22 Recv {team}_Coach: (init {team} (version 19))")
            for n in range(1, 12):
                goalie = " (goalie)" if n == 1 else ""
                self.audit.client(f"0,{n} Recv {team}_{n}: (init {team} (version 19){goalie})")
                for cycle in range(1, 6000, 100):
                    self.audit.client(f"{cycle},0 Recv {team}_{n}: (turn 0)")

    def finish(self):
        return self.audit.finish(self.score, self.scores)

    def test_ball_formats_and_free_ball_are_distinct_from_missing(self):
        for prefix, expect in [("((b) 0.1 0 0 0)", "l"), ("(b 2 0 0 0)", "free"), ("", "missing")]:
            line = f"(show 4 {prefix} ((l 1) 0 0x9 0 0 0 0))"
            self.assertEqual(sample_possession(line, .085, {0: 1.0}), expect)

    def test_configuration_drift_rejected(self):
        with self.assertRaisesRegex(ConfigError, "ball_decay"):
            self.fill(drift={"ball_decay": ".9"})

    def test_unexpected_player_seed_rejected(self):
        self.fill(seed=99)
        with self.assertRaisesRegex(ConfigError, "player seed"):
            self.finish()

    def test_registration_and_coach_checks(self):
        self.fill()
        self.assertEqual(self.finish()["coach_count"], 2)
        del self.audit.registered["B", "Coach"]
        with self.assertRaisesRegex(ConfigError, "Missing online coach"):
            self.finish()

    def test_silence_checked_until_dismissal(self):
        self.fill()
        self.audit.last_recv["B", "7"] = 5800
        self.audit.referee(5810, "red_card_r_7")
        self.assertEqual(self.finish()["max_silent_cycles"], 99)
        self.audit.dismissed.clear()
        with self.assertRaisesRegex(ConfigError, "silent"):
            self.finish()

    def test_goal_or_cycle_gap_without_evidence_is_rejected(self):
        self.fill()
        self.audit.gaps.add(3000)
        self.finish()
        self.audit.gaps.add(3999)
        with self.assertRaisesRegex(ConfigError, "cycle coverage"):
            self.finish()
        self.audit.gaps.clear()
        self.audit.referee(4040, "goal_l_1")
        with self.assertRaisesRegex(ConfigError, "Goals disagree"):
            self.finish()

    def test_bad_roster_and_out_of_sequence_goal_rejected(self):
        self.roster["l", 1] = 1
        with self.assertRaisesRegex(ConfigError, "goalkeeper"):
            self.audit.frame(1, self.roster)
        with self.assertRaisesRegex(ConfigError, "referee goal"):
            self.audit.referee(4040, "goal_l_2")
