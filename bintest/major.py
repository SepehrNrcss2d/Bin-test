"""Major Test dispatch, public planning and reproducible player-type seeds."""
from __future__ import annotations

import json
import math
import os
import re
import secrets
from dataclasses import dataclass

from .config import ROOT, ConfigError, bounded_int, load_catalog, read_json, require
from .planning import MAX_CONTINUOUS, MAX_SEED
from .selection import (EMPTY, ENGINES, LOCK, MODES, FormError, check_input, make_plan,
                        validate_lock)

PRESETS = ROOT / "teams/major-presets.json"
MANUAL = "انتخاب دستی"
SLOTS = tuple(f"opponent_{n}" for n in range(1, 6))
TEAM_FIELDS = ("main_team", *SLOTS)
MEMORY = ("Fresh", "Series Learning")
SIDES = ("متناوب", "همیشه چپ", "همیشه راست")
LEVELS = ("کامل", "خلاصه")
FORMATS = ("همه", "Markdown", "CSV", "JSON")
FIELDS = {*TEAM_FIELDS, "mode", "preset", "games", "engine", "memory", "parallel",
          "side", "seed", "compare", "report", "formats", "advanced"}
ADVANCED = dict(speed="auto", half_time=300, knockout=False, stats="all",
                charts=True, retention=14, timeout=0)


def unique(pairs):
    check_input(len(dict(pairs)) == len(pairs), "کلید تکراری در تنظیمات پیشرفته.")
    return dict(pairs)


def number(value, title, low, high):
    try:
        return bounded_int(value, title, low, high)
    except ConfigError:
        raise FormError(f"{title} باید عدد صحیح از {low} تا {high} باشد.") from None


def presets(teams):
    choices = read_json(PRESETS)
    require(isinstance(choices, dict) and MANUAL not in choices, "preset schema")
    for title, ids in choices.items():
        require(re.fullmatch(r"[a-zA-Z0-9آ-ی۰-۹ ‌_-]{1,60}", title)
                and title == title.strip() and isinstance(ids, list) and 1 <= len(ids) <= 5
                and all(isinstance(k, str) and k in teams for k in ids)
                and len(set(ids)) == len(ids), "invalid saved opponents")
    return choices


def select(values, teams):
    by_name = {v["label"]: k for k, v in teams.items()}

    def resolve(field):
        label = values.get(field, EMPTY)
        if label in ("", EMPTY):
            return None
        check_input(isinstance(label, str) and label in by_name,
                    "نام تیم در فهرست مجاز نیست. فرم را دوباره از main باز کنید.")
        return by_name[label]

    main = resolve("main_team")
    check_input(main, "تیم اصلی را انتخاب کنید.")
    opponents = [key for field in SLOTS if (key := resolve(field))]
    saved = values.get("preset", MANUAL)
    groups = presets(teams)
    if saved != MANUAL:
        check_input(isinstance(saved, str) and saved in groups, "ترکیب ذخیره‌شده معتبر نیست.")
        check_input(not opponents, "برای استفاده از ترکیب آماده، همهٔ خانه‌های دستی را خالی بگذارید.")
        opponents = groups[saved]
    check_input(1 <= len(opponents) <= 5, "یک تا پنج حریف یا یک ترکیب ذخیره‌شده انتخاب کنید.")
    check_input(main not in opponents, "تیم اصلی هم در فهرست حریفان است.")
    check_input(len(set(opponents)) == len(opponents), "حریف تکراری را حذف کنید.")
    return main, tuple(opponents)


