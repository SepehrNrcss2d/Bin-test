from __future__ import annotations

import csv
import gzip
import html
import math
import re
import statistics
from collections import Counter
from pathlib import Path

from .config import read_json, require, write_json
from .protocol import BALL, FLOAT, PLAYER, POSITIONS, RED, connected
from .rules import periods, profile_label


TEAM = re.compile(r"^\(team (\d+) ([^ ()]+) ([^ ()]+) (\d+) (\d+)(?: (\d+) (\d+) (\d+) (\d+))?\)$")
MODE = re.compile(r"^\(playmode (\d+) ([a-z0-9_]+)\)$")
SHOW = re.compile(r"^\(show (\d+) ")
REFEREE = re.compile(r"^(\d+)(?:,\d+)?\s+\(referee ([a-z0-9_]+)\)$")
CARD = re.compile(r"(yellow|red)_card_([lr])_(\d+)")
FOUL = re.compile(r"(foul_(?:charge|push|multiple_attack|ballout)|back_pass|free_kick_fault|catch_fault|illegal_defense)_([lr])")
COMMAND = re.compile(r"^\d+(?:,\d+)?\s+Recv ([A-Za-z0-9_+-]{1,15})_\d+: \((kick|tackle|catch|dash)\b")
SEED = re.compile(r"(?:Using given )?Simulator Random Seed: (\d+)")
STATUS_FA = {
    "ok": "کامل",
    "missing": "فایل نتیجه دریافت نشد",
    "setup_error": "آماده‌سازی بستهٔ تیم ناموفق بود",
    "startup_timeout": "آماده شدن سرور یا ثبت بازیکنان از مهلت گذشت",
    "match_timeout": "مسابقه در مهلت تعیین‌شده پایان نیافت",
    "stalled": "چرخهٔ بازی متوقف شد",
    "server_exit": "فرایند سرور متوقف شد",
    "sync_timeout": "سرور منتظر پیام done ماند. اجرای همگام را خاموش کنید.",
    "team_exit": "فرایند تیم متوقف شد",
    "invalid": "اعتبارسنجی مسابقه ناموفق بود",
}
DETAIL_FA = {
    "package hash mismatch": "هش بسته با فهرست تیم‌ها مطابقت ندارد",
    "has unresolved dependencies": "کتابخانهٔ لازم برای اجرای تیم پیدا نشد",
    "Invalid launcher or working directory": "راه‌انداز تیم یا پوشهٔ اجرای آن پیدا نشد",
    "Unexpected server version": "نسخهٔ سرور با تنظیمات مسابقه مطابقت ندارد",
    "RCG setting mismatch": "پارامتر واقعی سرور در لاگ با تنظیمات انتخابی تطبیق ندارد",
    "Missing online coach": "مربی تیم تا پیش از شروع بازی وصل نشد",
    "Unexpected player seed": "بذر نوع بازیکن با تنظیم انتخابی یا بذر سرور یکسان نیست",
    "Incomplete RCG cycle": "توالی چرخه‌های بازی با دوره‌های مسابقه مطابقت ندارد",
    "Missing kick_off_": "شروع یکی از دوره‌ها در لاگ داور ثبت نشده است",
    "Missing time_": "اعلان پایان بازی در لاگ داور کامل نیست",
    "Missing match logs": "فایل‌های بازی از کانتینر دریافت نشدند",
    "Missing or duplicate referee goal": "توالی اعلام گل‌ها در لاگ داور نامعتبر است",
    "Missing player registration": "ثبت یکی از بازیکنان در لاگ داور پیدا نشد",
    "No live messages": "بازیکن ثبت شده اما هنگام بازی هیچ پیامی نفرستاده است",
    "Player silent": "حداقل یک بازیکن برای ۱۰۰ چرخهٔ متوالی پیامی نفرستاد",
    "Missing RCG cycles": "بخشی از چرخه‌های بازی در لاگ وجود ندارد",
    "Goals disagree": "تابلوی نهایی و گل‌های اعلام‌شدهٔ داور اختلاف دارند",
    "Early time_over": "سرور پیش از پایان وقت قانونی بازی را متوقف کرد",
    "Unexpected final team names": "نام تیم‌های ثبت‌شده با برنامهٔ مسابقه مطابقت ندارد",
    "The RCG is incomplete": "لاگ بازی فاقد پایان مسابقه یا تابلوی نهایی است",
    "A player was absent": "یک بازیکن دست‌کم ده فریم متوالی از بازی غایب بود",
    "Missing expected halftime": "پایان نیمهٔ اول در لاگ داور ثبت نشده است",
    "Tied match ended without the requested extra time": "مسابقهٔ مساوی بدون وقت اضافهٔ درخواستی پایان یافت",
    "Tied match ended without the requested penalty shootout": "مسابقهٔ مساوی بدون پنالتی درخواستی پایان یافت",
    "Penalty scoreboard disagrees with referee": "نتیجهٔ پنالتی در تابلو و لاگ داور یکسان نیست",
}


