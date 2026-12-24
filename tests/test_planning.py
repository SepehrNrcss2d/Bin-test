import unittest

from bintest.config import ConfigError, RULES, read_json, validate_team
from bintest.planning import batches, build_plan, plan_retry


def team(name):
    return {"name": name, "archive": {"tag": "team-v1", "asset": name+".tar.gz"},
            "sha256": "a"*64, "start": "bin/start.sh", "release_confirmed": True}


class PlanningTests(unittest.TestCase):
    def setUp(self):
        self.catalog = {key: validate_team(key, team(key.title())) for key in ("td", "yushan", "helios")}
        self.rules = read_json(RULES)

    def plan(self, **kw):
        return build_plan({"team_a": "td", "team_b": "yushan", **kw}, self.catalog, self.rules)

    def test_sides_and_fixed_seed(self):
        plan = self.plan(games=3, seed_policy="fixed", seed=50)
        self.assertEqual([x["left"] for x in plan["matches"]], ["td", "yushan", "td"])
        self.assertEqual([x["seed"] for x in plan["matches"]], [50]*3)

    def test_all_modes_and_seed_pairing(self):
        self.assertEqual(len(self.plan(mode="single")["matches"]), 1)
        self.assertEqual(len(self.plan(mode="one-vs-all", team_b="yushan,helios")["matches"]), 4)
        self.assertEqual(len(self.plan(mode="round-robin", team_a="td,helios yushan",
                                       team_b="")["matches"]), 6)
        plan = self.plan(mode="compare", team_a="td yushan", team_b="helios", seed=13)
        self.assertEqual([m["seed"] for m in plan["matches"]], [13,14,13,14])

    def test_large_plan_and_continuous_batches(self):
        plan = self.plan(games=1024)
        self.assertEqual(len(batches(plan)), 256)
        self.assertEqual(sum(map(len, batches(plan).values())), 1024)
        plan = self.plan(mode="one-vs-all", team_b="yushan,helios", games=3, memory="continuous")
        self.assertEqual(list(map(len, batches(plan).values())), [3,3])

    def test_invalid_inputs(self):
        for options in ({"games": 0}, {"parallel": 21}, {"team_b": "td"},
                        {"name_b": "Td"}, {"name_a": "TD team"}, {"seed": 2147483647},
                        {"logs": "unknown"}, {"team_b": "unknown"}, {"mode": "bad"},
                        {"name_a": "team/escape"}, {"memory": "continuous", "games": 11},
                        {"swap": "invalid"}, {"retention": 0}):
            with self.subTest(options=options), self.assertRaises(ConfigError):
                self.plan(**options)

    def test_retry_carries_successful_results(self):
        old = self.plan(games=3)
        rows = [{"id": "m0001", "status": "invalid"}, {"id": "m0002", "status": "ok"}]
        retried = plan_retry(old, rows, self.catalog, self.rules)
        self.assertEqual(retried["pending"], ["m0001", "m0003"])
        self.assertEqual(retried["carry"], [rows[1]])
        self.assertEqual(retried["matches"], old["matches"])
        changed = {**self.catalog, "td": {**self.catalog["td"], "sha256": "b"*64}}
        with self.assertRaises(ConfigError):
            plan_retry(old, rows, changed, self.rules)

    def test_schema_permissions_and_template_arguments(self):
        spec = team("Rd")
        for update in ({"release_confirmed": False}, {"args": ["{name.__class__}"]},
                       {"start": "../start"}, {"workdir": "../work"},
                       {"archive": {"path": "docs/demo.zip"}},
                       {"args": ["{host!r}"]}):
            with self.subTest(update=update), self.assertRaises(ConfigError):
                validate_team("rs", spec | update)
