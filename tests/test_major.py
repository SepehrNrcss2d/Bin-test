"""Major Test checks use synthetic data only. No clients or server are launched."""
import csv
from concurrent.futures import ThreadPoolExecutor
import io
import itertools
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from threading import Barrier
import unittest
from unittest.mock import patch
from xml.etree import ElementTree

from bintest.config import ConfigError, REPO, ROOT, read_json, write_json
from bintest.major import (ENGINES, EMPTY, FIELDS, LOCK, MEMORY, MODES, SIDES, SLOTS,
                           budget, checked_seeds, parse, presets, preview_specs, seed_set, series_plan)
from bintest.major_history import baseline, compare, snapshot, verify_source
from bintest.major_job import aggregate, perform
from bintest.major_report import (COLUMNS, export, read_series, report, series_data,
                                  valid_game, version)
from bintest.planning import MAX_SEED
from bintest.runner import MatchError, server_arguments
from bintest.selective import OWNER_ID, trusted
from tools.refresh_selection import MAJOR, WORKFLOW, render_major

LOCKED = read_json(LOCK)
TEAMS = LOCKED["teams"]
LABELS = [t["label"] for t in TEAMS.values()]
ENV = dict(GITHUB_REPOSITORY=REPO, GITHUB_REPOSITORY_ID="1510666926",
           GITHUB_REPOSITORY_OWNER_ID=str(OWNER_ID), GITHUB_ACTOR_ID=str(OWNER_ID),
           GITHUB_ACTOR=REPO.split("/")[0], GITHUB_TRIGGERING_ACTOR=REPO.split("/")[0],
           GITHUB_REF="refs/heads/main", GITHUB_EVENT_NAME="workflow_dispatch",
           GITHUB_WORKFLOW_REF=REPO+"/.github/workflows/major-test.yml@refs/heads/main",
           GITHUB_RUN_ATTEMPT="1")
FORM = dict(mode=MODES[1], main_team="MyTD01", opponent_1="YuShan2026", seed="42")


def sample(match):
    score = (2, 1) if match["game"] % 3 else (0, 0)
    out = dict(player_seed=match["seed"] if match["seed"] is not None else 101,
               physics_seed=101, winner=match["left"] if score[0] else None,
               penalties_played=False, extra_time_played=False, extra="PRIVATE_CANARY")
    for i, side in enumerate(("left", "right")):
        out["goals_"+side] = out["regulation_goals_"+side] = score[i]
        out["penalty_goals_"+side] = 0
        out["possession_"+side+"_pct"] = None if match["game"] == 2 else 60-20*i
        for key in COLUMNS:
            out[key+"_"+side] = i+1
    return out


def series(req, i, bundle, cutoff=None):
    plan = series_plan(req, i, bundle)
    versions = {k:version(k, v) for k,v in plan["teams"].items()}
    rows = [valid_game(req, plan, m, sample(m)) for m in plan["matches"][:cutoff]]
    return series_data(req, i, plan, versions, rows,
                       "team_exit" if cutoff is not None else None)


def document(req):
    seeds = seed_set(req)
    return report(req, seeds, [series(req,i,seeds) for i in range(len(req.opponents))], "123")


