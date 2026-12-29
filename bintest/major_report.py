"""Only structured, revalidated public statistics may cross a Major Test job boundary."""
from __future__ import annotations

import hashlib
import json
import re
from statistics import mean

from .config import ROOT, SHA256, read_json, require, write_json
from .isolated import safe_result
from .major import ENGINES, LEVELS, series_plan
from .planning import MAX_SEED
from .records import standings, table, write_csv

REASONS = {
    "team_exit": "خروج زودهنگام بازیکن",
    "startup_timeout": "اتمام فرصت ثبت تیم",
    "server_exit": "خروج زودهنگام سرور",
    "stalled": "توقف پیشرفت بازی",
    "match_timeout": "اتمام زمان بازی",
    "sync_timeout": "پایان مهلت همگام‌سازی",
    "invalid": "تأیید نشدن پایان، ثبت تیم یا لاگ داور",
    "interrupted": "گزارش سری نرسیده یا کامل نیست",
}
COLUMNS = ("yellow_cards", "red_cards", "fouls_called", "kick_commands", "catch_commands")
STATES = {"valid": "معتبر", "invalid": "نامعتبر", "skipped": "اجرانشده",
          "unconfirmed": "نامعلوم", "planned": "برنامه"}


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def version(key, spec):
    # Compare exact content identities without publishing a private blob or file hash.
    require(SHA256.fullmatch(spec["sha256"]), "version")
    return fingerprint(["major-v1", key, spec["sha256"]])


def planned(match, plan):
    return dict(game=match["game"], left=match["left"], right=match["right"],
                planned_seed=match["seed"], sync=match.get("sync", plan["sync"]))


def valid_game(req, plan, match, stats):
    # This first boundary runs on the isolated runner. Only the existing public
    # allowlist plus validated simulator and player seeds are exported.
    result = safe_result(match, stats, plan["teams"], req.settings["stats"] == "all")
    winner = stats["winner"]
    for field in ("player_seed", "physics_seed"):
        result[field] = stats[field]
        require(type(result[field]) is int and 0 <= result[field] <= MAX_SEED, "seed range")
    player = match["seed"] if match["seed"] is not None else result["physics_seed"]
    require(result["player_seed"] == player, "seed mismatch")
    if result["penalties_played"]:
        require(plan["rules"]["penalty_shoot_outs"]
                and result["goals_left"] == result["goals_right"], "shootout")
    if result["extra_time_played"]:
        require(plan["rules"]["nr_extra_halfs"] > 0, "extra time")
    score = "penalty_goals_" if result["penalties_played"] else "goals_"
    diff = result[score+"left"] - result[score+"right"]
    expected = match["left"] if diff > 0 else match["right"] if diff < 0 else None
    require(winner == expected, "winner")
    return result | planned(match, plan) | dict(status="valid", winner=winner)


def series_data(req, index, plan, versions, played, failure=None, *, missing=False):
    """Pad stopped series without turning absence into a draw or an invented failure."""
    key = req.opponents[index]
    require(len(played) <= req.games and (not failure or failure in REASONS)
            and (not failure or len(played) < req.games), "series outcome")
    rows = []
    for pos, match in enumerate(plan["matches"]):
        row = planned(match, plan)
        if pos < len(played):
            row = played[pos]
        elif missing:
            row.update(status="unconfirmed", reason="interrupted")
        elif req.validate:
            row.update(status="planned")
        elif pos == len(played) and failure:
            row.update(status="invalid", reason=failure)
        else:
            require(failure, "unexplained incomplete series")
            row.update(status="skipped")
        rows.append(row)
    return dict(opponent=key, versions=versions, matches=rows, stats=summarize(req.main, rows))