def parameter(line, key):
    match = re.search(rf"\({key} ({FLOAT})\)", line)
    return float(match[1]) if match else None


def sample_possession(line, ball_size, types):
    ball = BALL.search(line)
    if ball is None or ball_size is None:
        return "missing"
    bx, by = map(float, ball.groups())
    sides = set()
    for side, _, type_id, flags, x, y in POSITIONS.findall(line):
        if not connected(int(flags, 16)):
            continue
        radius = types.get(int(type_id))
        if radius is None:
            return "missing"
        if math.hypot(float(x)-bx, float(y)-by) <= radius + ball_size:
            sides.add(side)
    if len(sides) == 1:
        return sides.pop()
    return "contested" if sides else "free"


def log_lines(path):
    opener = gzip.open if str(path).endswith(".gz") else open
    with opener(path, "rt", encoding="utf-8", errors="replace") as stream:
        while line := stream.readline(262145):
            require(len(line) <= 262144, f"Unexpectedly long log line in {Path(path).name}")
            yield line.rstrip("\r\n")


def inspect_rcg(path, audit=None):
    lines = iter(log_lines(path))
    header = next(lines, "")
    require(header in ("ULG4", "ULG5", "ULG6"), "Unsupported RCG header")
    if audit:
        require(header == "ULG6", "Expected a ULG6 recording")
    mode = ""
    terminal = None
    scores = []
    ball_size = None
    player_types = {}
    possession = Counter()
    latest_show = -1
    latest_possession = -1
    saw_roster = False
    missing_streak = Counter()
    max_missing_streak = Counter()
    removed = set()
    for line in lines:
        if line.startswith("(server_param "):
            ball_size = parameter(line, "ball_size")
            if audit:
                audit.header("server_param", line)
        elif line.startswith("(player_param ") and audit:
            audit.header("player_param", line)
        elif line.startswith("(player_type "):
            fields = [parameter(line, k) for k in ("id", "player_size", "kickable_margin")]
            if all(x is not None and math.isfinite(x) and x >= 0 for x in fields):
                key, size, margin = fields
                player_types[int(key)] = size + margin
        elif row := MODE.fullmatch(line):
            mode_cycle, mode = int(row[1]), row[2]
            if mode == "time_over":
                terminal = mode_cycle
        elif row := TEAM.fullmatch(line):
            goals = (int(row[4]), int(row[5]))
            kicks = tuple(int(value or 0) for value in row.groups()[5:])
            scores.append((int(row[1]), (row[2], row[3]), goals, kicks))
        elif row := SHOW.match(line):
            cycle = int(row[1])
            require(cycle >= latest_show, "RCG cycles are out of order")
            latest_show = cycle
            players = {(side, int(number)): int(flags, 16)
                       for side, number, _, flags in PLAYER.findall(line)}
            if audit:
                require(len(players) == 22, f"Incomplete RCG roster at {cycle}")
                audit.frame(cycle, players)
            if mode == "play_on" and cycle > latest_possession:
                latest_possession = cycle
                possession[sample_possession(line, ball_size, player_types)] += 1
                if players:
                    removed.update(k for k, state in players.items() if state & RED)
                    for side in ("l", "r"):
                        for number in range(1, 12):
                            key = (side, number)
                            if key in removed or connected(players.get(key, 0)):
                                missing_streak[key] = 0
                            else:
                                missing_streak[key] += 1
                                max_missing_streak[key] = max(max_missing_streak[key], missing_streak[key])
                    saw_roster = True
    require(terminal is not None and latest_show >= terminal and scores and scores[-1][0] >= terminal,
            "The RCG is incomplete (missing full-time mode, final frame or scoreboard)")
    require(saw_roster or (audit and audit.allow_no_play_on and audit.last), "The RCG has no live player state")
    require(max(max_missing_streak.values(), default=0) < 10, "A player was absent for 10 consecutive live frames")
    return terminal, scores, possession


