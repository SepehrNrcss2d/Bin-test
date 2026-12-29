"""Public Win Rate records. Every output uses the same validated games in slot order."""
from __future__ import annotations

import math
import random
import re
from collections import defaultdict
from statistics import quantiles

from .config import ROOT, require, sha256_file, write_json
from .major_history import compare
from .major_report import COLUMNS, REASONS, STATES, fingerprint, show, summarize
from .records import table, write_csv
from .win_rate import split


def wilson(wins, n):
    if not n:
        return None
    z = 1.959963984540054
    p = wins / n
    center = p + z*z / (2*n)
    radius = z * math.sqrt(p*(1-p)/n + z*z/(4*n*n))
    return [round(100 * min(1., max(0., v / (1 + z*z/n))), 2)
            for v in (center-radius, center+radius)]


def interval(team, valid):
    if not valid:
        return None, None
    # Parallel instances of the official engine may start with identical
    # seeds. Do not silently count those as independent observations.
    groups = defaultdict(list)
    for row in valid:
        groups[row["player_seed"], row["physics_seed"]].append(row["winner"] == team)
    if len(groups) == len(valid):
        return "Wilson", wilson(sum(r["winner"] == team for r in valid), len(valid))
    clusters = [(sum(g), len(g)) for g in groups.values()]
    if len(clusters) < 20 or len({w/n for w, n in clusters}) < 2:
        return "insufficient clusters", None
    # Fixed resampling seed for reproducible, descriptive percentile bounds.
    rng = random.Random(2026)
    rates = []
    for _ in range(4000):
        batch = rng.choices(clusters, k=len(clusters))
        rates.append(100*sum(w for w, _ in batch)/sum(n for _, n in batch))
    cuts = quantiles(rates, n=40, method="inclusive")
    return "cluster bootstrap", [round(cuts[0], 2), round(cuts[-1], 2)]


def metrics(team, rows):
    result = summarize(team, rows)
    valid = [r for r in rows if r["status"] == "valid"]
    n = len(valid)
    result["draw_pct"] = round(100*result["draws"]/n, 1) if n else None
    result["loss_pct"] = round(100*result["losses"]/n, 1) if n else None
    result["retries"] = sum(r["attempts"] == 2 for r in rows)
    result["attempts"] = sum(r["attempts"] or 0 for r in rows)
    result["seed_groups"] = len({(r["player_seed"], r["physics_seed"]) for r in valid})
    method, bounds = interval(team, valid)
    result["ci_method"] = method
    result["ci95_low"], result["ci95_high"] = bounds or (None, None)
    return result


def revision(*paths):
    return fingerprint([sha256_file(ROOT / p) for p in paths])


def report(req, bundle, plan, versions, rows, run, elapsed, healthy=True, prior=None):
    require(re.fullmatch(r"[1-9][0-9]{0,17}", run) and type(elapsed) is int and elapsed >= 0, "run")
    require(len(rows) == req.games and [m["game"] for m in rows] == list(range(1, req.games+1)), "order")
    a, b = req.pair(0)["ids"]
    blocks, limit, timeout = split(req, plan)
    teams = {}
    for key in (a, b):
        teams[key] = dict(label=plan["teams"][key]["label"], version=versions.get(key),
                          all=metrics(key, rows),
                          left=metrics(key, [r for r in rows if r["left"] == key]),
                          right=metrics(key, [r for r in rows if r["right"] == key]))
    t = teams[a]["all"]
    healthy = bool(healthy and versions and not t["unconfirmed"])
    rules = plan["rules"]
    data = dict(workflow="win-rate", schema=1, run=run, main=a, opponent=b, engine=req.engine,
                memory=req.memory, games=req.games, side=req.side, engine_version=rules["version"],
                half_time=rules["half_time"], engine_rules=fingerprint(rules),
                opponent_name_id=fingerprint(plan["teams"][b]["name"]),
                runtime=revision("server/isolated.Dockerfile", "server/prepare-isolated.sh", "server/build.sh",
                                 "bintest/runner.py", "bintest/isolated.py", "bintest/sandbox.py",
                                 "bintest/launch_players.py", "server/rc26-reference.json"),
                extractor=revision("bintest/records.py", "bintest/verification.py",
                                   "bintest/major_report.py", "bintest/win_rate_report.py"),
                validation=req.validate, complete=healthy and t["complete"], healthy=healthy,
                elapsed_seconds=elapsed, seed_base=bundle["base"], player_seed_policy=(
                    "server" if not req.simple and req.seed == "auto" else
                    "replay" if req.seed == "previous" else "sequence"),
                parallel=limit, jobs=len(blocks), timeout_minutes=timeout, teams=teams,
                series=[dict(opponent=b, versions=versions, matches=rows, stats=t)], total=t)
    if req.compare and not req.validate:
        data["comparison"] = compare(data, prior, req.compare, win_rate=True)
    return data


