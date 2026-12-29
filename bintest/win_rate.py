"""Validated Win Rate inputs and a global schedule independent of runner order."""
from __future__ import annotations

import json
import math
import re
import secrets

from .config import RULES, read_json, require
from .major import (ADVANCED, EMPTY, ENGINES, FORMATS, LEVELS, LOCK, MEMORY, MODES, SIDES, SLOTS,
                    FormError, Request, check_input, number, preview_specs, select, unique, validate_lock)
from .planning import MAX_SEED, build_plan
from .simple import simple_plan

PROFILES = {"۵۰ استاندارد": (ENGINES[0], 50), "۱۰۰ ساده": (ENGINES[1], 100),
            "۵۰ ساده": (ENGINES[1], 50)}
FIELDS = {"first", "second", "profile", "parallel", "mode", "advanced"}
DEFAULTS = dict(seed="auto", compare="", charts=True, retention=14, formats=FORMATS[0])
AUTO = 20  # Standard Linux concurrency on Free. The scheduler enforces availability.
WORK_MINUTES = 330
OVERHEAD = 15


def parse(values):
    check_input(type(values) is dict and not values.keys() - FIELDS, "فیلد ناشناخته در فرم.")
    lock = read_json(LOCK)
    validate_lock(lock)
    check_input(values.get("first") and values.get("second") and values["second"] != EMPTY,
                "دو تیم متفاوت را انتخاب کنید.")
    main, opponents = select({"main_team": values.get("first"), SLOTS[0]: values.get("second")},
                             lock["teams"])
    profile = values.get("profile", next(iter(PROFILES)))
    check_input(type(profile) is str and profile in PROFILES, "ترکیب موتور و تعداد بازی معتبر نیست.")
    engine, games = PROFILES[profile]
    mode = values.get("mode")
    check_input(mode in MODES, "نوع اجرا باید صریح انتخاب شود.")
    raw = values.get("advanced", "{}")
    check_input(type(raw) is str and len(raw) <= 1024, "تنظیمات پیشرفته بیش از حد طولانی است.")
    try:
        extra = json.loads(raw or "{}", object_pairs_hook=unique)
    except (ValueError, RecursionError):
        raise FormError("تنظیمات پیشرفته باید شیء JSON با کلیدهای یکتا باشد.") from None
    check_input(type(extra) is dict and not extra.keys() - DEFAULTS.keys(), "کلید پیشرفته ناشناخته است.")
    opts = DEFAULTS | extra
    check_input(type(opts["charts"]) is bool and opts["formats"] in FORMATS, "مقدار charts یا formats نامعتبر است.")
    keep = number(opts["retention"], "مدت نگهداری", 1, 90)
    prev = opts["compare"]
    check_input(type(prev) is str and (not prev or re.fullmatch("[1-9][0-9]{0,17}", prev)),
                "شناسهٔ مقایسه باید Run ID عددی داخل گیومه باشد.")
    seed = opts["seed"]
    if seed not in ("auto", "previous"):
        seed = number(seed, "بذر شروع", 0, MAX_SEED - games + 1)
    check_input(seed != "previous" or prev, "برای تکرار بذرها، شناسهٔ compare را بدهید.")
    limit = values.get("parallel", "auto")
    limit = AUTO if limit == "auto" else number(limit, "ظرفیت موازی", 1, 100)
    settings = ADVANCED | dict(retention=keep, charts=opts["charts"])
    return Request(main, opponents, mode, engine, games, MEMORY[0], min(limit, games), SIDES[0],
                   seed, prev, LEVELS[0], opts["formats"], settings)


def seeds(req, old=None):
    if req.seed == "previous":
        key = req.opponents[0]
        check_input(old and old["complete"] and old["engine"] == req.engine
                    and old["games"] == req.games and key in old["series"],
                    "تکرار بذر به گزارش کامل همان حریف، موتور و تعداد نیاز دارد.")
        return dict(base=None, players=old["series"][key]["players"])
    if req.seed == "auto" and not req.simple:
        # Official defaults leave the player-type seed to the server.
        return dict(base=None, players=[None] * req.games)
    base = secrets.randbelow(MAX_SEED - req.games + 2) if req.seed == "auto" else req.seed
    return dict(base=base, players=list(range(base, base + req.games)))


def schedule(req, bundle, specs=None):
    require(type(bundle) is dict and set(bundle) == {"base", "players"}, "seed fields")
    base, players = bundle["base"], bundle["players"]
    require(type(players) is list and len(players) == req.games, "seed count")
    server = not req.simple and req.seed == "auto"
    if server or req.seed == "previous":
        require(base is None, "seed policy")
    else:
        require(type(base) is int and req.seed in ("auto", base)
                and players == list(range(base, base + req.games)), "seed sequence")
    require(all(x is None if server else type(x) is int and 0 <= x <= MAX_SEED for x in players),
            "seed range")
    teams = preview_specs(req, 0)
    if specs is not None:
        require(set(teams) == set(specs) and all(teams[k][s] == specs[k][s]
                for k in teams for s in ("name", "label")), "identity drift")
        teams = specs
    a, b = req.pair(0)["ids"]
    if req.simple:
        plan = simple_plan(dict(team_a=a, team_b=b, mode="pair", rounds=req.games, half_time=300), teams)
    else:
        plan = build_plan(dict(team_a=a, team_b=b, games=req.games, swap=True, memory="independent",
                               retries=0, sync=False, extra_time=False, penalties=False), teams, read_json(RULES))
    require(req.fresh, "Fresh only")
    plan.update(logs="summary", memory="independent",
                type_seed_policy="server" if server else "win-rate", retries=1)
    for i, (m, seed) in enumerate(zip(plan["matches"], players, strict=True)):
        require(m["game"] == i + 1 and (m["left"], m["right"]) == ((b, a) if i % 2 else (a, b)),
                "layout")
        m["seed"] = seed
    return plan


def attempt_seconds(plan):
    return plan["rules"]["startup_timeout"] + plan["rules"]["match_timeout"] + 45


def split(req, plan):
    """Cover 1..N once. A lower concurrency cap increases waves, never job length."""
    cost = attempt_seconds(plan)
    width = WORK_MINUTES * 60 // (2 * cost)
    require(width > 0 and req.fresh, "time budget or mode")
    jobs = max(math.ceil(req.games / width), req.parallel)
    q, remainder = divmod(req.games, jobs)
    blocks, start = [], 1
    for i in range(jobs):
        size = q + int(i < remainder)
        blocks.append(list(range(start, start + size)))
        start += size
    require(start == req.games + 1 and q > 0 and jobs <= 100, "partition")
    minutes = math.ceil(len(blocks[0]) * 2 * cost / 60)
    require(minutes <= WORK_MINUTES, "time budget")
    return blocks, min(req.parallel, jobs), minutes + OVERHEAD
