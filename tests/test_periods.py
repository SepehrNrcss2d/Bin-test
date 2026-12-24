from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from bintest.config import ConfigError, RULES, read_json
from bintest.planning import build_plan, plan_retry
from bintest.protocol import BEFORE_KICK_OFF, TIME_OVER, MonitorFrame
from bintest.records import match_stats, standings
from bintest.rules import check_rules, periods, with_options
from bintest.runner import play_periods, server_arguments


DETAILS = {"left": "alpha", "right": "beta", "name_left": "Alpha", "name_right": "Beta"}


class PeriodTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.rcg = self.root / "match.rcg"
        self.rcl = self.root / "match.rcl"
        self.base = read_json(RULES)
        self.roster = " ".join(
            f"(({side} {n}) 0 0x1 {x} {n-1} 0 0 0 0)"
            for side, x in (("l", 0), ("r", 8)) for n in range(1, 12)
        )

    def frame(self, cycle):
        return f"(show {cycle} (b 0.3 0 0 0) {self.roster})\n"

    def record(self, extra, shootout, *, reg="1 1", after="1 1", penalty="4 0 3 1", event="penalty_winner_l"):
        timed_end = 8000 if extra else 6000
        terminal = timed_end + (324 if shootout else 0)
        self.rcg.write_text("ULG6\n(server_param (ball_size 0.085))\n"
                            "(player_type (id 0)(player_size 0.3)(kickable_margin 0.7))\n"
                            "(playmode 1 play_on)\n(team 1 Alpha Beta 0 0)\n"
                            + self.frame(1) + f"(team 4041 Alpha Beta {reg})\n"
                            + (f"(team 7400 Alpha Beta {after})\n" if extra else "")
                            + f"(playmode {terminal} time_over)\n" + self.frame(terminal)
                            + f"(team {terminal} Alpha Beta {after if extra else reg}"
                            + (f" {penalty}" if shootout else "") + ")\n", encoding="utf-8")
        self.rcl.write_text("3000,0\t(referee half_time)\n"
                            + ("6000,0\t(referee time_extended)\n7000,0\t(referee time_extended)\n"
                               if extra else "")
                            + (f"{terminal},0\t(referee {event})\n" if shootout else ""),
                            encoding="utf-8")

    def test_select_one_to_three_opponents_and_defaults(self):
        catalog = {key: {"name": key.title()} for key in ("alpha", "beta", "c", "d")}
        for count in (1, 2, 3):
            inputs = {"main_team": "alpha", "opponent_1": "beta",
                      "opponent_2": "c" if count > 1 else "none", "opponent_3": "d" if count > 2 else "none"}
            plan = build_plan(inputs, catalog, self.base)
            self.assertEqual(len(plan["matches"]), count*5)
            self.assertEqual(plan["matches"][0]["left"], "alpha")
            self.assertEqual(plan["matches"][1]["right"], "alpha")
        for inputs in ({"main_team": "none", "opponent_1": "beta"},
                       {"main_team": "alpha", "opponent_1": "none"},
                       {"main_team": "alpha", "opponent_1": "beta", "opponent_2": "beta"},
                       {"main_team": "alpha", "opponent_1": "alpha"}):
            with self.assertRaises(ConfigError):
                build_plan(inputs, catalog, self.base)

    def test_planner_retry_and_server_flags_for_four_profiles(self):
        catalog = {"alpha": {"name": "Alpha"}, "beta": {"name": "Beta"}}
        for extra, pen in ((False, False), (True, False), (False, True), (True, True)):
            with self.subTest(extra=extra, penalties=pen):
                plan = build_plan({"team_a": "alpha", "team_b": "beta", "games": 1,
                                   "extra_time": str(extra).lower(), "penalties": pen}, catalog, self.base)
                rule = plan["rules"]
                self.assertEqual(rule, with_options(self.base, extra, pen))
                self.assertEqual(plan_retry(plan, [], catalog, self.base)["rules"], rule)
                argv = server_arguments("/usr/bin/stub", rule, {"seed": 3}, True, (10, 11, 12), self.root)
                self.assertIn(f"server::nr_extra_halfs={2 if extra else 0}", argv)
                self.assertIn(f"server::penalty_shoot_outs={str(pen).lower()}", argv)
                self.assertEqual(periods(rule).starts, (0, 3000, 6000, 7000) if extra else (0, 3000))
                if extra:
                    self.assertIn("server::extra_half_time=100", argv)
                    self.assertIn("server::golden_goal=false", argv)
                if pen:
                    self.assertIn("server::pen_random_winner=false", argv)
                with self.assertRaises(ConfigError):
                    check_rules(rule | {"version": "0.0"}, self.base)

    def test_match_report_keeps_scores_separate_in_all_modes(self):
        for extra, pen, reg, after, phase in (
            (False, False, "2 1", "2 1", "regulation"),
            (True, False, "1 1", "2 1", "extra_time"),
            (False, True, "1 1", "1 1", "penalties"),
            (True, True, "1 1", "2 2", "penalties"),
        ):
            with self.subTest(phase=phase, extra=extra):
                self.record(extra, pen, reg=reg, after=after)
                row = match_stats(self.rcg, self.rcl, DETAILS, with_options(self.base, extra, pen))
                self.assertEqual(row["decided_by"], phase)
                self.assertEqual(row["extra_time_played"], extra)
                self.assertEqual(row["penalties_played"], pen)
                self.assertEqual(row["goals_left"], int(after[0]))
                self.assertEqual(row["regulation_goals_left"], int(reg[0]))
                self.assertEqual(row["penalty_goals_left"], 4 if pen else 0)
                table = standings([DETAILS | row | {"status": "ok"}], ["alpha", "beta"])
                self.assertEqual(table[0]["team"], "alpha")
                self.assertEqual(table[0]["wins"], 1)
                self.assertEqual(table[0]["scored"], int(after[0]))

    def test_decisive_regulation_skips_both_extensions(self):
        self.record(False, False, reg="4 0")
        row = match_stats(self.rcg, self.rcl, DETAILS, with_options(self.base, True, True))
        self.assertEqual(row["decided_by"], "regulation")
        self.assertFalse(row["extra_time_played"])
        self.assertFalse(row["penalties_played"])

    def test_penalty_draw_and_unfinished_requested_periods(self):
        self.record(True, True, penalty="4 6 4 6", event="penalty_draw")
        row = match_stats(self.rcg, self.rcl, DETAILS, with_options(self.base, True, True))
        self.assertIsNone(row["winner"])
        self.assertTrue(row["penalties_played"])
        self.record(False, False)
        for settings in ((True, False), (False, True)):
            with self.subTest(settings=settings), self.assertRaises(ConfigError):
                match_stats(self.rcg, self.rcl, DETAILS, with_options(self.base, *settings))

    def test_monitor_sends_kickoffs_for_extra_halves(self):
        monitor = Mock()
        names = ("Alpha", "Beta")
        monitor.frame.side_effect = [
            MonitorFrame(cycle, mode, names, {}) for cycle, mode in
            ((3000,BEFORE_KICK_OFF), (3000,BEFORE_KICK_OFF), (6000,BEFORE_KICK_OFF),
             (7000,BEFORE_KICK_OFF), (8100,TIME_OVER))
        ]
        server = Mock()
        server.poll.return_value = None
        play_periods(monitor, server, (), names, with_options(self.base, True, True))
        self.assertEqual(monitor.kickoff.call_count, 4)
