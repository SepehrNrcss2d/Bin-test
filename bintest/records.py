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


TEAM = re.compile(r"^\(team (\d+) ([^ ()]+) ([^ ()]+) (\d+) (\d+)\)$")
MODE = re.compile(r"^\(playmode (\d+) ([a-z0-9_]+)\)$")
SHOW = re.compile(r"^\(show (\d+) ")
REFEREE = re.compile(r"^\d+(?:,\d+)?\s+\(referee ([a-z0-9_]+)\)$")
CARD = re.compile(r"(yellow|red)_card_([lr])_(\d+)")
FOUL = re.compile(r"(foul_(?:charge|push|multiple_attack|ballout)|back_pass|free_kick_fault|catch_fault|illegal_defense)_([lr])")
COMMAND = re.compile(r"^\d+(?:,\d+)?\s+Recv ([A-Za-z0-9_+-]{1,15})_\d+: \((kick|tackle|catch|dash)\b")
SEED = re.compile(r"(?:Using given )?Simulator Random Seed: (\d+)")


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


def inspect_rcg(path):
    lines = iter(log_lines(path))
    require(next(lines, "") in ("ULG4", "ULG5", "ULG6"), "Unsupported RCG header")
    mode = ""
    terminal = None
    scoreboard = None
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
            scoreboard = (int(row[1]), row[2], row[3], int(row[4]), int(row[5]))
        elif row := SHOW.match(line):
            cycle = int(row[1])
            require(cycle >= latest_show, "RCG cycles are out of order")
            latest_show = cycle
            if mode == "play_on" and cycle > latest_possession:
                latest_possession = cycle
                possession[sample_possession(line, ball_size, player_types)] += 1
                players = {(side, int(number)): int(flags, 16)
                           for side, number, _, flags in PLAYER.findall(line)}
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
    require(terminal is not None and latest_show >= terminal and scoreboard and scoreboard[0] >= terminal,
            "The RCG is incomplete (missing full-time mode, final frame or scoreboard)")
    require(saw_roster, "The RCG has no live player state")
    require(max(max_missing_streak.values(), default=0) < 10, "A player was absent for 10 consecutive live frames")
    return terminal, scoreboard[1:], possession


def inspect_rcl(path, left_name, right_name):
    stats = {"l": Counter(), "r": Counter()}
    team_to_side = {left_name: "l", right_name: "r"}
    halftime = None
    for line in log_lines(path):
        if row := REFEREE.fullmatch(line):
            event = row[1]
            if event == "half_time":
                halftime = int(re.match(r"\d+", line)[0])
            elif card := CARD.fullmatch(event):
                stats[card[2]][card[1] + "_cards"] += 1
            elif foul := FOUL.fullmatch(event):
                if foul[1].startswith("foul_"):
                    stats[foul[2]]["fouls_called"] += 1
                else:
                    stats[foul[2]]["other_violations"] += 1
        elif row := COMMAND.match(line):
            if side := team_to_side.get(row[1]):
                stats[side][row[2] + "_commands"] += 1
    return stats, halftime


def match_stats(rcg, rcl, match, rules):
    terminal, (left_name, right_name, left_score, right_score), possession = inspect_rcg(rcg)
    half_cycles = rules["half_time"] * 1000 // rules["simulator_step"]
    require(terminal >= half_cycles * rules["nr_normal_halfs"], "Server stopped before the end of regulation")
    require((left_name, right_name) == (match["name_left"], match["name_right"]), "Unexpected final team names")
    stats, halftime = inspect_rcl(rcl, left_name, right_name)
    require(halftime is not None and half_cycles <= halftime <= half_cycles+1,
            "Missing expected halftime in the referee log")
    counted = sum(possession[k] for k in ("l", "r", "contested", "free"))
    result = {
        "end_cycle": terminal, "halftime_cycle": halftime, "goals_left": left_score,
        "goals_right": right_score, "winner": (match["left"] if left_score > right_score
                                                else match["right"] if right_score > left_score else None),
        "sampled_play_on": counted, "missing_play_on": possession["missing"],
        "contested_frames": possession["contested"], "free_frames": possession["free"],
    }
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
            if scored > conceded:
                item["wins"] += 1
                item["points"] += 3
            elif scored == conceded:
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


def aggregate(plan, incoming, destination):
    by_id = {r["id"]: r for r in plan["carry"]}
    pending = set(plan["pending"])
    for path in sorted(Path(incoming).glob("batch-*/result-m*.json")):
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
    groups = []
    for pair in dict.fromkeys(r["pair"] for r in rows):
        games = [r for r in rows if r["pair"] == pair]
        keys = sorted({games[0]["left"], games[0]["right"]})
        local = {x["team"]: x for x in standings(games, keys)}
        a, b = [local[k] for k in keys]
        groups.append({"pair": pair, "team_a": a["team"], "team_b": b["team"],
                       "valid": a["played"], "failed": len(games)-a["played"],
                       "a_wins": a["wins"], "draws": a["draws"], "b_wins": b["wins"],
                       "goals_a": a["scored"], "goals_b": b["scored"]})
    write_json(destination / "pairings.json", groups)
    write_csv(destination / "pairings.csv", groups)
    report = ["# Bin-test results", "",
              f'{counts["ok"]} valid of {len(rows)} planned matches. '
              f'{len(rows)-counts["ok"]} incomplete or invalid.', "",
              "## Standings", "",
              *table(["Team", "Played", "W", "D", "L", "GF", "GA", "GD", "Points", "Win %", "Mean GF", "GD SD"], [
                  [r[k] if r[k] is not None else "—" for k in (
                      "team", "played", "wins", "draws", "losses", "scored", "conceded",
                      "goal_difference", "points", "win_pct", "mean_goals", "goal_difference_stddev")] for r in stats]),
              "", "## Pairings", "",
              *table(["A", "B", "Valid", "Failed", "A wins", "Draws", "B wins", "Goals A–B"], [
                  [r["team_a"], r["team_b"], r["valid"], r["failed"], r["a_wins"],
                   r["draws"], r["b_wins"], f'{r["goals_a"]}–{r["goals_b"]}'] for r in groups]),
              "", "## Incomplete matches", ""]
    report.extend(f'- {r["id"]} ({r["left"]} vs {r["right"]}): {r["status"]}' for r in rows if r["status"] != "ok")
    if len(rows) == counts["ok"]:
        report.append("All matches completed.")
    (destination / "report.md").write_text("\n".join(report) + "\n", encoding="utf-8")
    bars = ['<svg xmlns="http://www.w3.org/2000/svg" width="640" '
            f'height="{65+len(stats)*30}" viewBox="0 0 640 {65+len(stats)*30}">',
            '<rect width="100%" height="100%" fill="#fff"/>',
            '<g font-family="sans-serif" font-size="13" fill="#172334">',
            '<text x="20" y="25" font-size="17">Win rate in valid matches</text>']
    for i, row in enumerate(stats):
        y = 52 + i*30
        win_pct = row["win_pct"]
        bars.extend([
            f'<text x="20" y="{y}">{html.escape(row["team"])}</text>',
            f'<rect x="365" y="{y-11}" width="200" height="13" fill="#dbe6f5"/>',
            f'<rect x="365" y="{y-11}" width="{2*(win_pct or 0):.2f}" height="13" fill="#1763ab"/>',
            f'<text x="575" y="{y}">{win_pct if win_pct is not None else "—"}</text>',
        ])
    bars.append("</g></svg>")
    (destination / "win-rates.svg").write_text("\n".join(bars) + "\n", encoding="utf-8")
    write_json(destination / "counts.json", counts)
    return len(rows)-counts["ok"]