def inspect_rcl(path, left_name, right_name, audit=None):
    stats = {"l": Counter(), "r": Counter()}
    team_to_side = {left_name: "l", right_name: "r"}
    events = []
    for line in log_lines(path):
        if row := REFEREE.fullmatch(line):
            cycle, event = int(row[1]), row[2]
            if audit:
                audit.referee(cycle, event)
            if event in ("half_time", "time_extended", "penalty_winner_l", "penalty_winner_r", "penalty_draw"):
                events.append((cycle, event))
            elif card := CARD.fullmatch(event):
                stats[card[2]][card[1] + "_cards"] += 1
            elif foul := FOUL.fullmatch(event):
                if foul[1].startswith("foul_"):
                    stats[foul[2]]["fouls_called"] += 1
                else:
                    stats[foul[2]]["other_violations"] += 1
        else:
            if audit:
                audit.client(line)
            if (row := COMMAND.match(line)) and (side := team_to_side.get(row[1])):
                stats[side][row[2] + "_commands"] += 1
    return stats, events


def score_phases(terminal, scores, events, rule, match):
    timeline = periods(rule)
    _, names, goals, kicks = scores[-1]
    require(names == (match["name_left"], match["name_right"]), "Unexpected final team names")
    require(terminal >= timeline.normal_end, "Server stopped before the end of regulation")
    halftime = next((cycle for cycle, event in events if event == "half_time"), None)
    require(halftime is not None and timeline.normal_half <= halftime <= timeline.normal_half + 1,
            "Missing expected halftime in the referee log")

    extra_starts = [cycle for cycle, event in events if event == "time_extended"]
    expected = timeline.starts[rule["nr_normal_halfs"]:]
    overtime = bool(extra_starts)
    normal_score = goals
    if overtime:
        require(expected and len(extra_starts) == len(expected)
                and all(a <= b <= a+1 for a, b in zip(expected, extra_starts))
                and terminal >= timeline.timed_end, "Unfinished or unexpected extra time")
        before_extra = [score for cycle, _, score, _ in scores if cycle <= timeline.normal_end]
        require(before_extra and before_extra[-1][0] == before_extra[-1][1],
                "Missing tied regulation score before extra time")
        normal_score = before_extra[-1]
    elif expected and goals[0] == goals[1]:
        require(False, "Tied match ended without the requested extra time")

    pen_left, miss_left, pen_right, miss_right = kicks
    shootout = any(kicks)
    if shootout:
        require(rule["penalty_shoot_outs"] and goals[0] == goals[1]
                and terminal >= (timeline.timed_end if overtime else timeline.normal_end),
                "Unexpected penalty shootout")
    elif rule["penalty_shoot_outs"] and goals[0] == goals[1]:
        require(False, "Tied match ended without the requested penalty shootout")
    announce = next((event for _, event in reversed(events) if event.startswith("penalty_")), None)
    decisive = (pen_left, pen_right) if shootout else goals
    winner = (match["left"] if decisive[0] > decisive[1] else
              match["right"] if decisive[1] > decisive[0] else None)
    if announce:
        announced = {"penalty_winner_l": match["left"], "penalty_winner_r": match["right"],
                     "penalty_draw": None}[announce]
        require(shootout and announced == winner, "Penalty scoreboard disagrees with referee")
    overtime_score = tuple(goals[i] - normal_score[i] for i in range(2))
    require(min(overtime_score) >= 0, "Invalid score progression")
    return {
        "end_cycle": terminal, "halftime_cycle": halftime,
        "regulation_goals_left": normal_score[0], "regulation_goals_right": normal_score[1],
        "extra_time_played": overtime,
        "extra_time_goals_left": overtime_score[0], "extra_time_goals_right": overtime_score[1],
        "penalties_played": shootout, "penalty_goals_left": pen_left, "penalty_goals_right": pen_right,
        "penalty_misses_left": miss_left, "penalty_misses_right": miss_right,
        "goals_left": goals[0], "goals_right": goals[1], "winner": winner,
        "decided_by": ("draw" if winner is None else "penalties" if shootout
                       else "extra_time" if overtime else "regulation"),
    }


