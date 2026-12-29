"""Read only owner-dispatched Major Test results from this public repository."""
from __future__ import annotations

import json
import urllib.request

from .config import ID, REPO, SHA256, bounded_int, read_json, require
from .major import ENGINES, MEMORY, SIDES, check_input
from .major_report import fingerprint, summarize
from .planning import MAX_SEED
from .selective import NoRedirect, OWNER_ID


def verify_source(run, token, *, win_rate=False):
    """Check provenance before invoking the pinned download action in the public plan job."""
    run_id = bounded_int(int(run), "run", 1, 999_999_999_999_999_999)
    reader = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    def get(suffix):
        url = f"https://api.github.com/repos/{REPO}/actions/runs/{run_id}{suffix}"
        req = urllib.request.Request(url, headers={"Accept":"application/vnd.github+json"})
        req.add_unredirected_header("Authorization", "Bearer "+token)
        with reader.open(req, timeout=20) as res:
            require(res.status == 200 and res.geturl() == url, "endpoint")
            return json.loads(res.read(512*1024))

    workflow = "win-rate-test" if win_rate else "major-test"
    artifact = "win-rate-report" if win_rate else "major-report"
    meta = get("")
    check_input(meta["id"] == run_id and meta["repository"]["id"] == meta["head_repository"]["id"] == 1510666926
                and meta["event"] == "workflow_dispatch" and meta["head_branch"] == "main"
                and meta["path"] == f".github/workflows/{workflow}.yml"
                and meta["actor"]["id"] == meta["triggering_actor"]["id"] == OWNER_ID
                and meta["run_attempt"] == 1 and meta["status"] == "completed"
                and meta["conclusion"] in ("success", "failure"),
                "فقط اجرای دستی پایان‌یافتهٔ مالک در همان گردش‌کار روی main قابل خواندن است.")
    artifacts = get("/artifacts?per_page=100")
    items = artifacts["artifacts"]
    # One report, a runtime and up to 100 public parts.
    if win_rate and artifacts.get("total_count", 0) > 100:
        require(artifacts["total_count"] <= 102, "artifact count")
        items += get("/artifacts?per_page=100&page=2")["artifacts"]
    found = [a for a in items if a["name"] == artifact]
    check_input(len(found) == 1 and not found[0]["expired"] and 0 < found[0]["size_in_bytes"] <= 2097152,
                "گزارش قبلی منقضی، حذف یا خارج از محدوده است. شناسه را پاک یا اجرای دیگری انتخاب کنید.")


def score(row):
    return [row[k] for k in ("points", "goal_difference", "win_pct")]


def snapshot(data, *, win_rate=False):
    """Project a report into bounded identifiers, counters and comparison fingerprints."""
    main = data["main"]
    games = bounded_int(data["games"], "games", 1, 100 if win_rate else 24)
    if win_rate:
        require(data["workflow"] == "win-rate" and len(data["series"]) == 1
                and (games == 50 or (games == 100 and data["engine"] == ENGINES[1]))
                and data["memory"] == MEMORY[0] and data["side"] == SIDES[0], "win rate baseline")
    require(type(data["complete"]) is bool and data["schema"] == 1 and ID.fullmatch(main)
            and data["engine"] in ENGINES and data["memory"] in MEMORY and data["side"] in SIDES
            and 1 <= len(data["series"]) <= 5, "baseline fields")
    out = {k:data[k] for k in ("main", "engine", "memory", "side", "complete", "engine_rules",
                               "extractor", "runtime")}
    require(all(SHA256.fullmatch(out[k]) for k in ("engine_rules", "runtime", "extractor")), "digest")
    if win_rate:
        require(SHA256.fullmatch(data["opponent_name_id"]) and data["opponent"] == data["series"][0]["opponent"]
                and data["half_time"] == 300 and type(data["engine_version"]) is str
                and len(data["engine_version"]) <= 32, "engine or opponent")
        out["conditions"] = fingerprint([data["engine_version"], data["opponent_name_id"], data["half_time"]])
    out.update(games=games, series={}, main_version=None)
    rows = []
    for item in data["series"]:
        key, matches = item["opponent"], item["matches"]
        require(ID.fullmatch(key) and key != main and key not in out["series"]
                and len(matches) == games, "baseline opponent")
        versions = item["versions"]
        if versions:
            require(set(versions) == {main, key} and all(SHA256.fullmatch(v) for v in versions.values())
                    and out["main_version"] in (None, versions[main]), "baseline version")
            out["main_version"] = versions[main]
        elif data["complete"]:
            raise ValueError("no version")
        players, physics, layout = [], [], []
        for i, row in enumerate(matches, 1):
            require(row["game"] == i and {row["left"],row["right"]} == {key, main}
                    and type(row["sync"]) is bool, "baseline layout")
            layout.append((row["left"] == main, row["sync"]))
            if win_rate:
                require((row["left"] == main) == bool(i % 2)
                        and row["status"] in ("valid", "invalid", "skipped", "unconfirmed"),
                        "win rate side or status")
            if row["status"] == "valid":
                for k in ("goals_left", "goals_right", "penalty_goals_left", "penalty_goals_right"):
                    bounded_int(row[k], "score", 0, 9999)
                require(row["winner"] in (main, key, None), "baseline winner")
                if win_rate:
                    diff = row["goals_left"] - row["goals_right"]
                    require(row["winner"] == (row["left"] if diff > 0 else row["right"] if diff < 0 else None)
                            and not row["penalties_played"] and not row["extra_time_played"], "win rate score")
                players.append(bounded_int(row["player_seed"], "seed", 0, MAX_SEED))
                physics.append(bounded_int(row["physics_seed"], "physics", 0, MAX_SEED))
        stats = summarize(main, matches)
        require(not data["complete"] or stats["complete"], "partial baseline")
        require(score(stats) == score(item["stats"]), "series totals")
        out["series"][key] = dict(version=versions.get(key), players=players,
                                  physics=fingerprint(physics), layout=fingerprint(layout),
                                  score=score(stats))
        rows.extend(matches)
    out["total"] = score(summarize(main, rows))
    require(out["total"] == score(data["total"]), "totals")
    return out