def read_series(path, req, index, bundle):
    # Treat even same-run artifacts as data. Recreate every publishable field
    # from checked values and the original plan. Never echo arbitrary payloads.
    plan = series_plan(req, index, bundle)
    if not path.is_file():
        return series_data(req, index, plan, {}, [], missing=True)
    require(path.stat().st_size <= 256*1024 and not path.is_symlink(), "series file")
    obj = read_json(path)
    ids = req.pair(index)["ids"]
    require(set(obj["versions"]) == set(ids)
            and all(SHA256.fullmatch(v) for v in obj["versions"].values()), "package identities")
    played, reason = [], None
    for m, r in zip(plan["matches"], obj["matches"], strict=True):
        if r["status"] == "valid":
            require(not req.validate and not reason, "unexpected result")
            played.append(valid_game(req, plan, m, r))
        elif r["status"] == "invalid":
            require(not req.validate and not reason and r["reason"] in REASONS
                    and r["reason"] != "interrupted", "unexpected error")
            reason = r["reason"]
    clean = series_data(req, index, plan, obj["versions"], played, reason)
    require(fingerprint(obj) == fingerprint(clean), "series mismatch")
    return clean


def summarize(main, rows):
    valid = [r for r in rows if r["status"] == "valid"]
    scores = [dict(r, status="ok") for r in valid]
    ids = {main} | {k for row in rows for k in (row["left"], row["right"])}
    result = next(r for r in standings(scores, sorted(ids)) if r["team"] == main)
    n = len(valid)
    result.update(planned=len(rows), valid=n, complete=n == len(rows),
                  completion_pct=round(100*n/len(rows), 2),
                  mean_conceded=round(result["conceded"]/n, 3) if n else None)
    for status in ("invalid", "skipped", "unconfirmed"):
        result[status] = sum(r["status"] == status for r in rows)
    for side in ("left", "right"):
        result[side+"_games"] = sum(r[side] == main for r in valid)
        result["planned_"+side] = sum(r[side] == main for r in rows)
    for key in ("possession", *COLUMNS):
        for who in ("main", "opponent"):
            values = []
            for r in valid:
                side = "left" if (r["left"] == main) == (who == "main") else "right"
                value = r.get(key+"_"+side+("_pct" if key == "possession" else ""))
                if value is not None:
                    values.append(value)
            if key == "possession":
                result[who+"_possession_games"] = len(values)
                result[who+"_mean_possession_pct"] = round(mean(values), 2) if values else None
            else:
                result[who+"_"+key] = sum(values) if values and len(values) == n else None
    return result


def report(req, bundle, items, run, healthy=True):
    # Include the actual pinned engine rules and extractor version in comparisons.
    require(re.fullmatch(r"[1-9][0-9]{0,17}", run), "run")
    rows = [r for item in items for r in item["matches"]]
    total = summarize(req.main, rows)
    rules = series_plan(req, 0, bundle)["rules"]
    def revision(*paths):
        return fingerprint([hashlib.sha256((ROOT/p).read_bytes()).hexdigest() for p in paths])
    extractor = revision("bintest/records.py", "bintest/verification.py", "bintest/major_report.py")
    runtime = revision("server/isolated.Dockerfile", "bintest/runner.py", "bintest/isolated.py",
                       "bintest/launch_players.py", "server/rc26-reference.json")
    versions = {s["versions"][req.main] for s in items if s["versions"]}
    require(len(versions) <= 1, "main version drift")
    return dict(schema=1, run=run, main=req.main, engine=req.engine, memory=req.memory,
                half_time=rules["half_time"], knockout=req.settings["knockout"],
                engine_version=rules["version"], engine_rules=fingerprint(rules),
                runtime=runtime, extractor=extractor, games=req.games, side=req.side,
                seed_base=bundle["base"], player_seed_policy=("server" if not req.simple and req.seed == "auto"
                    else "replay" if req.seed == "previous" else "sequence"),
                stats_level=req.settings["stats"], parallel=req.parallel,
                validation=req.validate, complete=healthy and total["complete"],
                healthy=healthy, series=items, total=total)