def match_stats(rcg, rcl, match, rules, *, audit=None):
    terminal, scores, possession = inspect_rcg(rcg, audit)
    stats, events = inspect_rcl(rcl, *scores[-1][1], audit=audit)
    score = score_phases(terminal, scores, events, rules, match)
    counted = sum(possession[k] for k in ("l", "r", "contested", "free"))
    result = {
        **score,
        "sampled_play_on": counted, "missing_play_on": possession["missing"],
        "contested_frames": possession["contested"], "free_frames": possession["free"],
    }
    if audit:
        result.update(audit.finish(score, scores))
    for side, label in (("l", "left"), ("r", "right")):
        result[f"possession_{label}_pct"] = round(100 * possession[side] / counted, 2) if counted else None
        for key in ("yellow_cards", "red_cards", "fouls_called", "other_violations",
                    "kick_commands", "tackle_commands", "catch_commands", "dash_commands"):
            result[f"{key}_{label}"] = stats[side][key]
    return result


def pack_logs(directory):
    for suffix in ("rcg", "rcl"):
        for path in directory.glob(f"*.{suffix}"):
            with path.open("rb") as source, gzip.open(str(path)+".gz", "wb", compresslevel=3) as target:
                while data := source.read(1024**2):
                    target.write(data)
            path.unlink()


def winner_of(row):
    if "winner" in row:
        return row["winner"]
    left, right = row["goals_left"], row["goals_right"]
    return row["left"] if left > right else row["right"] if right > left else None


def standings(rows, ids):
    totals = {key: Counter() for key in ids}
    differences = {key: [] for key in ids}
    for row in rows:
        if row["status"] != "ok":
            continue
        for side, opposite in (("left", "right"), ("right", "left")):
            item = totals[row[side]]
            scored, conceded = row[f"goals_{side}"], row[f"goals_{opposite}"]
            item["played"] += 1
            item["scored"] += scored
            item["conceded"] += conceded
            item["goal_difference"] += scored - conceded
            differences[row[side]].append(scored - conceded)
            winner = winner_of(row)
            if winner == row[side]:
                item["wins"] += 1
                item["points"] += 3
            elif winner is None:
                item["draws"] += 1
                item["points"] += 1
            else:
                item["losses"] += 1
    for item in totals.values():
        for key in ("played", "wins", "draws", "losses", "scored", "conceded", "goal_difference", "points"):
            item.setdefault(key, 0)
    return [{"team": k, **v, "win_pct": round(100*v["wins"]/v["played"], 1) if v["played"] else None,
             "mean_goals": round(v["scored"]/v["played"], 3) if v["played"] else None,
             "goal_difference_stddev": round(statistics.pstdev(differences[k]), 3) if v["played"] else None}
            for k, v in sorted(totals.items(), key=lambda x: (
                -x[1]["points"], -x[1]["goal_difference"], -x[1]["scored"], x[0]))]


def table(columns, rows):
    return ["| " + " | ".join(columns) + " |",
            "| " + " | ".join("---" for _ in columns) + " |",
            *["| " + " | ".join(str(value) for value in row) + " |" for row in rows]]


def write_csv(path, rows):
    cols = list(dict.fromkeys(k for row in rows for k, val in row.items()
                             if not isinstance(val, (list, dict))))
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=cols, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def team_title(plan, key):
    spec = plan["teams"][key]
    return spec.get("label", spec.get("name", key))


def match_detail_fa(row):
    detail = row.get("detail") or ""
    for source, translation in DETAIL_FA.items():
        if source in detail:
            return translation
    return STATUS_FA.get(row["status"], "نتیجهٔ نامعتبر")


def score_text(row, prefix, sides):
    first, opponent = (row.get(prefix + side) for side in sides)
    if first is None or opponent is None:
        return "—"
    return f"\u200e{first}–{opponent}\u200e"


def match_display(plan, row, primary):
    side = "left" if row["left"] == primary else "right"
    sides = (side, "right" if side == "left" else "left")
    location = "چپ" if side == "left" else "راست"
    if row["status"] != "ok":
        return [row["game"], location, "—", "—", "—", match_detail_fa(row)]
    extra = row.get("extra_time_played", False)
    shootout = row.get("penalties_played", False)
    timed_score = score_text(row, "goals_", sides)
    normal_score = score_text(row, "regulation_goals_", sides) if extra else timed_score
    penalty_score = score_text(row, "penalty_goals_", sides) if shootout else "—"
    phase = "ضربات پنالتی" if shootout else "وقت اضافه" if extra else "وقت قانونی"
    winner = winner_of(row)
    if winner is None:
        outcome = f"مساوی در {phase}"
    else:
        result = "برد" if winner == primary else "باخت"
        outcome = f"{result} در {phase} · برنده {team_title(plan, winner)}"
    return [row["game"], location, normal_score, timed_score if extra else "—", penalty_score, outcome]