def baseline(path, run, *, win_rate=False):
    check_input(path.is_file() and not path.is_symlink() and path.stat().st_size <= 2*1024**2,
                "گزارش قابل خواندن JSON در اجرای قبلی نیست. برای مقایسه، خروجی همه یا JSON لازم است.")
    data = read_json(path)
    check_input(data["run"] == run and data["validation"] is False,
                "اجرای مبنا باید گزارش مسابقه با همان شناسه باشد.")
    return snapshot(data, win_rate=win_rate)


def compare(data, old, run, *, win_rate=False):
    current = snapshot(data, win_rate=win_rate)
    changes = []
    for k, title in (("engine","موتور"), ("engine_rules","قواعد یا شرایط اولیه"),
                     ("memory","حافظه"), ("games","تعداد بازی"), ("side","سیاست سمت"),
                     ("runtime","محیط اجرایی"), ("extractor","نسخهٔ استخراج آمار")):
        if current[k] != old[k]:
            changes.append(title)
    if not (old["complete"] and current["complete"]):
        changes.append("اجرای ناقص")
    if win_rate and current["conditions"] != old["conditions"]:
        changes.append("نسخهٔ سرور یا هویت حریف روی زمین")
    before, after = old["series"], current["series"]
    if set(before) != set(after):
        changes.append("فهرست حریفان")
    keys = sorted(set(before) & set(after))
    for k, title in (("version","نسخهٔ حریف"), ("layout","سمت واقعی یا همگامی"),
                     ("players","بذر بازیکن"), ("physics","بذر فیزیک")):
        changed = [key for key in keys if before[key][k] != after[key][k]]
        if changed:
            changes.append(title+" ("+", ".join(changed)+")")
    changed_main = current["main"] != old["main"] or current["main_version"] != old["main_version"]
    result = dict(run=run, main=old["main"], main_changed=changed_main, changes=changes)
    if any(not c.startswith("بذر فیزیک") for c in changes):
        result["message"] = "شرایط یا تکمیل اجراها متفاوت است. مقایسهٔ عددی ارائه نمی‌شود."
    else:
        def delta(new, prior):
            return [round(a-b, 2) for a,b in zip(new, prior, strict=True)]
        result["delta"] = {k:delta(after[k]["score"], before[k]["score"]) for k in keys}
        result["delta"]["مجموع"] = delta(current["total"], old["total"])
        result["message"] = ("بذر فیزیک متفاوت است. اختلاف‌ها صرفاً توصیفی هستند و شرایط یکسان نیست."
                             if changes else "شرایط ثبت‌شده یکسان‌اند. تکرار دقیق رفتار تضمین نمی‌شود.")
    return result