def advanced(raw):
    check_input(isinstance(raw, str) and len(raw) <= 1024, "تنظیمات پیشرفته طولانی یا نامعتبر است.")
    try:
        updates = json.loads(raw or "{}", object_pairs_hook=unique)
    except (ValueError, RecursionError):
        raise FormError("تنظیمات پیشرفته باید یک شیء JSON با کلیدهای یکتا باشد.") from None
    check_input(isinstance(updates, dict) and not updates.keys() - ADVANCED.keys(),
                "گزینهٔ پیشرفته ناشناخته است. راهنمای Major Test را بررسی کنید.")
    data = ADVANCED | updates
    check_input(data["speed"] in ("auto", "realtime") and data["stats"] in ("all", "basic")
                and type(data["knockout"]) is bool and type(data["charts"]) is bool,
                "مقادیر speed، stats، knockout یا charts معتبر نیستند.")
    for key, maximum, title in (("half_time", 32767, "زمان نیمه"), ("retention", 90, "روز نگهداری"),
                                ("timeout", 345, "حد زمانی هر سری به دقیقه")):
        data[key] = number(data[key], title, int(key != "timeout"), maximum)
    return data


@dataclass(frozen=True)
class Request:
    main: str
    opponents: tuple[str, ...]
    mode: str
    engine: str
    games: int
    memory: str
    parallel: int
    side: str
    seed: str | int
    compare: str
    report: str
    formats: str
    settings: dict

    @property
    def validate(self):
        return self.mode == MODES[0]

    @property
    def simple(self):
        return self.engine == ENGINES[1]

    @property
    def fresh(self):
        return self.memory == MEMORY[0]

    def pair(self, index):
        require(type(index) is int and 0 <= index < len(self.opponents), "series")
        return dict(ids=(self.main, self.opponents[index]), engine=self.engine, games=self.games,
                    half=self.settings["half_time"], knockout=self.settings["knockout"],
                    swap=self.side == SIDES[0])


def parse(values):
    check_input(isinstance(values, dict) and not values.keys() - FIELDS, "فیلد ناشناخته در فرم.")
    lock = read_json(LOCK)
    validate_lock(lock)
    main, opponents = select(values, lock["teams"])

    def choice(key, allowed, default=None):
        value = values.get(key, default)
        check_input(value in allowed, f"گزینهٔ {key} را از فرم انتخاب کنید.")
        return value

    # In particular, never infer permission to run from an absent or empty mode.
    mode = choice("mode", MODES)
    engine = choice("engine", ENGINES, ENGINES[1])
    opts = advanced(values.get("advanced", ""))
    simple = engine == ENGINES[1]
    check_input(simple or opts["half_time"] == 300, "نیمهٔ استاندارد ۳۰۰ ثانیه است.")
    check_input(not simple or not opts["knockout"], "حذفی فقط در موتور ۲۰۲۶ پشتیبانی می‌شود.")
    games = number(values.get("games", 5), "تعداد بازی با هر حریف", 1, 24 if simple else MAX_CONTINUOUS)
    parallel = number(values.get("parallel", 5), "سری هم‌زمان", 1, 5)
    previous = values.get("compare", "")
    check_input(isinstance(previous, str) and (not previous or re.fullmatch("[1-9][0-9]{0,17}", previous)),
                "برای مقایسه فقط شناسهٔ عددی اجرای قبلی را وارد کنید.")
    seed = values.get("seed", "auto")
    if seed not in ("auto", "previous"):
        seed = number(seed, "بذر", 0, MAX_SEED)
    check_input(seed != "previous" or previous, "برای تکرار بذرها، شناسهٔ اجرای قبلی را بدهید.")
    req = Request(main, opponents, mode, engine, games, choice("memory", MEMORY, MEMORY[0]),
                  min(parallel, len(opponents)), choice("side", SIDES, SIDES[0]), seed, previous,
                  choice("report", LEVELS, LEVELS[0]), choice("formats", FORMATS, FORMATS[0]), opts)
    budget(req)
    return req


def event():
    return parse(read_json(os.environ["GITHUB_EVENT_PATH"])["inputs"])