def markdown_report(plan, games_by_pair, groups, rows, stats, counts):
    clock = "همگام آزمایشی" if plan["sync"] else "زمان واقعی"
    if plan.get("engine") == "simple":
        clock = f'هر نیمه {plan["rules"]["half_time"]} ثانیهٔ شبیه‌سازی'
    report = [
        "# نتایج مسابقات روبوکاپ", "",
        f"**{profile_label(plan)}** · {clock} · سرور {plan['rules']['version']}", "",
        f'**مسابقات معتبر {counts["ok"]} از {len(rows)}** · '
        f'مسابقات نامعتبر یا بدون نتیجه {len(rows)-counts["ok"]}', "",
        "در هر جدول، گل‌های تیم اول پیش از گل‌های حریف آمده‌اند. "
        "ستون پایان وقت اضافه مجموع گل‌ها تا پایان آن دوره را نشان می‌دهد. ضربات پنالتی جدا شمرده می‌شوند.", "",
    ]
    verified = [r for r in rows if r["status"] == "ok" and r.get("verified_parameters")]
    if verified:
        report.extend([
            f"تطبیق تنظیمات، حضور بازیکنان و نتیجه با لاگ بازی و داور برای {len(verified)} مسابقه انجام شد.",
            "",
        ])
        seeds = [r["physics_seed"] for r in verified if r.get("physics_seed") is not None]
        if len(set(seeds)) < len(seeds):
            report.extend(["برخی مسابقات بذر فیزیک مشترک دارند. هنگام مقایسه، ستون `physics_seed` را ببینید.", ""])
        if any(not r.get("sampled_play_on") for r in verified):
            report.extend(["برای برخی بازی‌ها نمونهٔ قابل استفاده برای برآورد مالکیت وجود ندارد.", ""])
        warnings = Counter()
        for row in verified:
            for side in ("left", "right"):
                if row.get(f"model_warnings_{side}"):
                    warnings[row[side]] += 1
        for key, count in warnings.items():
            report.extend([f"{team_title(plan, key)} در {count} مسابقه هشدار باز نشدن فایل مدل داده است. "
                           "اثر آن بر بازی مشخص نیست. برای بررسی پیام اصلی از `logs=all` استفاده کنید.", ""])
        if any(r.get("type_warnings") for r in verified):
            report.extend(["سرور برخی درخواست‌های تغییر نوع بازیکن را نپذیرفت. ستون `type_warnings` را ببینید.", ""])
        if plan.get("engine") == "simple" and any(r.get("synch_mode") is False for r in verified):
            report.extend(["مسابقه‌های شامل بستهٔ ناسازگار به‌صورت غیرهمگام اجرا شدند. "
                           "حالت هر بازی در ستون `synch_mode` ثبت شده است.", ""])
    for group in groups:
        games = games_by_pair[group["pair"]]
        first, opponent = games[0]["left"], games[0]["right"]
        wins, losses = group["a_wins"], group["b_wins"]
        if first != group["team_a"]:
            wins, losses = losses, wins
        report.extend([
            f"## {team_title(plan, first)} مقابل {team_title(plan, opponent)}", "",
            f'**{wins} برد · {group["draws"]} مساوی · {losses} باخت** '
            f'از {group["valid"]} مسابقهٔ معتبر', "",
            *table(["دور", "سمت تیم اول", "وقت قانونی", "پایان وقت اضافه", "پنالتی", "نتیجه و وضعیت"],
                   [match_display(plan, row, first) for row in games]),
            "",
        ])
    report.extend([
        "## آمار کلی", "",
        *table(["تیم", "بازی معتبر", "برد", "مساوی", "باخت", "گل زده", "گل خورده",
                "تفاضل", "امتیاز", "درصد برد", "میانگین گل زده", "انحراف معیار تفاضل"], [
            [team_title(plan, r["team"]), *[r[k] if r[k] is not None else "—" for k in (
                "played", "wins", "draws", "losses", "scored", "conceded", "goal_difference",
                "points", "win_pct", "mean_goals", "goal_difference_stddev")]] for r in stats
        ]),
        "",
    ])
    failures = [r for r in rows if r["status"] != "ok"]
    if failures:
        report.extend(["## مسابقات ناموفق یا بدون نتیجه", ""])
        report.extend(f'- `{r["id"]}` · {team_title(plan, r["left"])} و {team_title(plan, r["right"])} · '
                      f'{match_detail_fa(r)}' for r in failures)
        report.extend(["", "جزئیات فنی هر خطا در فیلد `detail` فایل `results.json` ثبت شده است."])
    return "\n".join(report) + "\n"


