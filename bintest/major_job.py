"""Major Test owner-only entry points. Never print dispatch, package or subprocess data."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory

from . import isolated
from .config import ConfigError, read_json, require, write_json
from .major import (LEVELS, budget, checked_seeds, event, number, seed_set, series_plan)
from .major_history import baseline, compare, verify_source
from .major_report import (REASONS, export, public_summary, read_series, report,
                           series_data, valid_game, version)
from .records import table
from .runner import MatchError
from .selection import FormError, LOCK
from .selective import download, github_reader, trusted, workdir


def output(key, value):
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
        print(key+"="+json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")), file=out)


def summary(body):
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as out:
        print(body, file=out)


def plan_job(req, temp):
    old = baseline(temp/"baseline"/"report.json", req.compare) if req.compare else None
    bundle = seed_set(req, old)
    matrix, preview = [], []
    for i, key in enumerate(req.opponents):
        plan = series_plan(req, i, bundle)
        left = sum(m["left"] == req.main for m in plan["matches"])
        sync = plan["matches"][0].get("sync", plan["sync"])
        seeds = bundle["rows"][i]
        matrix.append({"series":i+1, "opponent":key})
        preview.append([key, req.games, left, req.games-left, "همگام" if sync else "واقعی",
                        "سرور" if seeds[0] is None else ", ".join(map(str, seeds))])
    limit = budget(req)
    retention = min(req.settings["retention"], number(os.getenv("GITHUB_RETENTION_DAYS", "90"),
                                                    "نگهداری مخزن", 1, 400))
    total = len(matrix)*req.games
    lines = [f"## {req.mode} · {req.main} · {req.engine}", "",
             f"{len(matrix)} حریف × {req.games} بازی = **{total} بازی** · {req.memory} · "
             f"هم‌زمان تا {req.parallel} سری · سقف هر کار {limit} دقیقه", "",
             "هیچ مسابقه‌ای اجرا نمی‌شود." if req.validate else
             "**تأیید محیط، مجوز اجرای واقعی این سری‌هاست.**", "",
             *table(["حریف", "برنامه", "چپ", "راست", "زمان", "بذر نوع بازیکن"], preview),
             "", f"نگهداری گزارش نهایی {retention} روز · شناسه‌های قابل ذخیره در ترکیب حریفان",
             "", "`"+json.dumps(req.opponents)+"`"]
    if not req.simple and req.seed != "auto":
        lines += ["", "بذر بازیکن سفارشی روی موتور ۲۰۲۶ انتخاب شده است. قواعد و زمان رسمی تغییر نمی‌کنند."]
    if old:
        lines += ["", f"مبنای مقایسه {req.compare} · {old['main']}"]
        if not old["complete"]:
            lines += ["مبنای ناقص برای مقایسهٔ عددی پذیرفته نمی‌شود."]
    summary("\n".join(lines))
    output("matrix", {"include":matrix})
    output("parallel", req.parallel)
    output("timeout", limit)
    output("seeds", bundle)
    output("retention", retention)
    output("prior", old)
    print(f"{req.mode} · {len(matrix)} × {req.games} = {total}")


def select_job(req):
    # This process is the only one with the archive credential.
    token = os.environ.pop("ARCHIVE_READER")
    index = number(os.environ["SERIES"], "سری", 1, len(req.opponents))-1
    download(req.pair(index), read_json(LOCK), github_reader(token), workdir())
    print("تمامیت دو بستهٔ منتخب تأیید شد.")


def game_failure(exc):
    if isinstance(exc, MatchError):
        return exc.status if exc.status in REASONS and exc.status != "interrupted" else "invalid"
    if isinstance(exc, subprocess.TimeoutExpired):
        if isinstance(exc.cmd, list) and "rcssserver" in " ".join(map(str, exc.cmd)):
            return "match_timeout"
        raise exc
    # Sandbox, package, unknown runtime and engine-profile failures must fail
    # the matrix. Timing, score, roster and individual log failures stop one pair.
    if str(exc).startswith(("server timing", "server exit", "scoreboard", "score mismatch",
                            "incomplete", "monitor closed", "Missing RCG cycles", "Missing first RCG",
                            "Incomplete", "The RCG", "Unexpected registration", "A player was absent",
                            "RCG cycles", "Missing or duplicate", "Unexpected final team names",
                            "Server stopped", "Missing expected halftime", "Referee reported",
                            "Missing tied", "Missing kick_off", "Missing time_", "Unexpected end cycle",
                            "Goals disagree", "Penalty scoreboard", "Invalid score progression",
                            "Missing shootout", "Missing online coach", "Expected goalkeeper",
                            "Missing player registration", "No live messages", "Player silent")):
        return "invalid"
    raise exc


def perform(req, index, bundle, teams, root, server, label):
    plan = series_plan(req, index, bundle, teams)
    original = isolated.prepare(req.pair(index), teams, root)
    versions = {k:version(k, teams[k]) for k in original}
    played, reason = [], None
    if not req.validate:
        require((server/"bin/rcssserver").is_file(), "server runtime")
        for match in plan["matches"]:
            # Always destroy logs and any disposable copy before starting the next game.
            with TemporaryDirectory(dir=root) as scratch:
                logs = Path(scratch)/"logs"
                logs.mkdir()
                dirs = original
                if req.fresh:
                    dirs = {key:shutil.copytree(src, Path(scratch)/key, symlinks=True)
                            for key, src in original.items()}
                try:
                    stats = isolated.play(server, match, plan, dirs, logs, label)
                except FileNotFoundError as exc:
                    if exc.filename not in (str(logs/"match.rcg"), str(logs/"match.rcl")):
                        raise
                    reason = "invalid"
                    break
                except (ConfigError, subprocess.TimeoutExpired) as exc:
                    reason = game_failure(exc)
                    break
                played.append(valid_game(req, plan, match, stats))
    return series_data(req, index, plan, versions, played, reason)


def run_series(req, temp, bundle, run):
    index = number(os.environ["SERIES"], "سری", 1, len(req.opponents))-1
    teams = read_json(workdir()/"selected.json")
    with TemporaryDirectory(dir=workdir()) as tmp:
        item = perform(req, index, bundle, teams, Path(tmp), temp/"runtime/rcssserver", isolated.job_label())
    doc = report(req, bundle, [item], run)
    text = public_summary(doc, req.settings["charts"], req.report == LEVELS[0])
    write_json(temp/"approved-major"/f"series-{index+1}.json", item)
    summary(text)
    if req.validate:
        print("صحت بسته‌ها، استخراج و وابستگی‌ها کنترل شد. هیچ مسابقه‌ای آغاز نشد.")
    elif not doc["complete"]:
        # Return a successful job with a failed series so fail-fast does not
        # cancel other opponents. The roll-up marks the entire run incomplete.
        print("::warning::سری در اولین بازی نامعتبر متوقف شد. نتایج معتبر قبلی محفوظ‌اند.")


def aggregate(req, temp, bundle, run):
    folder = temp/"series-results"
    items = [read_series(folder/f"series-{i+1}.json", req, i, bundle) for i in range(len(req.opponents))]
    healthy = os.environ["SERIES_JOB"] == "success" and all(s["versions"] for s in items)
    data = report(req, bundle, items, run, healthy)
    if req.compare and not req.validate:
        data["comparison"] = compare(data, json.loads(os.environ["MAJOR_PRIOR"]), req.compare)
    text = export(data, req, temp/"major-report")
    summary(text)
    output("ok", healthy and (req.validate or data["complete"]))


def main(command):
    os.umask(0o077)
    require(trusted(os.environ, major=True), "context denied")
    if command != "fetch":
        require("ARCHIVE_READER" not in os.environ, "credential scope")
    req = event()
    temp = Path(os.environ["RUNNER_TEMP"])
    if command == "form":
        if req.compare:
            verify_source(req.compare, os.environ.pop("HISTORY_READER"))
            output("previous", int(req.compare))
    elif command == "plan":
        plan_job(req, temp)
    elif command == "fetch":
        select_job(req)
    else:
        require(command in ("series", "aggregate"), "operation")
        bundle = checked_seeds(req, json.loads(os.environ["MAJOR_SEEDS"]))
        (run_series if command == "series" else aggregate)(req, temp, bundle, os.environ["GITHUB_RUN_ID"])


if __name__ == "__main__":
    def interrupt(*_):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, interrupt)
    op = sys.argv[1]
    try:
        main(op)
    except FormError as exc:
        # Only fixed form messages, independent of raw input.
        print(f"::error::{exc}", file=sys.stderr)
        sys.exit(1)
    except (Exception, KeyboardInterrupt):
        error = {
            "form":"هویت، ورودی یا دسترسی به گزارش قبلی معتبر نیست. شناسه و اعتبار گزارش را بررسی کنید.",
            "plan":"برنامه، فهرست یا گزارش قبلی ناسازگار است.",
            "fetch":"کنترل هویت، خواندن آرشیو یا بررسی تمامیت بسته‌ها ناموفق بود.",
            "series":"کنترل مشترک محیط، بسته‌ها، موتور یا سلامت گزارش ناموفق بود. اجرا متوقف شد.",
            "aggregate":"تمامیت گزارش یا جمع‌بندی تأیید نشد.",
        }
        sys.exit(error.get(op, "اجرای نامعتبر"))
