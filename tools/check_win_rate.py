"""Run Validation Only on a public runner with two local /usr/bin/true fixtures."""
import os
from pathlib import Path
import shutil
import tempfile
import time
from unittest.mock import patch

from bintest.config import read_json, require
from bintest.selective import download, workdir
from bintest.win_rate import LOCK, MODES, PROFILES, parse
from bintest.win_rate_job import aggregate, block_job, plan_job
from tools.check_major import fixture, outputs


def check():
    require("ARCHIVE_READER" not in os.environ, "no private access in public CI")
    labels = {k:v["label"] for k, v in read_json(LOCK)["teams"].items() if v["group"] == "td"}
    lock, store = fixture(labels)
    first, second = list(labels.values())[:2]
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        for profile, (engine, count) in PROFILES.items():
            req = parse(dict(mode=MODES[0], first=first, second=second, profile=profile))
            require(req.validate and req.fresh and req.games == count and req.engine == engine, "mode")
            temp = root / str(count + int(req.simple))
            temp.mkdir()
            env = dict(RUNNER_TEMP=str(temp), GITHUB_OUTPUT=str(temp/"out"), SERIES="1",
                       GITHUB_STEP_SUMMARY=str(temp/"summary"), GITHUB_RUN_ID="123",
                       WORKER_STARTED=str(int(time.time())))
            with patch.dict(os.environ, env), patch("bintest.isolated.play", side_effect=AssertionError) as play:
                plan_job(req, temp)
                result = outputs(temp/"out")
                require(result["matrix"] == {"include":[dict(series=1, start=1, end=count)]}, "single fetch")
                seen = []
                def read(oid, size):
                    seen.append(oid)
                    return store[oid]
                try:
                    download(req.pair(0), lock, read, workdir())
                    require(len(seen) == 3, "synthetic index and two objects")
                    block_job(req, temp, result["seeds"])
                    (temp/"approved-win").rename(temp/"block-results")
                finally:
                    if workdir().exists():
                        shutil.rmtree(workdir())
                require(not workdir().exists(), "cleanup")
                with patch.dict(os.environ, PLAN_STARTED=str(result["started"]), BLOCK_JOB="success"):
                    aggregate(req, temp, result["seeds"], "123")
                play.assert_not_called()
                folder = temp / "win-rate-report"
                report = read_json(folder / "report.json")
                t = report["total"]
                require(outputs(temp/"out")["ok"] and not report["complete"] and report["validation"]
                        and t["valid"] == t["attempts"] == 0 and t["win_pct"] is None
                        and t["planned_left"] == t["planned_right"] == count//2
                        and all(r["status"] == "planned" for r in report["series"][0]["matches"])
                        and sorted(p.suffix for p in folder.iterdir()) == [".csv", ".json", ".md"],
                        "unexpected report")
                print(f"PASS Validation Only · {profile} · {count} planned, 0 games, synthetic inputs only")
    require(not root.exists(), "temporary data")
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as out:
            print("### Win Rate Test · کنترل بدون مسابقه\n\nهر سه برنامه و توازن سمت‌ها، دریافت ساختگی، "
                  "استخراج، وابستگی در محیط جدا، سه خروجی و پاک‌سازی تأیید شد. "
                  "بدون دسترسی به آرشیو خصوصی و بدون اجرای بازی.", file=out)


if __name__ == "__main__":
    check()