def summary(data, charts):
    t = data["total"]
    a, b = data["main"], data["opponent"]
    teams = data["teams"]
    rows = data["series"][0]["matches"]
    status = ("کنترل بدون بازی" if data["validation"] else "کامل" if data["complete"] else "ناقص")
    lines = [f"## Win Rate Test · {teams[a]['label']} vs {teams[b]['label']} · {status}", "",
             f"{data['engine']} · سرور {data['engine_version']} · Fresh · {data['games']} بازی در برنامه · "
             f"{data['jobs']} بخش · حداکثر {data['parallel']} هم‌زمان · {data['elapsed_seconds']} ثانیه از برنامه‌ریزی",
             "", f"معتبر {t['valid']} · نامعتبر {t['invalid']} · اجرا‌نشده {t['skipped']} · "
             f"نامعلوم {t['unconfirmed']} · تلاش مجدد ثبت‌شده {t['retries']} · تکمیل {t['completion_pct']}٪",
             "", f"برنامهٔ چپ/راست {t['planned_left']}/{t['planned_right']} · "
             f"معتبر {t['left_games']}/{t['right_games']} · بذر پایه {show(data['seed_base'])} · "
             f"سیاست بذر {data['player_seed_policy']}", "",
             *table(["نام", "شناسه", "اثر انگشت نسخه"], [
                 [v["label"], k, (v["version"] or "—")[:16]] for k, v in teams.items()]), ""]
    if t["left_games"] != t["right_games"]:
        lines += ["**تعداد بازی‌های معتبر دو سمت برابر نیست.**", ""]
    if not data["healthy"]:
        lines += ["**توقف زیرساخت یا بخش تأییدنشده** · شمار تلاش‌ها فقط شامل دادهٔ دریافتی است.", ""]
    if data["validation"]:
        lines += ["کنترل بدون بازی درخواست شد. نتیجه‌ای برای مسابقات ثبت نشده است.", ""]
    else:
        results, details = [], []
        for k, item in teams.items():
            for side, label in (("all", "کل"), ("left", "چپ"), ("right", "راست")):
                s = item[side]
                ci = "—" if s["ci95_low"] is None else f"{s['ci95_low']}–{s['ci95_high']}"
                results.append([item["label"], label, s["valid"],
                                *[show(s[c]) if s["valid"] else "—" for c in
                                  ("wins", "draws", "losses", "win_pct", "draw_pct", "loss_pct")],
                                ci, show(s["ci_method"]),
                                *[show(s[c]) if s["valid"] else "—" for c in
                                  ("scored", "conceded", "goal_difference", "mean_goals", "mean_conceded", "points")]])
            s = item["all"]
            details.append([k, show(s["main_mean_possession_pct"]), s["main_possession_games"],
                            *[show(s["main_"+field]) for field in COLUMNS]])
        lines += table(["تیم", "سمت", "معتبر", "برد", "مساوی", "باخت", "برد ٪", "مساوی ٪", "باخت ٪",
                        "بازهٔ ۹۵٪ برد", "روش", "زده", "خورده", "تفاضل", "میانگین زده", "میانگین خورده",
                        "امتیاز"], results)
        lines += ["", f"مخرج هر نرخ، بازی معتبر همان ردیف است. {t['seed_groups']} جفت بذر متمایز در کل. "
                  "بازه‌ها تقریبی‌اند و به استقلال نمونه‌ها یا گروه‌های بذر و ثبات شرایط متکی‌اند.", "",
                  *table(["شناسه", "مالکیت تخمینی ٪", "نمونهٔ بازی", "زرد", "قرمز", "خطا", "فرمان ضربه",
                          "فرمان گرفتن"], details), ""]
        if charts and t["valid"]:
            lines += ["~~~mermaid", "xychart-beta", '    title "درصد برد و تساوی در بازی‌های معتبر"',
                      f'    x-axis ["{a}", "مساوی", "{b}"]', "    y-axis 0 --> 100",
                      f"    bar [{t['win_pct']}, {t['draw_pct']}, {t['loss_pct']}]", "~~~", ""]
    if c := data.get("comparison"):
        lines += [f"### مقایسه با {c['run']} · {c['main']} → {a}", "", c["message"],
                  "نسخهٔ تیم اصلی تغییر کرده است." if c["main_changed"] else "نسخهٔ تیم اصلی یکسان است.", ""]
        if c["changes"]:
            lines += ["اختلاف در " + "، ".join(c["changes"]), ""]
        if "delta" in c:
            pts, gd, pct = c["delta"]["مجموع"]
            lines += [f"تغییر برد {pct:+g} واحد درصد · امتیاز {pts:+g} · تفاضل گل {gd:+g}. "
                      "این اختلاف برتری قطعی را اثبات نمی‌کند.", ""]
    detail = []
    for r in rows:
        errors = [REASONS[x] for x in r["errors"]]
        if r.get("reason") == "time":
            errors.append("فرصت ناکافی برای بازی و تکرار")
        score = f"{r['goals_left']}–{r['goals_right']}" if r["status"] == "valid" else "—"
        detail.append([r["game"], r["left"], r["right"], score, STATES[r["status"]], show(r["attempts"]),
                       "همگام" if r["sync"] else "واقعی", show(r["planned_seed"]), show(r.get("player_seed")),
                       show(r.get("physics_seed")), " / ".join(errors)])
    lines += ["### بازی‌ها به ترتیب برنامه", "", "بذر فیزیک در کنترل برنامه نیست. تکرار دقیق تضمین نمی‌شود.", "",
              *table(["شماره", "چپ", "راست", "گل چپ–راست", "وضعیت", "تلاش", "ساعت", "بذر برنامه",
                      "بازیکن", "فیزیک", "مشکل فنی"], detail), ""]
    return "\n".join(lines)


