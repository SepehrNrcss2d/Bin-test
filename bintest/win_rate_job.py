"""Win Rate Test entry points. Refuse all private operations outside the owner's manual run."""
from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import sys
import time
from tempfile import TemporaryDirectory

from . import isolated
from .config import read_json, require, write_json
from .major_history import baseline, verify_source
from .major_job import output, summary
from .records import table
from .selection import FormError, LOCK
from .selective import download, github_reader, trusted, workdir
from .win_rate import number, parse, schedule, seeds, split
from .win_rate_report import export, report
from .win_rate_worker import assignments, check_block, collect, perform


def plan_job(req, temp):
    old = baseline(temp/"baseline"/"report.json", req.compare, win_rate=True) if req.compare else None
    bundle = seeds(req, old)
    plan = schedule(req, bundle)
    blocks, limit, timeout = split(req, plan)
    parts = assignments(req, plan)
    matrix = [dict(series=i, start=ids[0], end=ids[-1]) for i, ids in enumerate(parts, 1)]
    retention = min(req.settings["retention"], number(os.getenv("GITHUB_RETENTION_DAYS", "90"),
                                                     "سقف نگهداری", 1, 400))
    left = sum(m["left"] == req.main for m in plan["matches"])
    require(left * 2 == req.games, "side balance")
    sync = plan["matches"][0].get("sync", plan["sync"])
    lines = [f"## {req.mode} · {req.main} vs {req.opponents[0]}", "",
             f"{req.engine} · Fresh · **{req.games} بازی** · {left} چپ و {left} راست · "
             f"ساعت {'همگام' if sync else 'واقعی'}", "",
             f"{len(blocks)} بخش · سقف هم‌زمانی {limit} · مهلت هر بخش {timeout} دقیقه · "
             f"نگهداری نهایی {retention} روز", "",
             "فقط یک بار دو بسته بررسی می‌شوند. هیچ بازی اجرا نمی‌شود." if req.validate else
             "**تأیید دسترسی به معنی آغاز بازی‌های واقعی است.**", "",
             "بذر نوع بازیکن · " + ("انتخاب سرور" if bundle["players"][0] is None else
                 "بازپخش" if req.seed == "previous" else str(bundle["base"])), "",
             *table(["بخش", "اول", "آخر", "تعداد"], [[i, ids[0], ids[-1], len(ids)]
                  for i, ids in enumerate(blocks, 1)])]
    if old:
        lines.extend(["", f"مقایسه با {req.compare} · {old['main']}"])
    summary("\n".join(lines))
    output("matrix", {"include":matrix})
    output("parallel", 1 if req.validate else limit)
    output("timeout", 15 if req.validate else timeout)
    output("retention", retention)
    output("seeds", bundle)
    output("prior", old)
    output("started", int(time.time()))
    print(f"{req.mode} · {req.games} بازی در برنامه · {len(parts)} کار")


def block_job(req, temp, bundle):
    plan = schedule(req, bundle)
    parts = assignments(req, plan)
    part = number(os.environ["SERIES"], "بخش", 1, len(parts))
    _, _, timeout = split(req, plan)
    # Reserve time for cleanup, report and artifact upload even on a slow runner.
    spent = time.time() - int(os.environ["WORKER_STARTED"])
    require(spent >= -2, "worker time")
    deadline = time.monotonic() + (timeout - 5) * 60 - spent
    teams = read_json(workdir() / "selected.json")
    with TemporaryDirectory(dir=workdir()) as tmp:
        obj = perform(req, bundle, part, teams, Path(tmp), temp/"runtime/rcssserver",
                      isolated.job_label(), deadline)
    clean = check_block(obj, req, plan, part, parts[part-1])
    write_json(temp / "approved-win" / f"part-{part}.json", clean)
    valid = sum(m["status"] == "valid" for m in clean["matches"])
    if req.validate:
        print("اعتبار بسته‌ها و وابستگی‌ها کنترل شد. صفر بازی اجرا شد.")
    else:
        summary(f"### بخش {part} · {valid} بازی معتبر از {len(clean['matches'])}")
        if valid < len(clean["matches"]):
            print("::warning::بخش ناقص است. کارهای مستقل ادامه دارند.")


def aggregate(req, temp, bundle, run):
    plan = schedule(req, bundle)
    versions, rows = collect(req, plan, temp / "block-results")
    elapsed = int(time.time()) - int(os.environ["PLAN_STARTED"])
    doc = report(req, bundle, plan, versions, rows, run, elapsed,
                 healthy=os.environ["BLOCK_JOB"] == "success",
                 prior=json.loads(os.environ["WIN_PRIOR"]) if req.compare else None)
    summary(export(req, doc, temp / "win-rate-report"))
    output("ok", doc["healthy"] and (req.validate or doc["complete"]))


def main(op):
    os.umask(0o077)
    require(trusted(os.environ, win_rate=True), "context denied")
    if op != "fetch":
        require("ARCHIVE_READER" not in os.environ, "credential scope")
    req = parse(read_json(os.environ["GITHUB_EVENT_PATH"])["inputs"])
    temp = Path(os.environ["RUNNER_TEMP"])
    if op == "form":
        if req.compare:
            verify_source(req.compare, os.environ.pop("HISTORY_READER"), win_rate=True)
            output("previous", int(req.compare))
    elif op == "plan":
        plan_job(req, temp)
    elif op == "fetch":
        token = os.environ.pop("ARCHIVE_READER")
        download(req.pair(0), read_json(LOCK), github_reader(token), workdir())
        print("تمامیت دو بستهٔ منتخب تأیید شد.")
    else:
        require(op in ("block", "aggregate"), "operation")
        bundle = json.loads(os.environ["WIN_SEEDS"])
        if op == "block":
            block_job(req, temp, bundle)
        else:
            aggregate(req, temp, bundle, os.environ["GITHUB_RUN_ID"])


if __name__ == "__main__":
    def interrupt(*_):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, interrupt)
    operation = sys.argv[1]
    try:
        main(operation)
    except FormError as exc:
        print(f"::error::{exc}", file=sys.stderr)
        sys.exit(1)
    except (Exception, KeyboardInterrupt):
        sys.exit({"form":"هویت یا گزارش قبلی معتبر نیست. شناسه و مدت نگهداری را بررسی کنید.",
                  "plan":"برنامه، انتخاب تیم یا گزارش مقایسه ناسازگار است.",
                  "fetch":"اعتبار دسترسی، شناسه و تمامیت دو بسته را بررسی کنید.",
                  "block":"کنترل مشترک امنیت، موتور یا سلامت گزارش ناموفق بود.",
                  "aggregate":"تمامیت گزارش یا جمع‌بندی تأیید نشد."}.get(operation, "درخواست نامعتبر"))