class MajorForm(unittest.TestCase):
    def test_workflow_and_legacy_boundaries(self):
        body = MAJOR.read_text()
        self.assertEqual(render_major(body, LOCKED), body)
        self.assertEqual(body.count("# choices-all"), 6)
        self.assertIn('name: Major Test\n', body)
        self.assertIn('environment: archive-read', body)
        self.assertIn('fail-fast: true', body)
        self.assertIn('if: always()', body)
        self.assertEqual(body.count('secrets.'), 1)
        self.assertIn('run: python3 -m bintest.major_job fetch', body)
        self.assertNotIn('actions/cache', body)
        self.assertNotIn('pull_request', body)
        self.assertNotIn('write', body)
        for pin in re.findall(r'uses: ([^\s]+)',body):
            self.assertRegex(pin, r'^actions/[\w-]+@[0-9a-f]{40}$')
        self.assertEqual(body.split('\n  runtime:\n')[1].split('\n  series:\n')[0],
                         WORKFLOW.read_text().split('\n  runtime:\n')[1].split('\n  series:\n')[0])
        self.assertIn("default: "+MODES[0], WORKFLOW.read_text())
        self.assertEqual(body.count('if: inputs.mode == '), 2)
        fresh = dict(LOCKED, teams=TEAMS | {"test":dict(label="Sample", group="td")})
        self.assertEqual(render_major(body, fresh).count('"Sample"'), 6)
        with self.assertRaises(ConfigError):
            render_major(body.replace("default: "+EMPTY,"default: MyTD01",1), LOCKED)
        self.assertTrue(trusted(ENV, major=True))
        self.assertFalse(trusted(ENV))
        for key in ENV:
            self.assertFalse(trusted(ENV | {key:"invalid"}, major=True))
        self.assertFalse(trusted(ENV | {"RUNNER_DEBUG":"1"}, major=True))

    def test_real_form_defaults_plan_cli_and_input_redaction(self):
        header = MAJOR.read_text().split("\npermissions:")[0]
        defaults = {k:v.strip("'") for k,v in re.findall(
            r"^      (\w+):\n(?:        [^\n]*\n)*?        default: (.+)$", header, re.M)}
        self.assertEqual(set(defaults), FIELDS)
        self.assertLessEqual(len(defaults), 25)
        self.assertEqual(defaults["mode"], MODES[1])
        values = defaults | dict(main_team="MyTD01", **dict(zip(SLOTS, LABELS[1:6])))
        r = parse(values)
        self.assertTrue(r.fresh and r.simple and not r.validate)
        self.assertEqual((r.parallel, r.games, r.seed, r.settings["retention"]), (5,5,"auto",14))
        self.assertTrue(r.settings["charts"] and r.settings["stats"] == "all")
        with tempfile.TemporaryDirectory() as work:
            event, output, summary = [Path(work)/name for name in ("dispatch","outputs","summary")]
            def cli(updates, env=None):
                write_json(event, dict(inputs=values | updates))
                for p in (output, summary):
                    p.write_text("")
                return subprocess.run([sys.executable, "-m", "bintest.major_job", "plan"],
                    cwd=ROOT, capture_output=True, timeout=10, text=True,
                    env=(ENV if env is None else env) | dict(GITHUB_EVENT_PATH=str(event),
                        GITHUB_OUTPUT=str(output), GITHUB_STEP_SUMMARY=str(summary), RUNNER_TEMP=work))
            for mode in MODES:
                proc = cli(dict(mode=mode))
                self.assertEqual(proc.returncode, 0, proc.stderr)
                results = {k:json.loads(v) for k,v in (line.split("=",1) for line in output.read_text().splitlines())}
                self.assertEqual(results["parallel"], 5)
                self.assertEqual(len(results["matrix"]["include"]), 5)
                self.assertEqual(results["timeout"], 15 if mode == MODES[0] else 83)
                self.assertIn("25", summary.read_text())
                self.assertIn(mode, summary.read_text())
            for updates, env in [({"advanced":'{"bad":"canary"}'}, ENV),
                                 ({"main_team":"canary\n::notice::"}, ENV),
                                 ({}, ENV | {"GITHUB_RUN_ATTEMPT":"2"})]:
                proc = cli(updates, env)
                self.assertNotEqual(proc.returncode, 0)
                self.assertNotIn("canary", proc.stderr + proc.stdout)
                self.assertEqual(output.read_text()+summary.read_text(), "")

    def test_every_pair_both_engines_and_empty_slots(self):
        for (main, other), engine in itertools.product(itertools.permutations(TEAMS, 2), ENGINES):
            r = parse(dict(mode=MODES[0], engine=engine, main_team=TEAMS[main]["label"],
                           opponent_1=EMPTY, opponent_3="", opponent_5=TEAMS[other]["label"]))
            self.assertEqual(r.pair(0)["ids"], (main, other))
            self.assertEqual(r.parallel, 1)
            p = series_plan(r, 0, seed_set(r))
            self.assertEqual(len(p["matches"]), 5)
            self.assertEqual(p["retries"], 0)
            self.assertEqual([m["left"] for m in p["matches"]], [main,other,main,other,main])
            for m in p["matches"]:
                self.assertNotEqual(m["name_left"], m["name_right"])
                self.assertEqual(m.get("sync", p["sync"]), r.simple and "fra-united" not in (main,other))

    def test_one_to_five_and_presets(self):
        for n in range(1,6):
            slots = dict(zip(SLOTS, LABELS[1:n+1]))
            for limit in range(1,6):
                req = parse(FORM | slots | dict(parallel=limit))
                self.assertEqual(len(req.opponents),n)
                self.assertEqual(req.parallel, min(n,limit))
        for title, ids in presets(TEAMS).items():
            main = next(k for k in TEAMS if k not in ids)
            req = parse(dict(main_team=TEAMS[main]["label"], preset=title, mode=MODES[0]))
            self.assertEqual(req.opponents,tuple(ids))
            with self.assertRaises(ConfigError):
                parse(dict(main_team=TEAMS[ids[0]]["label"], preset=title, mode=MODES[0]))
        with patch("bintest.major.PRESETS", new=LOCK), self.assertRaises(ConfigError):
            presets(TEAMS)

    def test_reject_ambiguity_and_bad_fields(self):
        for update in (dict(main_team=EMPTY), dict(opponent_1=""), dict(opponent_3="YuShan2026"),
                       dict(opponent_5="MyTD01"), dict(opponent_2="../../unknown"),dict(opponent_6="Oxsy"),
                       dict(preset=next(iter(presets(TEAMS)))), dict(preset="other"),dict(main_team="mytd01"),
                       dict(parallel=6), dict(parallel=0),dict(games=-2),dict(games="2e3"),
                       dict(games=25), dict(engine=ENGINES[0],games=11), dict(mode=""),
                       dict(seed=MAX_SEED),dict(seed="previous"),dict(compare="0123"),
                       dict(compare='123\n'),dict(compare="1;id"),dict(compare="https://invalid"),
                       dict(advanced='{"retention":91}'),dict(advanced='{"speed":"invalid"}'),
                       dict(advanced='{"charts":"true"}'),dict(advanced='{"retention":true}'),
                       dict(advanced='{"charts":true,"charts":false}'),dict(advanced='[]'),
                       dict(advanced='{"timeout":82}'),dict(advanced='{"timeout":346}'),
                       dict(advanced='{"knockout":true}'),dict(advanced='{"half_time":20000}'),
                       dict(engine=ENGINES[0],advanced='{"half_time":299}')):
            with self.subTest(update=update), self.assertRaises(ConfigError):
                parse(FORM | update)
                seed_set(parse(FORM | update))
        with self.assertRaises(ConfigError):
            parse(dict(main_team="MyTD01",opponent_1="Oxsy"))

    def test_speeds_seed_and_budget(self):
        req = parse(FORM | dict(games=24))
        self.assertEqual(budget(req), 339)
        r = parse(FORM | dict(engine=ENGINES[0], games=10, seed="auto",advanced='{"knockout":true}'))
        self.assertEqual(budget(r), 318)
        p = series_plan(r,0,seed_set(r))
        self.assertFalse(p["sync"])
        self.assertTrue(all(m["seed"] is None for m in p["matches"]))
        self.assertEqual(p["rules"]["half_time"],300)
        self.assertTrue(p["rules"]["penalty_shoot_outs"])
        r = parse(FORM | dict(opponent_2="Oxsy"))
        self.assertEqual(seed_set(r)["rows"], [[42,42,43,43,44],[45,45,46,46,47]])
        with self.assertRaises(ConfigError):
            checked_seeds(r, {"base":42,"rows":[[42]*5,[0]*5]})
        for side in SIDES[1:]:
            r = parse(FORM | dict(side=side, advanced='{"speed":"realtime","half_time":100,"timeout":200}'))
            p = series_plan(r,0,seed_set(r))
            self.assertTrue(all((m["left"]==r.main) == (side == SIDES[1]) for m in p["matches"]))
            self.assertTrue(all(m["sync"] is False for m in p["matches"]))
            self.assertEqual(p["rules"]["half_time"],100)
            self.assertEqual(budget(r),200)
            self.assertEqual([m["seed"] for m in p["matches"]], list(range(42,47)))
            flags = server_arguments("server",p["rules"],p["matches"][0],False,(1,2,3),Path("/tmp"))
            self.assertIn("player::random_seed=42", flags)
            self.assertIn("server::synch_mode=false", flags)