def chart(data):
    """Standalone SVG with fixed geometry, public IDs, numbers and no active content."""
    a, b = data["main"], data["opponent"]
    rows = data["series"][0]["matches"]
    colors = ("#15806b", "#697b92", "#c05638")
    parts = ['<svg xmlns="http://www.w3.org/2000/svg" width="1000" height="610" viewBox="0 0 1000 610">',
             '<rect width="100%" height="100%" fill="#f3f6fa"/>',
             '<g fill="#18324a" font-family="sans-serif" font-size="16">']
    def label(x, y, value, anchor="start"):
        parts.append(f'<text x="{x}" y="{y}" text-anchor="{anchor}">{value}</text>')
    def line(x1, y1, x2, y2, color="#18324a", width=2):
        parts.append(f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{color}" stroke-width="{width}"/>')
    label(34, 36, f"Win Rate Test   ·   Fresh   ·   n = {data['total']['valid']} / {len(rows)}")
    label(959, 36, "برد سبز، تساوی خاکستری، باخت نارنجی", "end")
    label(34, 78, "تیم")
    label(440, 78, "درصد برد و بازهٔ ۹۵٪", "middle")
    label(744, 78, "گل و تفاضل", "middle")
    label(899, 78, "درصد برد چپ / راست", "middle")
    for i, key in enumerate((a, b)):
        y = 110 + 96*i
        item = data["teams"][key]
        s = item["all"]
        label(34, y+5, key)
        x = 225
        for field, color in zip(("wins", "draws", "losses"), colors):
            end = x + s[field] * 4.3 * 100 / s["valid"]
            line(x, y, end, y, color, 19)
            x = end
        label(744, y+5, f"{s['scored']} – {s['conceded']}  ({s['goal_difference']:+d})", "middle")
        label(899, y+5, f"{show(item['left']['win_pct'])} / {show(item['right']['win_pct'])}", "middle")
        label(34, y+36, f"{s['win_pct']}%")
        if s["ci95_low"] is not None:
            lo, hi = [225 + 4.3*s[c] for c in ("ci95_low", "ci95_high")]
            line(lo, y+31, hi, y+31)
            for x in (lo, hi):
                line(x, y+25, x, y+37)
            label(440, y+57, f"{s['ci95_low']} – {s['ci95_high']} %", "middle")
    label(35, 310, a + "   ·   100%")
    label(959, 310, "درصد برد تجمعی تیم اول به ترتیب شمارهٔ بازی", "end")
    for y, tick in ((330, "100"), (410, "50"), (490, "0")):
        line(86, y, 963, y, "#c8d3df", 1)
        label(70, y+5, tick, "end")
    width, valid, wins = 877/len(rows), 0, 0
    points = []
    for r in rows:
        x = 86 + (r["game"]-.5)*width
        color = "#d7dce4"
        if r["status"] == "valid":
            valid += 1
            wins += r["winner"] == a
            color = colors[0 if r["winner"] == a else 1 if r["winner"] is None else 2]
            points.append(f"{x:.2f},{490-160*wins/valid:.2f}")
        line(x, 512, x, 532, color, width-1)
        if r["game"] == 1 or r["game"] % 10 == 0:
            label(x, 554, r["game"], "middle")
    parts.append('<polyline points="' + " ".join(points) + '" stroke="#125bb1" stroke-width="3" fill="none"/>')
    label(960, 588, "خاکستری روشن یعنی بدون نتیجهٔ معتبر. ترتیب برنامه شواهد یادگیری نیست.", "end")
    return "\n".join(parts + ["</g></svg>"])


def export(req, data, dest):
    dest.mkdir(mode=0o700)
    body = summary(data, req.settings["charts"])
    if req.formats in ("همه", "Markdown"):
        (dest / "report.md").write_text(body, encoding="utf-8")
    if req.formats in ("همه", "JSON"):
        write_json(dest / "report.json", data)
    if req.formats in ("همه", "CSV"):
        info = {k:v for k,v in data.items() if not isinstance(v, (list, dict))}
        for key in ("main", "opponent"):
            entry = data["teams"][data[key]]
            info[key+"_label"] = entry["label"]
            info[key+"_version"] = entry["version"]
        rows = [dict(kind="game") | info | row | dict(errors=" / ".join(row["errors"]))
                for row in data["series"][0]["matches"]]
        for team in data["teams"].values():
            for section in ("all", "left", "right"):
                rows.append(dict(kind="stats", scope=section) | info | team[section])
        if c := data.get("comparison"):
            diff = c.get("delta", {}).get("مجموع", (None, None, None))
            rows.append(dict(kind="comparison", prior_run=c["run"], prior_main=c["main"],
                             main_changed=c["main_changed"], differences=" / ".join(c["changes"]),
                             note=c["message"], points_delta=diff[0], gd_delta=diff[1], win_pct_delta=diff[2]))
        write_csv(dest / "report.csv", rows)
    if req.settings["charts"] and data["total"]["valid"]:
        (dest / "win-rate.svg").write_text(chart(data), encoding="utf-8")
    return body
