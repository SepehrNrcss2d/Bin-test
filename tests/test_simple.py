import unittest

from bintest.config import ConfigError, ROOT, load_catalog
from bintest.rules import profile_label
from bintest.runner import server_arguments
from bintest.simple import PORTS, simple_plan


class SimplePlanTests(unittest.TestCase):
    def setUp(self):
        self.catalog = load_catalog(ROOT / "teams/catalog.json")

    def test_sequential_games_swap_sides_and_reuse_seed_in_pairs(self):
        plan = simple_plan(dict(main_team="YuShan2026", opponent_1="ITAndroids",
                                rounds="4", half_time="60"), self.catalog)
        self.assertEqual(profile_label(plan), "تست ساده")
        self.assertEqual(plan["parallel"], 1)
        rows = plan["matches"]
        self.assertEqual([m["left"] for m in rows], ["yushan2026", "itandroids"] * 2)
        self.assertEqual([m["seed"] for m in rows], [75000, 75000, 75001, 75001])
        self.assertTrue(all(m["sync"] for m in rows))
        flags = server_arguments("server", plan["rules"], rows[0], rows[0]["sync"], PORTS, ROOT)
        for flag in ("synch_mode=true", "synch_offset=1", "kick_off_wait=35", "connect_wait=1000000",
                     "game_over_wait=10", "half_time=60", "penalty_shoot_outs=false", "nr_extra_halfs=0"):
            self.assertIn("server::" + flag, flags)

    def test_sync_fallback_applies_only_to_the_affected_pair(self):
        plan = simple_plan(dict(main_team="HELIOS2026", opponent_1="FRA-UNIted",
                                opponent_2="Oxsy"), self.catalog)
        self.assertEqual([m["sync"] for m in plan["matches"]], [False, True])
        self.assertEqual(plan["rules"]["half_time"], 300)
        self.assertEqual(plan["logs"], "failed")

    def test_invalid_input_rejected_before_launch(self):
        inputs = dict(main_team="YuShan2026", opponent_1="ITAndroids")
        for updates in (dict(half_time=0), dict(rounds=0), dict(opponent_2="ITAndroids")):
            with self.subTest(updates=updates), self.assertRaises(ConfigError):
                simple_plan(inputs | updates, self.catalog)
