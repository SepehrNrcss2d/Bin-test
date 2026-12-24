from pathlib import Path
import tempfile
import unittest

from bintest.config import ConfigError, RULES, read_json
from bintest.protocol import monitor_frame
from bintest.records import match_stats


class Records(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.names = dict(name_left="Alpha", name_right="B_test", left="a", right="b")
        self.roster = " ".join(
            f"(({side} {n}) 0 0x1 {0 if side == 'l' else 8} {n-1} 0 0 0 0)"
            for side in "lr" for n in range(1, 12)
        )
        self.rcl = self.root / "match.rcl"
        self.rcg = self.root / "match.rcg"
        self.rcl.write_text("3000,0\t(referee half_time)\n"
                            "3001,0\t(referee yellow_card_l_2)\n"
                            "3002,0\t(referee yellow_card_l_2)\n"
                            "3002,0\t(referee red_card_l_2)\n"
                            "3002,1\t(referee foul_push_l)\n"
                            "3003,0\t(referee back_pass_r)\n"
                            "3099,0\tRecv B_test_3: (tackle 8)\n", encoding="utf-8")

    def game_log(self, live, end=6000, with_tail=True):
        self.rcg.write_text("ULG6\n(server_param (ball_size 0.085))\n"
                            "(player_type (id 0)(player_size 0.3)(kickable_margin 0.7))\n"
                            "(playmode 1 play_on)\n" + "\n".join(live) + "\n" +
                            (f"(playmode {end} time_over)\n(show {end} (b 0 0 0 0) {self.roster})\n"
                             f"(team {end} Alpha B_test 1 1)\n" if with_tail else ""), encoding="utf-8")

    def stats(self):
        return match_stats(self.rcg, self.rcl, self.names, read_json(RULES))

    def test_card_events_and_possession(self):
        self.game_log([f"(show 3004 (b {x} 0 0 0) {self.roster})" for x in [0.2]] +
                      [f"(show 3005 (b 8.2 0 0 0) {self.roster})",
                       f"(show 3006 (b 3 5 0 0) {self.roster})"])
        values = self.stats()
        self.assertIsNone(values["winner"])
        self.assertEqual(values["possession_left_pct"], 33.33)
        self.assertEqual(values["possession_right_pct"], 33.33)
        self.assertEqual(values["free_frames"], 1)
        self.assertEqual(values["yellow_cards_left"], 2)
        self.assertEqual(values["red_cards_left"], 1)
        self.assertEqual(values["fouls_called_left"], 1)
        self.assertEqual(values["other_violations_right"], 1)
        self.assertEqual(values["tackle_commands_right"], 1)

    def test_disconnect_and_red_card(self):
        for state in ("0", "0x80100"):
            roster = self.roster.replace("((l 2) 0 0x1 ", f"((l 2) 0 {state} ")
            self.game_log([f"(show {n} (b 0 0 0 0) {roster})" for n in range(3100, 3114)])
            if state == "0":
                with self.assertRaisesRegex(ConfigError, "absent"):
                    self.stats()
            else:
                self.assertEqual(self.stats()["end_cycle"], 6000)

    def test_truncated_and_early_end_rejected(self):
        for tail, cycle in [(False,6000),(True,5900)]:
            self.game_log([f"(show 1 (b 0 0 0 0) {self.roster})"], cycle, tail)
            with self.assertRaises(ConfigError):
                self.stats()

    def test_monitor_frame_and_names(self):
        frame = monitor_frame(f"(show 0 (pm 1) (tm Alpha B_test 0 0) (b 0 0 0 0) {self.roster})")
        self.assertEqual(len(frame.roster), 22)
        self.assertEqual(frame.names, ("Alpha", "B_test"))
        self.assertIsNone(monitor_frame("(player_param (random_seed 1200))"))