class MajorExecution(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.temp = Path(work.name)
        self.runtime = self.temp/"server"
        (self.runtime/"bin").mkdir(parents=True)
        (self.runtime/"bin/rcssserver").touch()  # not executable
        self.summary = self.temp/"summary"
        self.outputs = self.temp/"outputs"

    def test_five_independent_series_in_parallel(self):
        req = parse(dict(mode=MODES[1], main_team="MyTD01", memory=MEMORY[1], games=2,
                         **dict(zip(SLOTS, LABELS[1:6]))))
        seeds = seed_set(req)
        together = Barrier(req.parallel, timeout=15)

        def prepare(pair, teams, root):
            paths = {k:root/k for k in pair["ids"]}
            for path in paths.values():
                path.mkdir()
            return paths

        def synthetic(server, m, plan, dirs, logs, label):
            memory = dirs[req.main]/"state"
            if m["game"] == 1:
                self.assertFalse(memory.exists())
                memory.write_text(label)
                together.wait()
            self.assertEqual(memory.read_text(), label)
            if label == req.opponents[0]:
                raise MatchError("stalled","fixture")
            return sample(m)

        def job(i):
            with tempfile.TemporaryDirectory(dir=self.temp) as root:
                return perform(req,i,seeds,preview_specs(req,i),Path(root),self.runtime,req.opponents[i])

        with patch("bintest.isolated.prepare", side_effect=prepare), \
             patch("bintest.isolated.play", side_effect=synthetic), \
             ThreadPoolExecutor(max_workers=req.parallel) as pool:
            items = list(pool.map(job,range(5)))
        self.assertEqual([s["stats"]["valid"] for s in items],[0,2,2,2,2])
        self.assertEqual(items[0]["matches"][0]["reason"],"stalled")
        self.assertFalse(list(self.temp.rglob("state")))

    def test_isolation_learning_and_technical_failures(self):
        for memory in MEMORY:
            req = parse(FORM | dict(memory=memory, opponent_2="Oxsy", opponent_3="MyTD02S"))
            bundle = seed_set(req)
            calls = []
            def prepare(pair, teams, root):
                paths = {k:root/k for k in pair["ids"]}
                for p in paths.values():
                    p.mkdir()
                return paths
            def simulate(server, m, plan, dirs, logs, label):
                self.assertEqual(len(set(dirs.values())), 2)
                self.assertFalse(any(log.exists() for log in calls))
                calls.append(logs)
                (logs/"raw").write_text("PRIVATE_CANARY")
                for k, directory in dirs.items():
                    state = directory/"state"
                    if req.fresh or m["game"]==1:
                        self.assertFalse(state.exists())
                    else:
                        self.assertEqual(state.read_text(), k+str(m["game"]-1))
                    state.write_text(k+str(m["game"]))
                if "yushan2026" in dirs and m["game"]==2:
                    raise MatchError("team_exit", "PRIVATE_CANARY")
                return sample(m)
            items = []
            with patch("bintest.isolated.prepare", side_effect=prepare), \
                 patch("bintest.isolated.play", side_effect=simulate):
                for i in range(3):
                    with tempfile.TemporaryDirectory(dir=self.temp) as root:
                        items.append(perform(req,i,bundle,preview_specs(req,i),Path(root),self.runtime,"test"))
            self.assertEqual(len(calls), 12)
            self.assertFalse(any(log.exists() for log in calls))
            self.assertEqual([r["status"] for r in items[0]["matches"]],
                             ["valid","invalid","skipped","skipped","skipped"])
            self.assertTrue(items[1]["stats"]["complete"] and items[2]["stats"]["complete"])
            d = report(req,bundle,items,"123")
            self.assertFalse(d["complete"])
            self.assertEqual([d["total"][k] for k in ("planned","valid","invalid","skipped")],[15,11,1,3])
            self.assertNotIn("PRIVATE_CANARY", json.dumps(d))

    def test_validation_can_never_call_play_and_shared_errors_fail(self):
        with patch("bintest.isolated.prepare",side_effect=lambda a,t,p: t), \
             patch("bintest.isolated.play") as play:
            req = parse(FORM | dict(mode=MODES[0]))
            item = perform(req,0,seed_set(req),preview_specs(req,0),self.temp,None,"test")
            self.assertEqual([r["status"] for r in item["matches"]], ["planned"]*5)
            play.assert_not_called()
        for error in (ConfigError("server version"),ConfigError("RCG setting mismatch: sample"),
                      ConfigError("Docker run failed: PRIVATE_CANARY"),RuntimeError("infrastructure")):
            req = parse(FORM | dict(memory=MEMORY[1]))
            with patch("bintest.isolated.prepare",side_effect=lambda a,t,p: t), \
                 patch("bintest.isolated.play",side_effect=error) as play, self.assertRaises(type(error)):
                perform(req,0,seed_set(req),preview_specs(req,0),self.temp,self.runtime,"test")
            self.assertEqual(play.call_count,1)

    def test_report_and_publish_only_allowlisted_data(self):
        r = parse(FORM | dict(games=3))
        data = document(r)
        s = data["total"]
        self.assertEqual([s[k] for k in ("valid","wins","draws","losses","scored","conceded",
                                        "goal_difference","points","left_games","right_games")],
                         [3,1,1,1,3,3,0,4,2,1])
        self.assertEqual((s["mean_goals"],s["mean_conceded"],s["win_pct"]),(1,1,33.3))
        self.assertEqual((s["main_possession_games"],s["main_mean_possession_pct"]),(2,60))
        self.assertEqual((s["main_kick_commands"],s["opponent_kick_commands"]),(4,5))
        dest = self.temp/"report"
        text = export(data,r,dest)
        self.assertIn("33.3",text)
        self.assertEqual(text,(dest/"report.md").read_text())
        self.assertEqual(data,read_json(dest/"report.json"))
        with (dest/"report.csv").open() as f:
            rows = list(csv.DictReader(f))
        self.assertEqual((rows[-1]["points"],rows[-1]["goal_difference"]),("4","0"))
        self.assertEqual(rows[1]["possession_left_pct"], "")
        self.assertEqual(rows[1]["right"],r.main)
        self.assertEqual(rows[0]["player_seed"], "42")
        ElementTree.parse(dest/"win-rate.svg")
        self.assertFalse(any("PRIVATE_CANARY" in p.read_text() for p in dest.iterdir()))
        self.assertNotIn("sha256",text)
        for fmt,ext in (("Markdown","md"),("CSV","csv"),("JSON","json")):
            r = parse(FORM | dict(formats=fmt,report="خلاصه",advanced='{"stats":"basic","charts":false}'))
            d = document(r)
            text = export(d,r,self.temp/fmt)
            self.assertEqual([p.name for p in (self.temp/fmt).iterdir()],["report."+ext])
            self.assertNotIn("mermaid", text)
            self.assertIsNone(d["total"]["main_yellow_cards"])
            self.assertNotIn("kick_commands_left",d["series"][0]["matches"][0])

    def test_invalid_is_not_draw_and_missing_is_unknown(self):
        r = parse(FORM | dict(opponent_5="Oxsy"))
        bundle = seed_set(r)
        write_json(self.temp/"series-results/series-1.json",series(r,0,bundle,0))
        env = dict(SERIES_JOB="failure",GITHUB_STEP_SUMMARY=str(self.summary),GITHUB_OUTPUT=str(self.outputs))
        with patch.dict(os.environ,env,clear=True):
            aggregate(r,self.temp,bundle,"700")
        self.assertEqual(self.outputs.read_text(),"ok=false\n")
        d = read_json(self.temp/"major-report/report.json")
        self.assertFalse(d["complete"])
        s = d["total"]
        self.assertEqual([s[k] for k in ("draws","invalid","skipped","unconfirmed","valid")], [0,1,4,5,0])
        self.assertIsNone(s["win_pct"])
        self.assertIsNone(s["mean_goals"])

    def test_tampered_result_seed_and_unsafe_output_rejected(self):
        r = parse(FORM)
        b = seed_set(r)
        path = self.temp/"row.json"
        for change in (dict(extra="CANARY"),dict(player_seed=-1),dict(left="../unknown"),
                       dict(goals_left=False),dict(possession_left_pct=101),dict(winner="oxsy"),
                       dict(game=7),dict(physics_seed="CANARY"),dict(player_seed=23)):
            item = series(r,0,b)
            item["matches"][0].update(change)
            write_json(path,item)
            with self.assertRaises(ConfigError):
                read_series(path,r,0,b)

    def test_comparison_replays_per_opponent_and_checks_conditions(self):
        r = parse(FORM | dict(opponent_4="Oxsy"))
        base = document(r)
        path = self.temp/"old.json"
        write_json(path,base)
        previous = baseline(path,"123")
        replay = parse(FORM | dict(main_team="MyTD02A",opponent_1="Oxsy",opponent_4="YuShan2026",
                                   seed="previous",compare="123"))
        b = seed_set(replay,previous)
        self.assertEqual(b["rows"], list(reversed(seed_set(r)["rows"])))
        current = report(replay,b,[series(replay,i,b) for i in range(2)],"124")
        same = compare(current,previous,"123")
        self.assertTrue(same["main_changed"])
        self.assertEqual(same["changes"],[])
        self.assertEqual(same["delta"]["مجموع"], [0,0,0])
        for k in ("version","players","layout","physics"):
            bad = json.loads(json.dumps(previous))
            bad["series"]["oxsy"][k] = "different"
            diff = compare(current,bad,"123")
            self.assertTrue(diff["changes"])
            self.assertEqual("delta" in diff,k=="physics")
        for k in ("engine", "memory", "side", "games", "engine_rules", "runtime", "extractor","complete"):
            diff = compare(current,previous | {k:False},"123")
            self.assertNotIn("delta",diff)
        for missing in (previous | {"complete":False}, previous | {"games":1}):
            with self.assertRaises(ConfigError):
                seed_set(replay,missing)
        with self.assertRaises(ConfigError):
            baseline(self.temp/"missing.json","123")
        with self.assertRaises(ConfigError):
            baseline(path,"888")
        self.assertEqual(snapshot(current)["main"], "mytd02a")

    def test_history_provenance(self):
        meta = dict(id=678,repository={"id":1510666926},head_repository={"id":1510666926},
                    event="workflow_dispatch",head_branch="main",run_attempt=1,
                    path=".github/workflows/major-test.yml",actor={"id":OWNER_ID},
                    triggering_actor={"id":OWNER_ID},conclusion="success",status="completed")
        artifact = dict(name="major-report",expired=False,size_in_bytes=3456)
        def get(req,timeout):
            self.assertIn("Authorization",req.unredirected_hdrs)
            self.assertNotIn("Authorization",req.headers)
            self.assertTrue(req.full_url.startswith(f"https://api.github.com/repos/{REPO}/actions/runs/678"))
            payload = dict(artifacts=items) if "artifacts?" in req.full_url else run
            value = io.BytesIO(json.dumps(payload).encode())
            value.geturl = lambda:req.full_url
            value.status = 200
            return value
        with patch("urllib.request.build_opener") as client:
            client.return_value.open.side_effect = get
            run, items = meta, [artifact]
            verify_source("678","fixture")
            for bad in (dict(head_branch="dev"),dict(event="pull_request"),dict(path="other"),
                        dict(actor={"id":1}),dict(run_attempt=2),dict(status="in_progress")):
                run = meta | bad
                with self.assertRaises(ConfigError):
                    verify_source("678","fixture")
            run = meta
            for items in ([],[artifact | dict(expired=True)],[artifact | dict(size_in_bytes=3_000_000)]):
                with self.assertRaises(ConfigError):
                    verify_source("678","fixture")