def public_summary(data, charts=True, full=True):
    t = data["total"]
    status = ("کنترل بدون مسابقه" if data["validation"] else
              "تکمیل‌شده" if data["complete"] else "ناقص")
    lines = [f"## Major Test · {data['main']} · {status}", "",
             f"{data['engine']} · {data['memory']} · {data['side']} · بذر پایه {show(data['seed_base'])}",
             "", f"برنامه {t['planned']} · معتبر {t['valid']} · نامعتبر {t['invalid']} · "
             f"اجرانشده {t['skipped']} · نامعلوم {t['unconfirmed']} · تکمیل {t['completion_pct']}٪", ""]
    if not data["healthy"]:
        lines += ["**توقف زیرساخت یا گزارش مفقود** · نتیجهٔ نهایی تأیید نشد.", ""]
    if data["engine"] == ENGINES[0] and data["player_seed_policy"] != "server":
        lines += ["بذر بازیکن سفارشی روی موتور ۲۰۲۶ · زمان و قواعد رسمی حفظ شده‌اند.", ""]
    if data["validation"]:
        lines += ["فقط برنامه و کنترل فنی. هیچ نتیجه‌ای برای بازی‌ها ثبت نشده است.", ""]
    else:
        entries = [(s["opponent"], s["stats"]) for s in data["series"]] + [("مجموع", t)]
        summary = []
        for name, a in entries:
            values = [name, f"{a['valid']}/{a['planned']}", a["invalid"], a["skipped"], a["unconfirmed"],
                      f"{a['left_games']}/{a['right_games']}"]
            values += [show(a[k]) if a["valid"] else "—" for k in
                       ("wins", "draws", "losses", "win_pct", "scored", "conceded",
                        "goal_difference", "points", "mean_goals", "mean_conceded")]
            summary.append(values)
        lines += table(["حریف", "معتبر/برنامه", "خراب", "اجرانشده", "نامعلوم", "چپ/راست",
                        "برد", "مساوی", "باخت", "برد ٪", "زده", "خورده", "تفاضل", "امتیاز",
                        "میانگین زده", "میانگین خورده"], summary) + [""]
        if data["stats_level"] == "all" and full:
            lines += ["جفت اعداد به ترتیب تیم اصلی و حریف‌اند. مالکیت میانگین درصدهای قابل اندازه‌گیری است.", ""]
            def values(a):
                for key in ("mean_possession_pct", "possession_games", *COLUMNS):
                    yield " / ".join(str(show(a[p+"_"+key])) for p in ("main", "opponent"))
            lines += table(["حریف", "مالکیت ٪", "نمونهٔ بازی", "زرد", "قرمز", "خطا", "فرمان ضربه",
                            "فرمان گرفتن"], [[name, *values(a)] for name, a in entries]) + [""]
        if charts and t["valid"]:
            included = [(k, a) for k, a in entries[:-1] if a["valid"]]
            lines += ["~~~mermaid", "xychart-beta", '    title "درصد برد در بازی‌های معتبر"',
                      "    x-axis ["+", ".join('"'+k+'"' for k, _ in included)+"]",
                      "    y-axis 0 --> 100", "    bar ["+", ".join(str(a["win_pct"]) for _, a in included)+"]",
                      "~~~", ""]
    for item in data["series"]:
        a = item["stats"]
        lines += [f"### {item['opponent']} · برنامهٔ چپ/راست {a['planned_left']}/{a['planned_right']}", ""]
        games = item["matches"]
        if full:
            detail = []
            for r in games:
                score = (f"{r['goals_left']}–{r['goals_right']}" if r["status"] == "valid" else "—")
                pens = (f"{r['penalty_goals_left']}–{r['penalty_goals_right']}" if r.get("penalties_played") else "—")
                detail.append([r["game"], r["left"], r["right"], score, pens, STATES[r["status"]],
                               "همگام" if r["sync"] else "واقعی", show(r["planned_seed"]),
                               show(r.get("player_seed")), show(r.get("physics_seed"))])
            lines += table(["بازی", "چپ", "راست", "گل چپ–راست", "پنالتی", "وضعیت", "زمان",
                            "بذر درخواستی", "بذر بازیکن", "فیزیک"], detail) + [""]
        failed = next((r for r in games if r.get("reason")), None)
        if failed:
            lines += [f"بازی {failed['game']} · {REASONS[failed['reason']]}", ""]
    if diff := data.get("comparison"):
        lines += [f"### مقایسه با اجرای {diff['run']} · {diff['main']} در برابر {data['main']}", "",
                  "نسخهٔ تیم اصلی تغییر کرده است." if diff["main_changed"] else "نسخهٔ تیم اصلی یکسان است.",
                  diff["message"], ""]
        if diff["changes"]:
            lines += ["اختلاف‌ها شامل " + "، ".join(diff["changes"]) + " است.", ""]
        if "delta" in diff:
            lines += table(["حریف", "تغییر امتیاز", "تغییر تفاضل", "تغییر درصد برد (واحد درصد)"],
                           [[k, *d] for k, d in diff["delta"].items()]) + [""]
    return "\n".join(lines)+"\n"