def aggregate(plan, incoming, destination):
    by_id = {r["id"]: r for r in plan["carry"]}
    pending = set(plan["pending"])
    incoming = Path(incoming)
    # GitHub extracts a single artifact directly into the download directory.
    # Multiple artifacts get one subdirectory per batch with merge-multiple off.
    paths = sorted([*incoming.glob("result-m*.json"), *incoming.glob("batch-*/result-m*.json")])
    for path in paths:
        row = read_json(path)
        key = row["id"]
        require(key in pending and key not in by_id, f"Unexpected or duplicate result {key}")
        by_id[key] = row
    rows = []
    for match in plan["matches"]:
        key = match["id"]
        row = by_id.get(key, {"id": key, "status": "missing", "detail": "Job produced no result"})
        require(all(k not in row or v == row[k] for k, v in match.items()),
                f"Result does not match the plan for {key}")
        rows.append({**match, **row})
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    stats = standings(rows, plan["teams"])
    counts = Counter(r["status"] for r in rows)
    write_json(destination / "plan.json", plan)
    write_json(destination / "results.json", rows)
    write_json(destination / "standings.json", stats)
    write_csv(destination / "results.csv", rows)
    write_csv(destination / "standings.csv", stats)
    games_by_pair = {}
    for row in rows:
        games_by_pair.setdefault(row["pair"], []).append(row)
    groups = []
    for pair, games in games_by_pair.items():
        keys = sorted({games[0]["left"], games[0]["right"]})
        local = {x["team"]: x for x in standings(games, keys)}
        a, b = [local[k] for k in keys]
        groups.append({"pair": pair, "team_a": a["team"], "team_b": b["team"],
                       "valid": a["played"], "failed": len(games)-a["played"],
                       "a_wins": a["wins"], "draws": a["draws"], "b_wins": b["wins"],
                       "goals_a": a["scored"], "goals_b": b["scored"],
                       "extra_time_games": sum(bool(r.get("extra_time_played")) for r in games if r["status"] == "ok"),
                       "shootouts": sum(bool(r.get("penalties_played")) for r in games if r["status"] == "ok")})
    write_json(destination / "pairings.json", groups)
    write_csv(destination / "pairings.csv", groups)
    report = markdown_report(plan, games_by_pair, groups, rows, stats, counts)
    (destination / "report.md").write_text(report, encoding="utf-8")
    bars = ['<svg xmlns="http://www.w3.org/2000/svg" width="640" '
            f'height="{65+len(stats)*30}" viewBox="0 0 640 {65+len(stats)*30}">',
            '<rect width="100%" height="100%" fill="#fff"/>',
            '<g font-family="sans-serif" font-size="13" fill="#172334">',
            '<text x="20" y="25" font-size="17">نرخ برد در مسابقات معتبر</text>']
    for i, row in enumerate(stats):
        y = 52 + i*30
        win_pct = row["win_pct"]
        bars.extend([
            f'<text x="20" y="{y}">{html.escape(team_title(plan, row["team"]))}</text>',
            f'<rect x="365" y="{y-11}" width="200" height="13" fill="#dbe6f5"/>',
            f'<rect x="365" y="{y-11}" width="{2*(win_pct or 0):.2f}" height="13" fill="#1763ab"/>',
            f'<text x="575" y="{y}">{win_pct if win_pct is not None else "—"}</text>',
        ])
    bars.append("</g></svg>")
    (destination / "win-rates.svg").write_text("\n".join(bars) + "\n", encoding="utf-8")
    write_json(destination / "counts.json", counts)
    return len(rows)-counts["ok"]