def preview_specs(req, index):
    # The official catalog carries the actual names and the reviewed FRA exception.
    public = read_json(LOCK)["teams"]
    official = load_catalog(ROOT / "teams/catalog.json")
    ids = req.pair(index)["ids"]
    both = all(public[k]["group"] == "td" for k in ids)
    specs = {}
    for key in ids:
        label = public[key]["label"]
        if public[key]["group"] == "official":
            spec = official[key]
            require(spec["label"] == label and spec["launcher"] == "robocup_player", "catalog drift")
            specs[key] = spec
        else:
            specs[key] = dict(label=label, name=label if both else "TD", sha256="0"*64)
    return specs


def budget(req):
    # Shared planner also rejects series exceeding 330 minutes of game time.
    rules = make_plan(req.pair(0), preview_specs(req, 0))["rules"]
    cost = rules["startup_timeout"] + rules["match_timeout"] + 45
    minimum = 15 if req.validate else 15 + math.ceil(req.games * cost / 60)
    limit = req.settings["timeout"] or minimum
    check_input(minimum <= limit <= 345,
                f"حد زمانی را صفر یا بین {minimum} و ۳۴۵ دقیقه بگذارید یا تعداد بازی‌ها را کم کنید.")
    return limit


def seed_set(req, previous=None):
    if req.seed == "previous":
        check_input(previous and previous["complete"] and previous["engine"] == req.engine
                    and previous["games"] == req.games and set(previous["series"]) == set(req.opponents),
                    "تکرار بذر به گزارش کامل با همان حریفان، موتور و تعداد بازی نیاز دارد.")
        rows = [previous["series"][key]["players"] for key in req.opponents]
        base = None
    elif req.seed == "auto" and not req.simple:
        # Keep the official default (player seed chosen by the server).
        rows = [[None]*req.games for _ in req.opponents]
        base = None
    else:
        step = 2 if req.simple and req.side == SIDES[0] else 1
        width = (req.games + step - 1) // step
        span = width * len(req.opponents)
        base = secrets.randbelow(MAX_SEED - span + 2) if req.seed == "auto" else req.seed
        check_input(base + span - 1 <= MAX_SEED, "بذر آغازین برای طول دنباله بیش از حد بزرگ است.")
        rows = [[base + i*width + n//step for n in range(req.games)] for i in range(len(req.opponents))]
    return checked_seeds(req, {"base": base, "rows": rows})


def checked_seeds(req, bundle):
    rows = bundle["rows"]
    auto_server = not req.simple and req.seed == "auto"
    require(set(bundle) == {"base", "rows"} and type(rows) is list
            and len(rows) == len(req.opponents), "seed set")
    if auto_server or req.seed == "previous":
        require(bundle["base"] is None, "seed base")
    else:
        base = bounded_int(bundle["base"], "base", 0, MAX_SEED)
        require(type(bundle["base"]) is int and req.seed in ("auto", base), "seed base")
    for i, series in enumerate(rows):
        require(type(series) is list and len(series) == req.games, "series seeds")
        for j, value in enumerate(series):
            require(value is None if auto_server else type(value) is int and 0 <= value <= MAX_SEED,
                    "player seed")
            if bundle["base"] is not None:
                step = 2 if req.simple and req.side == SIDES[0] else 1
                require(value == base + i*((req.games+step-1)//step) + j//step, "sequence")
    return bundle


def series_plan(req, index, bundle, specs=None):
    teams = preview_specs(req, index)
    if specs is not None:
        require(set(teams) == set(specs) and all(teams[k]["name"] == specs[k]["name"]
                and teams[k]["label"] == specs[k]["label"] for k in teams), "team identity")
        teams = specs
    result = make_plan(req.pair(index), teams)
    result["memory"] = "independent" if req.fresh else "continuous"
    result["type_seed_policy"] = "server" if not req.simple and req.seed == "auto" else "major"
    for m, seed in zip(result["matches"], checked_seeds(req, bundle)["rows"][index], strict=True):
        if req.side == SIDES[2]:
            m["left"], m["right"] = m["right"], m["left"]
            m["name_left"], m["name_right"] = m["name_right"], m["name_left"]
        if req.settings["speed"] == "realtime":
            m["sync"] = False
        m["seed"] = seed
    return result
