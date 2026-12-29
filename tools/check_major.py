"""Public CI only. Local, synthetic TARs made of /usr/bin/true. No archive access or games."""
from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import tarfile
import tempfile
from unittest.mock import patch

from bintest.config import read_json, require
from bintest.major import LOCK, MODES, SLOTS, parse
from bintest.major_job import aggregate, plan_job, run_series
from bintest.selective import download, workdir
from tools.refresh_selection import projection


def fixture(labels):
    store = {}
    teams = {}

    def add(data):
        oid = hashlib.sha1(b"blob %d\0"%len(data)+data).hexdigest()
        store[oid] = data
        return dict(blob=oid, sha256=hashlib.sha256(data).hexdigest(), bytes=len(data))

    for key, name in labels.items():
        data = io.BytesIO()
        with tarfile.open(fileobj=data, mode="w:gz") as archive:
            for path in ("start.sh","bin/sample_coach","bin/sample_player","lib/fixture"):
                archive.add("/usr/bin/true", arcname=name+"/"+path, recursive=False)
        part = add(data.getvalue())
        teams[key] = dict(root=name, group="td", label=name, name="TD",
                          sha256=part["sha256"], bytes=part["bytes"], parts=[part])
    raw = json.dumps(dict(schema=1, teams=teams)).encode()
    add(raw)
    return projection(raw), store


def outputs(path):
    return {k:json.loads(v) for k,v in (line.split("=", 1) for line in path.read_text().splitlines())}


def check():
    require("ARCHIVE_READER" not in os.environ, "no archive credentials in this job")
    # Use reviewed display names solely to check selection. No real binary or index.
    labels = {k:v["label"] for k,v in read_json(LOCK)["teams"].items() if v["group"] == "td"}
    main, *others = list(labels.values())[:6]
    lock, store = fixture(labels)
    req = parse(dict(mode=MODES[0], main_team=main, **dict(zip(SLOTS,others,strict=True))))
    require(req.validate and req.games == req.parallel == len(others) == 5, "invalid preflight")
    with tempfile.TemporaryDirectory() as work:
        temp = Path(work)
        target = temp/"output"
        env = dict(RUNNER_TEMP=work, GITHUB_RUN_ID="123", GITHUB_OUTPUT=str(target), GITHUB_STEP_SUMMARY=str(temp/"summary"))
        with patch.dict(os.environ,env):
            plan_job(req,temp)
            options = outputs(target)
            require(options["parallel"] == len(options["matrix"]["include"]) == 5, "matrix")
            folder = temp/"series-results"
            folder.mkdir()
            for item in options["matrix"]["include"]:
                slot = item["series"]
                pair = req.pair(slot-1)
                seen = []
                def read(oid, size):
                    seen.append(oid)
                    return store[oid]
                with patch.dict(os.environ, {"SERIES":str(slot)}):
                    try:
                        download(pair, lock, read, workdir())
                        require(len(seen) == 3, "expected synthetic index and two objects")
                        run_series(req,temp,options["seeds"],"123")
                        name = f"series-{slot}.json"
                        (temp/"approved-major"/name).replace(folder/name)
                    finally:
                        if workdir().exists():
                            shutil.rmtree(workdir())
                    require(not workdir().exists(), "cleanup")
            with patch.dict(os.environ, {"SERIES_JOB":"success"}):
                aggregate(req,temp,options["seeds"],"123")
            doc = read_json(temp/"major-report/report.json")
            require(outputs(target)["ok"] and not doc["complete"] and doc["validation"]
                    and doc["total"]["planned"] == 25 and doc["total"]["valid"] == 0
                    and all(m["status"] == "planned" for s in doc["series"] for m in s["matches"]),
                    "unexpected results")
            require(sorted(f.suffix for f in (temp/"major-report").iterdir()) == [".csv",".json",".md"],
                    "report formats")
    require(not temp.exists(),"temporary files")
    print("Major Test Validation Only: 5 series, 25 planned, 0 games, synthetic inputs only.")
    if "GITHUB_STEP_SUMMARY" in os.environ:
        with open(os.environ["GITHUB_STEP_SUMMARY"],"a",encoding="utf-8") as out:
            print("### Major Test · کنترل بدون مسابقه\n\n۵ سری و ۲۵ بازی فقط در برنامه، صفر بازی اجرا شد. "
                  "دریافت انتخابی از دادهٔ ساختگی، استخراج، وابستگی در محیط جدا، سه خروجی و پاک‌سازی تأیید شد. "
                  "هیچ دسترسی خصوصی استفاده نشد.", file=out)


if __name__ == "__main__":
    check()
