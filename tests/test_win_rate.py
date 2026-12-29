"""Only synthetic results. No test here launches a server or a real client."""
from __future__ import annotations

import ast
from collections import Counter
import csv
import io
import itertools
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from xml.etree import ElementTree

from bintest.config import ConfigError, REPO, ROOT, read_json, write_json
from bintest.major import EMPTY, LOCK, MANUAL, MODES, SLOTS, parse as major_parse, presets
from bintest.major_history import baseline, compare, snapshot, verify_source
from bintest.major_report import COLUMNS, version
from bintest.runner import MatchError, server_arguments
from bintest.selective import OWNER_ID, trusted
from bintest.win_rate import (FIELDS, PROFILES, MAX_SEED, attempt_seconds, parse, schedule,
                              seeds, split)
from bintest.win_rate_job import main
from bintest.win_rate_report import export, interval, report, wilson
from bintest.win_rate_worker import assignments, check_block, checked_result, collect, perform
from tools.check_major import fixture as synthetic_archive, outputs
from tools.check_win_rate import check
from tools.refresh_selection import MAJOR, WIN_RATE, WORKFLOW, render, render_major

LOCKED = read_json(LOCK)
TEAMS = LOCKED["teams"]
LABELS = [t["label"] for t in TEAMS.values()]
STANDARD, HUNDRED, SIMPLE = PROFILES
FORM = dict(mode=MODES[1], first="MyTD01", second="YuShan2026", profile=SIMPLE)
ENV = dict(GITHUB_REPOSITORY=REPO, GITHUB_REPOSITORY_ID="1510666926",
           GITHUB_REPOSITORY_OWNER_ID=str(OWNER_ID), GITHUB_ACTOR_ID=str(OWNER_ID),
           GITHUB_ACTOR=REPO.split("/")[0], GITHUB_TRIGGERING_ACTOR=REPO.split("/")[0],
           GITHUB_REF="refs/heads/main", GITHUB_EVENT_NAME="workflow_dispatch",
           GITHUB_WORKFLOW_REF=REPO+"/.github/workflows/win-rate-test.yml@refs/heads/main",
           GITHUB_RUN_ATTEMPT="1")


def title(path, values, event="workflow_dispatch"):
    # Evaluate only literals, inputs, format, ==, != and boolean operators used in run-name.
    source = path.read_text().split("run-name: ",1)[1].split('\n"on":',1)[0]
    if source.startswith(">-"):
        source = " ".join(line.strip() for line in source.splitlines()[1:])
    def visit(node):
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Attribute):
            if node.value.id == "inputs":
                return values.get(node.attr, "")
            if node.value.id == "github" and node.attr == "event_name":
                return event
        if isinstance(node, ast.Compare) and len(node.ops) == 1:
            same = visit(node.left) == visit(node.comparators[0])
            return same if isinstance(node.ops[0], ast.Eq) else not same
        if isinstance(node, ast.BoolOp):
            for x in node.values:
                item = visit(x)
                if bool(item) == isinstance(node.op, ast.Or):
                    break
            return item
        if isinstance(node, ast.Call) and node.func.id == "format":
            fmt, *args = map(visit, node.args)
            return re.sub(r"\{(\d+)\}", lambda m: args[int(m[1])], fmt)
        raise AssertionError("unexpected title expression")
    def expr(m):
        code = m[1].strip().replace("&&", " and ").replace("||", " or ")
        return visit(ast.parse(code, mode="eval").body)
    return re.sub(r"\$\{\{(.+?)\}\}", expr, source)


def fixture(m, physics=None):
    left, right = [(2, 0), (0, 0), (1, 3)][(m["game"]-1) % 3]
    seed = physics if physics is not None else m["game"] + 100
    d = dict(player_seed=seed if m["seed"] is None else m["seed"], physics_seed=seed,
             winner=m["left"] if left > right else m["right"] if right > left else None,
             penalties_played=False, extra_time_played=False, private="PRIVATE_CANARY")
    for side, goals in (("left",left), ("right",right)):
        d["goals_"+side] = d["regulation_goals_"+side] = goals
        d["penalty_goals_"+side] = 0
        d["possession_"+side+"_pct"] = None if m["game"] == 2 else 45
        for key in COLUMNS:
            d[key+"_"+side] = goals
    return d


