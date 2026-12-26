from __future__ import annotations

import itertools
from collections import defaultdict

from .config import ConfigError, bounded_int, format_name, require
from .rules import check_rules, with_options


MAX_MATCHES = 1024
MATRIX_LIMIT = 256
MAX_CONTINUOUS = 10
MAX_SEED = 2_147_483_647
# Both attempts in 51876309861/m0003 lack done for all FRA clients.
# A replacement archive must be assessed separately.
FRA_NO_DONE = "f7538c9c7f93751e130b1973bb76f9ef81eb4a6b1f9a7e5a35a8d0264bdbdc2b"
DEFAULTS = {
    "mode": "pair", "team_a": "", "team_b": "", "name_a": "", "name_b": "",
    "games": 2, "parallel": 4, "seed": 1200, "sync": False, "swap": True,
    "memory": "independent", "logs": "failed", "retries": 1, "retention": 7,
    "seed_policy": "server", "extra_time": False, "penalties": False,
}


def as_boolean(value, field):
    if type(value) is bool:
        return value
    require(value in ("true", "false"), f"{field} must be a boolean")
    return value == "true"


def resolve_teams(value, catalog, field):
    require(isinstance(value, str), f"{field} must be a list of IDs")
    ids = value.replace(",", " ").split()
    require(len(ids) <= 48 and len(set(ids)) == len(ids), f"{field} contains too many or duplicate IDs")
    for key in ids:
        require(key in catalog, f"Unknown team {key!r} in {field}")
    return ids


def form_inputs(inputs, catalog):
    if "main_team" not in inputs:
        return inputs
    aliases = {}
    for key, spec in catalog.items():
        label = spec.get("label", spec["name"])
        require(label not in aliases or aliases[label] == key, "نام نمایشی دو تیم یکسان است.")
        aliases[label] = key

    def team_id(value):
        require(isinstance(value, str), "شناسهٔ تیم باید متن باشد.")
        if value in ("انتخاب تیم", "بدون حریف"):
            return "none"
        return aliases.get(value, value)

    main = team_id(inputs["main_team"])
    first = team_id(inputs.get("opponent_1", "none"))
    require(main not in ("", "none"), "تیم اصلی را انتخاب کنید.")
    require(first not in ("", "none"), "حریف ۱ را انتخاب کنید.")
    opponents = [team_id(inputs.get(f"opponent_{n}", "none")) for n in (1, 2, 3)]
    selected = [opponent for opponent in opponents if opponent not in ("", "none")]
    require(main not in selected and len(set(selected)) == len(selected),
            "تیم اصلی و حریفان باید شناسه‌های متفاوت داشته باشند.")
    return {**inputs, "mode": "one-vs-all", "team_a": main,
            "team_b": ",".join(selected), "games": inputs.get("games", 5)}