def show(x):
    return "—" if x is None else x


def chart(data):
    entries = [s for s in data["series"] if s["stats"]["valid"]]
    # Only ASCII allowlisted IDs and numeric values, no user text or external assets.
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="800" height="{85+58*len(entries)}">',
             '<rect width="100%" height="100%" fill="#11253a"/>',
             '<g font-family="sans-serif" font-size="16" fill="white">',
             '<text x="24" y="34">Major Test</text>',
             '<text x="350" y="34">درصد برد</text><text x="710" y="34">امتیاز</text>']
    for i, item in enumerate(entries):
        y = 62 + i*58
        stats = item["stats"]
        pct, pts = stats["win_pct"], stats["points"]
        parts += [f'<text x="24" y="{y+17}">{item["opponent"]}</text>',
                  f'<rect x="200" y="{y}" width="390" height="22" rx="3" fill="#28425a"/>',
                  f'<rect x="200" y="{y}" width="{pct*3.9:.2f}" height="22" rx="3" fill="#39d7b1"/>',
                  f'<text x="605" y="{y+17}">{pct}%</text>',
                  f'<text x="710" y="{y+17}">{pts}</text>']
    return "\n".join(parts+["</g></svg>"])


def export(data, req, dest):
    dest.mkdir(mode=0o700, exist_ok=False)
    text = public_summary(data, req.settings["charts"], req.report == LEVELS[0])
    if req.formats in ("همه", "Markdown"):
        (dest / "report.md").write_text(text, encoding="utf-8")
    if req.formats in ("همه", "JSON"):
        write_json(dest / "report.json", data)
    if req.formats in ("همه", "CSV"):
        info = {k:v for k, v in data.items() if not isinstance(v, (dict, list))}
        rows = []
        for item in data["series"]:
            common = info | {"opponent":item["opponent"]}
            for m in item["matches"]:
                rows.append(dict(kind="game") | common | m)
            rows.append(dict(kind="series") | common | item["stats"])
        rows.append(dict(kind="total") | info | data["total"])
        if diff := data.get("comparison"):
            rows.append(dict(kind="comparison_status", prior_run=diff["run"], prior_main=diff["main"],
                             main_changed=diff["main_changed"], note=diff["message"],
                             differences=" | ".join(diff["changes"])))
            for name, delta in diff.get("delta", {}).items():
                rows.append(dict(kind="comparison", prior_run=diff["run"], opponent=name,
                                 points_delta=delta[0], gd_delta=delta[1], win_pct_delta=delta[2]))
        write_csv(dest / "report.csv", rows)
    if req.settings["charts"] and data["total"]["valid"]:
        (dest / "win-rate.svg").write_text(chart(data), encoding="utf-8")
    return text