def example(req, bundle=None, physics_shift=0, prior=None):
    bundle = seeds(req) if bundle is None else bundle
    plan = schedule(req, bundle)
    identities = {k:version(k,v) for k,v in plan["teams"].items()}
    rows = [checked_result(req, plan, m, fixture(m, 101+physics_shift+m["game"])) |
            dict(attempts=1, errors=[]) for m in plan["matches"]]
    return report(req, bundle, plan, identities, rows, "123", 600, prior=prior)


class Form(unittest.TestCase):
    def test_title_sparse_presets_and_both_engines(self):
        self.assertEqual(MAJOR.read_text(), render_major(MAJOR.read_text(), LOCKED))
        for engine, name in (("تست ساده","Simple"), ("استاندارد ۲۰۲۶","Standard 2026")):
            for mask in range(1,32):
                inputs = dict(mode=MODES[1], main_team="MyTD01", engine=engine, preset=MANUAL)
                for i, field in enumerate(SLOTS):
                    inputs[field] = LABELS[i+1] if mask & (1<<i) else EMPTY
                req = major_parse(inputs)
                names = ", ".join(TEAMS[k]["label"] for k in req.opponents)
                expected = f"Major Test · MyTD01 vs {names} · {name}"
                self.assertEqual(title(MAJOR, inputs), expected)
                self.assertEqual(title(MAJOR, {k:v for k,v in inputs.items() if v != EMPTY}), expected)
                self.assertEqual(title(MAJOR, inputs | dict(mode=MODES[0])), expected+" · "+MODES[0])
            for preset, ids in presets(TEAMS).items():
                inputs = dict(mode=MODES[1], main_team="MyTD01S", engine=engine, preset=preset)
                names = ", ".join(TEAMS[k]["label"] for k in ids)
                self.assertEqual(title(MAJOR, inputs), f"Major Test · MyTD01S vs {names} · {name}")

    def test_selection_and_dispatch(self):
        body = WIN_RATE.read_text()
        self.assertEqual(render(body, LOCKED), body)
        self.assertEqual(body.count("# choices-all"), 2)
        defaults = {k:v.strip("'") for k,v in re.findall(
            r"^      (\w+):\n(?:        [^\n]*\n)*?        default: (.+)$", body.split("\npermissions:")[0], re.M)}
        self.assertEqual(set(defaults), FIELDS)
        self.assertEqual(len(defaults), 6)
        self.assertNotIn("memory", defaults)
        self.assertEqual(defaults["mode"], MODES[1])
        self.assertEqual(defaults["profile"], STANDARD)
        req = parse(defaults | {"first":"HELIOS2026", "second":"YuShan2026"})
        self.assertTrue(req.fresh and not req.simple and not req.validate)
        self.assertEqual((req.parallel, req.games, req.settings["retention"], req.formats), (20,50,14,"همه"))
        self.assertTrue(req.settings["charts"])
        for profile, suffix in zip(PROFILES, ("Standard 2026 · 50", "Simple · 100", "Simple · 50")):
            self.assertEqual(title(WIN_RATE, FORM | dict(profile=profile)),
                             "Win Rate Test · MyTD01 vs YuShan2026 · "+suffix)
        self.assertIn("Validation Only", title(WIN_RATE, {}, "push"))
        self.assertIn(MODES[0], title(WIN_RATE, FORM | dict(mode=MODES[0])))

    def test_security_and_preservation(self):
        body = WIN_RATE.read_text()
        self.assertTrue(trusted(ENV, win_rate=True))
        self.assertFalse(trusted(ENV, major=True))
        self.assertFalse(trusted(ENV))
        self.assertFalse(trusted(ENV, major=True, win_rate=True))
        for k in ENV:
            self.assertFalse(trusted(ENV | {k:"invalid"}, win_rate=True))
        self.assertFalse(trusted(ENV | {"RUNNER_DEBUG":"1"}, win_rate=True))
        self.assertIn("github.event_name == 'workflow_dispatch'", body)
        self.assertIn("needs.plan.result == 'success' && needs.runtime.result == 'success'", body)
        self.assertIn("fail-fast: true", body)
        self.assertIn('if: always()', body)
        self.assertIn('python3 -m bintest.isolated cleanup', body)
        for word in ("secrets.", "environment: archive-read", "python3 -m bintest.win_rate_job fetch"):
            self.assertEqual(body.count(word),1)
        self.assertNotIn("archive-read",body.split("  plan:\n")[0])
        for bad in ("actions/cache", "pull_request", "write", "persist-credentials: true"):
            self.assertNotIn(bad, body)
        for pin in re.findall(r"uses: ([^\s]+)", body):
            self.assertRegex(pin, r"^actions/[\w-]+@[0-9a-f]{40}$")
        def runtime(t):
            return t.split("\n  runtime:\n")[1].split("\n  series:\n")[0]
        self.assertEqual(runtime(body).replace("retention-days: 3", "retention-days: 1"),
                         runtime(WORKFLOW.read_text()))
        with patch.dict(os.environ, ENV | {"ARCHIVE_READER":"dummy"}), self.assertRaises(ConfigError):
            main("block")

    def test_every_pair_all_profiles(self):
        for (a, b), profile in itertools.product(itertools.permutations(TEAMS, 2), PROFILES):
            req = parse(FORM | dict(first=TEAMS[a]["label"], second=TEAMS[b]["label"], profile=profile))
            plan = schedule(req, seeds(req))
            self.assertEqual(set(plan["teams"]), {a,b})
            self.assertEqual(req.games, 100 if profile == HUNDRED else 50)
            self.assertEqual(Counter(m["left"] for m in plan["matches"]), {a:req.games//2, b:req.games//2})
            self.assertEqual(plan["matches"][0].get("sync",plan["sync"]),
                             req.simple and "fra-united" not in (a,b))
            self.assertEqual(plan["rules"]["half_time"],300)
            self.assertFalse(plan["rules"]["penalty_shoot_outs"])

    def test_reject_bad_selections_and_advanced(self):
        for changes in (dict(first=EMPTY), dict(second=EMPTY), dict(first="YuShan2026"), dict(first=""),
                        dict(second="../other"),dict(first="mytd01"),dict(memory="Series Learning"),
                        dict(profile="100"),dict(profile="۱۰۰ استاندارد"),dict(mode=""),dict(parallel=True),
                        dict(parallel=0),dict(parallel="2;exit"),dict(parallel="101"),dict(games=51)):
            with self.subTest(changes=changes), self.assertRaises(ConfigError):
                parse(FORM | changes)
        for extra in ('{"seed":true}', '{"seed":"previous"}','{"compare":"../x"}', '{"retention":91}',
                      '{"half_time":100}', '{"formats":"XML"}', '{"charts":0}', '{"seed":1,"seed":2}',
                      '{"retention":0}', '{"seed":2147483647}', '[]', 'invalid'):
            with self.subTest(extra=extra), self.assertRaises(ConfigError):
                parse(FORM | dict(advanced=extra))
        with self.assertRaises(ConfigError):
            parse(dict(first=LABELS[0],second=LABELS[1]))

    def test_coverage_parallel_and_time(self):
        for profile in PROFILES:
            for limit in (1,2,5,7,10,19,20,50,100):
                req = parse(FORM | dict(profile=profile,parallel=str(limit)))
                plan = schedule(req,seeds(req))
                parts, cap, timeout = split(req,plan)
                self.assertEqual(cap, min(req.games,limit))
                self.assertEqual([x for job in parts for x in job],list(range(1,req.games+1)))
                self.assertLessEqual(len(parts[0])-len(parts[-1]),1)
                self.assertLessEqual(len(parts[0])*2*attempt_seconds(plan) + 900, timeout*60)
                self.assertLessEqual(timeout,345)
                self.assertEqual(assignments(req,plan), parts)

    def test_seed_boundaries_and_server_defaults(self):
        req = parse(FORM | dict(profile=STANDARD))
        p = schedule(req,seeds(req))
        self.assertTrue(all(m["seed"] is None for m in p["matches"]))
        flags = server_arguments(Path("rcssserver"),p["rules"],p["matches"][0],False,(1,2,3),Path("."))
        self.assertFalse(any("random_seed" in f for f in flags))
        self.assertIn("server::synch_mode=false", flags)
        req = parse(FORM | dict(advanced=json.dumps(dict(seed=MAX_SEED-49))))
        self.assertEqual(seeds(req)["players"],list(range(MAX_SEED-49,MAX_SEED+1)))
        with self.assertRaises(ConfigError):
            schedule(req, dict(base=0,players=[0]*50))
        self.assertEqual(len(set(seeds(parse(FORM))["players"])),50)


class Results(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.server = self.root / "server"
        (self.server / "bin").mkdir(parents=True)
        (self.server / "bin/rcssserver").touch()
        self.req = parse(FORM | dict(advanced='{"seed":42}'))
        self.bundle = seeds(self.req)
        self.plan = schedule(self.req, self.bundle)
        self.folder = self.root / "block-results"

    @staticmethod
    def prepare(pair, teams, root):
        for k in pair["ids"]:
            (root/k).mkdir()
            (root/k/"identity").write_text(k)
        return {k: root/k for k in pair["ids"]}

    def produce(self, simulate, part=1, deadline=float("inf")):
        with tempfile.TemporaryDirectory(dir=self.root) as d, \
                patch("bintest.isolated.prepare", self.prepare), patch("bintest.isolated.play",simulate):
            obj = perform(self.req, self.bundle, part, self.plan["teams"], Path(d),
                          self.server, "synthetic", deadline)
            self.assertEqual(sorted(p.name for p in Path(d).iterdir()),sorted(self.plan["teams"]))
        slots = assignments(self.req,self.plan)[part-1]
        clean = check_block(obj, self.req, self.plan, part, slots)
        write_json(self.folder/f"part-{part}.json", clean)
        return clean

    def test_isolation_retry_and_missing_block(self):
        attempts, traces = Counter(), []
        def simulate(server, m, plan, dirs, logs, label):
            self.assertTrue(all(not p.exists() for p in traces))
            traces.append(logs)
            self.assertEqual(len(set(dirs.values())), 2)
            for k, path in dirs.items():
                self.assertEqual((path/"identity").read_text(), k)
                self.assertFalse((path/"memory").exists())
                (path/"memory").write_text("PRIVATE_CANARY")
            n = m["game"]
            self.assertEqual((m["id"],m["seed"]), (f"m{n:04d}",41+n))
            attempts[n] += 1
            if (n == 1 and attempts[n] == 1) or n == 2:
                raise MatchError("team_exit", "PRIVATE_CANARY")
            return fixture(m)
        obj = self.produce(simulate)
        self.assertEqual(attempts, {1:2,2:2,3:1})
        self.assertEqual([r["status"] for r in obj["matches"]], ["valid","invalid","valid"])
        self.assertNotIn("PRIVATE_CANARY", json.dumps(obj))
        self.assertTrue(all(not p.exists() for p in traces))
        versions, rows = collect(self.req,self.plan,self.folder)
        doc = report(self.req,self.bundle,self.plan,versions,rows,"123",20)
        t = doc["total"]
        self.assertEqual([t[k] for k in ("valid","wins","draws","losses","invalid","retries","unconfirmed")],
                         [2,1,0,1,1,2,47])
        self.assertEqual(t["win_pct"],50.)
        self.assertFalse(doc["complete"] or doc["healthy"])
        self.assertEqual((t["left_games"],t["right_games"]),(2,0))

    def test_budget_and_double_failure(self):
        def fail(*args):
            raise MatchError("stalled", "synthetic")
        item = self.produce(fail)
        self.assertTrue(all(r["attempts"] == 2 and r["status"] == "invalid" for r in item["matches"]))
        item = self.produce(lambda *a: self.fail("over budget"),part=2,deadline=time.monotonic())
        self.assertTrue(all(r["status"] == "skipped" and r["reason"] == "time" for r in item["matches"]))
        versions, rows = collect(self.req,self.plan,self.folder)
        doc = report(self.req,self.bundle,self.plan,versions,rows,"123",20)
        self.assertEqual(doc["total"]["skipped"],3)
        for k in ("win_pct","draw_pct","loss_pct","ci95_low","mean_goals","main_mean_possession_pct"):
            self.assertIsNone(doc["total"][k])
        export(self.req,doc,self.root/"none")
        self.assertFalse((self.root/"none/win-rate.svg").exists())

    def test_integrity_failure_is_fatal(self):
        calls = []
        def bad(*args):
            calls.append(1)
            raise ConfigError("server version")
        with self.assertRaises(ConfigError):
            self.produce(bad)
        self.assertEqual(len(calls),1)
        self.assertFalse(self.folder.exists())

    def test_block_injection_and_duplicates(self):
        obj = self.produce(lambda server,m,*a:fixture(m))
        orig = obj["matches"][0]
        for extra in (dict(game=2), dict(player_seed=999), dict(status="invalid"),dict(raw="canary"),
                      dict(errors=["canary"]),dict(attempts=3),dict(goals_left=999999),dict(winner="abc")):
            obj["matches"][0] = orig | extra
            write_json(self.folder/"part-1.json",obj)
            with self.assertRaises(ConfigError):
                collect(self.req,self.plan,self.folder)
        obj["matches"][0] = orig
        obj["matches"].append(orig)
        write_json(self.folder/"part-1.json",obj)
        with self.assertRaises(ValueError):
            collect(self.req,self.plan,self.folder)

    def test_all_blocks_out_of_order_and_report_formats(self):
        parts = assignments(self.req,self.plan)
        for n in reversed(range(1,len(parts)+1)):
            self.produce(lambda server,m,*a:fixture(m), n)
        versions, rows = collect(self.req,self.plan,self.folder)
        self.assertEqual([r["game"] for r in rows],list(range(1,51)))
        doc = report(self.req,self.bundle,self.plan,versions,rows,"123",600)
        t = doc["total"]
        self.assertTrue(doc["complete"] and doc["healthy"])
        self.assertEqual(t["valid"],50)
        self.assertEqual(t["wins"]+t["draws"]+t["losses"],50)
        self.assertEqual(t["points"],3*t["wins"]+t["draws"])
        self.assertEqual(t["main_possession_games"],49)
        self.assertEqual(t["wins"],doc["teams"]["yushan2026"]["all"]["losses"])
        self.assertEqual(t["goal_difference"],-doc["teams"]["yushan2026"]["all"]["goal_difference"])
        self.assertEqual(doc["teams"]["mytd01"]["left"]["valid"],25)
        self.assertEqual(doc["teams"]["mytd01"]["right"]["valid"],25)
        folder = self.root/"final"
        body = export(self.req,doc,folder)
        self.assertEqual(read_json(folder/"report.json"),doc)
        self.assertEqual((folder/"report.md").read_text(),body)
        self.assertIn(str(t["win_pct"]),body)
        self.assertEqual(ElementTree.parse(folder/"win-rate.svg").getroot().tag,"{http://www.w3.org/2000/svg}svg")
        with (folder/"report.csv").open() as stream:
            records = list(csv.DictReader(stream))
        self.assertEqual(len(records),56)
        self.assertEqual(records[50]["win_pct"],str(t["win_pct"]))
        for row, game in zip(records[:50],rows,strict=True):
            for k in ("game","goals_left","goals_right","physics_seed","player_seed","status"):
                self.assertEqual(row[k],str(game[k]))
        self.assertFalse(any("PRIVATE_CANARY" in p.read_text() for p in folder.iterdir()))
        for fmt,ext in (("JSON","json"),("Markdown","md"),("CSV","csv")):
            req = parse(FORM | dict(advanced=json.dumps(dict(formats=fmt,charts=False))))
            text = export(req,doc,self.root/fmt)
            self.assertNotIn("mermaid",text)
            self.assertEqual([p.name for p in (self.root/fmt).iterdir()],["report."+ext])

    def test_wilson_and_repeat_groups(self):
        self.assertEqual(wilson(25,50),[36.64,63.36])
        self.assertEqual(wilson(0,50),[0,7.13])
        self.assertEqual(wilson(100,100),[96.3,100])
        self.assertIsNone(wilson(0,0))
        data = [dict(player_seed=i, physics_seed=i, winner="a" if i%2 else "b") for i in range(25)]
        self.assertEqual(interval("a",data)[0],"Wilson")
        self.assertIsNone(interval("a",data[:10]*2)[1])
        method, bounds = interval("a", data*2)
        self.assertEqual(method,"cluster bootstrap")
        self.assertTrue(bounds[0]<48<bounds[1])

    def test_previous_and_comparison(self):
        prior = example(self.req)
        path = self.root/"previous.json"
        write_json(path,prior)
        old = baseline(path,"123",win_rate=True)
        new = parse(FORM | dict(first="MyTD02S",advanced='{"compare":"123","seed":"previous"}'))
        replay = seeds(new,old)
        self.assertEqual(replay["players"],self.bundle["players"])
        data = example(new,replay,prior=old)
        comp = compare(data,old,"123",win_rate=True)
        self.assertEqual(comp, data["comparison"])
        self.assertIn("مقایسه", export(new, data, self.root/"compared"))
        self.assertTrue(comp["main_changed"])
        self.assertEqual(comp["delta"]["مجموع"], [0,0,0])
        for field in ("runtime","extractor","engine_rules","complete","engine","memory","games","conditions"):
            changed = old | {field:False if field=="complete" else "changed"}
            self.assertNotIn("delta",compare(data,changed,"123",win_rate=True))
        jitter = example(new,replay,1,old)
        self.assertTrue(compare(jitter,old,"123",win_rate=True)["changes"])
        with self.assertRaises(ConfigError):
            seeds(new,old | {"complete":False})
        with self.assertRaises(ConfigError):
            baseline(self.root/"expired","123",win_rate=True)
        with self.assertRaises(ConfigError):
            snapshot(prior)
        prior["series"][0]["matches"][0]["winner"] = None
        with self.assertRaises(ConfigError):
            snapshot(prior,win_rate=True)

    def test_integrated_validation_only(self):
        with patch("bintest.isolated.docker",return_value="fixture"):
            check()

    def test_owner_dispatch_with_mock_storage_and_no_client(self):
        labels = {k:v["label"] for k, v in TEAMS.items() if v["group"] == "td"}
        lock, blobs = synthetic_archive(labels)
        event, out = self.root/"event", self.root/"out"
        write_json(event, dict(inputs=FORM | dict(mode=MODES[0], second="MyTD02S",profile=HUNDRED)))
        write_json(self.root/"lock", lock)
        env = ENV | dict(GITHUB_EVENT_PATH=str(event), GITHUB_OUTPUT=str(out), GITHUB_RUN_ID="125",
                         SERIES="1", WORKER_STARTED=str(int(time.time())),
                         GITHUB_STEP_SUMMARY=str(self.root/"summary"),RUNNER_TEMP=str(self.root))
        with patch.dict(os.environ, env, clear=True), patch("bintest.isolated.play") as play, \
                patch("bintest.isolated.docker",return_value="fixture"):
            main("form")
            main("plan")
            opts = outputs(out)
            os.environ.update(WIN_SEEDS=json.dumps(opts["seeds"]),PLAN_STARTED=str(opts["started"]),
                              BLOCK_JOB="success")
            os.environ["ARCHIVE_READER"] = "mock"
            with patch("bintest.win_rate_job.github_reader",return_value=lambda oid,size: blobs[oid]), \
                    patch("bintest.win_rate_job.LOCK", self.root/"lock"):
                main("fetch")
            self.assertNotIn("ARCHIVE_READER",os.environ)
            main("block")
            (self.root/"approved-win").rename(self.folder)
            main("aggregate")
            play.assert_not_called()
            self.assertTrue(outputs(out)["ok"])
            doc = read_json(self.root/"win-rate-report/report.json")
            self.assertEqual(doc["total"]["attempts"],0)
            self.assertFalse(doc["complete"])

    def test_all_profiles_replay_and_comparison_identity(self):
        for profile in PROFILES:
            req = parse(FORM | dict(profile=profile))
            doc = example(req)
            old = snapshot(doc,win_rate=True)
            replay = parse(FORM | dict(profile=profile,first="MyTD02S",
                                       advanced='{"seed":"previous","compare":"123"}'))
            new_doc = example(replay,seeds(replay,old),prior=old)
            self.assertEqual(new_doc["comparison"]["changes"],[])
            self.assertTrue(new_doc["complete"])
            changed = doc | dict(engine_version="other")
            self.assertNotIn("delta",compare(changed,old,"123",win_rate=True))

    def test_expiry_owner_and_artifact_pagination(self):
        run = dict(id=678,repository={"id":1510666926},head_repository={"id":1510666926},
                   event="workflow_dispatch",head_branch="main",run_attempt=1,
                   path=".github/workflows/win-rate-test.yml",actor={"id":OWNER_ID},
                   triggering_actor={"id":OWNER_ID},conclusion="success",status="completed")
        artifact = dict(name="win-rate-report",expired=False,size_in_bytes=3456)
        def response(req, timeout):
            payload = run
            if "artifacts?" in req.full_url:
                page = [artifact] if "&page=2" in req.full_url else [{"name":"other"}]*100
                payload = dict(total_count=101,artifacts=page)
            result = io.BytesIO(json.dumps(payload).encode())
            result.geturl = lambda: req.full_url
            result.status = 200
            return result
        with patch("urllib.request.build_opener") as client:
            client.return_value.open.side_effect = response
            verify_source("678","fixture",win_rate=True)
            with self.assertRaises(ConfigError):
                verify_source("678","fixture")
            artifact["expired"] = True
            with self.assertRaises(ConfigError):
                verify_source("678","fixture",win_rate=True)
            artifact["expired"] = False
            run["actor"] = dict(id=1)
            with self.assertRaises(ConfigError):
                verify_source("678","fixture",win_rate=True)

    def test_dispatch_operational_path(self):
        path = self.root/"event"
        out = self.root/"output"
        env = ENV | dict(GITHUB_EVENT_PATH=str(path), GITHUB_OUTPUT=str(out),
                         GITHUB_STEP_SUMMARY=str(self.root/"summary"),RUNNER_TEMP=str(self.root))
        for mode in MODES:
            write_json(path,dict(inputs=FORM | dict(mode=mode)))
            out.write_text("")
            result = subprocess.run([sys.executable,"-m","bintest.win_rate_job","plan"],
                                    env=env,cwd=ROOT,capture_output=True,timeout=10)
            self.assertEqual(result.returncode,0,result.stderr)
            options = outputs(out)
            self.assertEqual(len(options["matrix"]["include"]), 1 if mode == MODES[0] else 20)
        write_json(path,dict(inputs=FORM | dict(first="PRIVATE_CANARY")))
        bad = subprocess.run([sys.executable,"-m","bintest.win_rate_job","plan"],
                             env=env,cwd=ROOT,capture_output=True,timeout=10)
        self.assertNotEqual(bad.returncode,0)
        self.assertNotIn(b"PRIVATE_CANARY",bad.stderr+bad.stdout)