def build_plan(inputs, catalog, rule):
    options = {**DEFAULTS, **form_inputs(inputs, catalog)}
    if "seed" in inputs and "seed_policy" not in inputs:
        # Preserve the meaning of older CLI calls that supplied a starting seed.
        options["seed_policy"] = "increment"
    rule = with_options(rule, as_boolean(options["extra_time"], "extra_time"),
                       as_boolean(options["penalties"], "penalties"))
    retries = bounded_int(options["retries"], "retries", 0, 1)
    mode = options["mode"]
    require(mode in ("single", "pair", "one-vs-all", "round-robin", "compare"), "Unknown match mode")
    a = resolve_teams(options["team_a"], catalog, "team_a")
    b = resolve_teams(options["team_b"], catalog, "team_b")
    require(a and (b or mode == "round-robin"), "Choose IDs from teams/catalog.json")
    if mode == "round-robin":
        require(not b and len(a) >= 2, "Put all round-robin IDs in team_a")
        pairs = list(itertools.combinations(a, 2))
    else:
        require(not set(a) & set(b), "Team lists must have distinct IDs")
        if mode in ("single", "pair"):
            require(len(a) == len(b) == 1, "Choose one ID for each side")
        if mode == "one-vs-all":
            require(len(a) == 1, "Choose one ID in team_a")
        pairs = list(itertools.product(a, b))
    names = {key: catalog[key]["name"] for key in set(a + b)}
    sync = as_boolean(options["sync"], "sync")
    require(not (sync and any(catalog[key].get("sha256") == FRA_NO_DONE for key in names)),
            "نسخهٔ فعلی FRA-UNIted پیام done نمی‌فرستد. تیک اجرای همگام را بردارید.")
    for keys, label in ((a, options["name_a"]), (b, options["name_b"])):
        if label:
            require(len(keys) == 1, "An override requires exactly one ID in its team field")
            key = keys[0]
            require(catalog[key].get("launcher") != "robocup_player" or label == names[key],
                    f"{key}: the official launcher uses the competition team name")
            names[key] = format_name(label)
    games = 1 if mode == "single" else bounded_int(options["games"], "games", 1, MAX_MATCHES)
    require(len(pairs) * games <= MAX_MATCHES, f"A plan can have up to {MAX_MATCHES} matches")
    memory = options["memory"]
    require(memory in ("independent", "continuous"), "Unknown memory mode")
    if memory == "continuous":
        # Keep a pairing within one job, including the worst-case retries.
        seconds = (rule["startup_timeout"] + rule["match_timeout"] + 30) * (retries + 1)
        limit = min(MAX_CONTINUOUS, (345 * 60 - 180) // seconds)
        require(games <= limit, f"Continuous groups permit {limit} games per pairing with these options")
        require(len(pairs) <= MATRIX_LIMIT, f"Continuous groups permit {MATRIX_LIMIT} pairings per run")
    logs = options["logs"]
    require(logs in ("all", "failed", "summary"), "Unknown log retention mode")
    seed = bounded_int(options["seed"], "seed", 0, MAX_SEED)
    seed_policy = options["seed_policy"]
    require(seed_policy in ("server", "fixed", "increment"), "Unknown seed policy")
    require(seed_policy != "increment" or seed + games - 1 <= MAX_SEED, "Seed sequence exceeds int32")
    swap = as_boolean(options["swap"], "swap")
    matches = []
    for pair_index, (first, second) in enumerate(pairs, 1):
        require(names[first] != names[second], f"{first} and {second} require distinct server names")
        for game_idx in range(games):
            left, right = (second, first) if swap and game_idx % 2 else (first, second)
            matches.append({
                "id": f"m{len(matches)+1:04d}", "pair": f"p{pair_index:04d}", "game": game_idx+1,
                "left": left, "right": right, "name_left": names[left], "name_right": names[right],
                "seed": {"server": None, "increment": seed + game_idx, "fixed": seed}[seed_policy],
            })
    return {
        "schema": 1, "mode": mode, "memory": memory, "logs": logs, "swap": swap,
        "type_seed_policy": seed_policy, "sync": sync,
        "parallel": bounded_int(options["parallel"], "parallel", 1, 20),
        "retries": retries,
        "retention": bounded_int(options["retention"], "retention", 1, 30),
        "rules": rule, "matches": matches, "pending": [m["id"] for m in matches],
        "teams": {key: catalog[key] for key in sorted(names)}, "carry": [],
    }


def plan_retry(previous, results, catalog, rule):
    require(previous["schema"] == 1, "Unsupported prior plan schema")
    require(previous.get("engine") != "simple", "تکرار این فرم فقط برای اجراهای موتور استاندارد در دسترس است.")
    require("timing" in previous["rules"] or "timing" not in rule,
            "زمان‌بندی اجرای قبلی متفاوت است. برای جلوگیری از ترکیب نتایج، یک برنامهٔ تازه بسازید.")
    check_rules(previous["rules"], rule)
    require(previous["memory"] == "independent",
            "Cross-run retry requires independent memory. Continuous runs retry in their original job.")
    require(all(catalog.get(k) == v for k, v in previous["teams"].items()),
            "The referenced catalog entries changed. Restore the original entries to retry.")
    ids = {m["id"] for m in previous["matches"]}
    successful = [r for r in results if r.get("status") == "ok" and r["id"] in ids]
    done = {r["id"] for r in successful}
    require(len(done) == len(successful), "Duplicate successful matches in previous run")
    pending = [m["id"] for m in previous["matches"] if m["id"] not in done]
    require(pending, "Every match already finished successfully")
    return {**previous, "pending": pending, "carry": successful}


def batches(plan):
    selected = set(plan["pending"])
    pending = [m for m in plan["matches"] if m["id"] in selected]
    if not pending:
        raise ConfigError("The plan has no pending matches")
    if plan["memory"] == "continuous":
        grouped = defaultdict(list)
        for match in pending:
            grouped[match["pair"]].append(match["id"])
        groups = list(grouped.values())
    else:
        width = (len(pending) + MATRIX_LIMIT - 1) // MATRIX_LIMIT
        groups = [[m["id"] for m in pending[i:i+width]] for i in range(0, len(pending), width)]
    return {f"b{i:03d}": ids for i, ids in enumerate(groups, 1)}
