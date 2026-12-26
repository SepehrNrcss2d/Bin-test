"""Translate the form to rcssserver 19 parameters and consistent time boundaries."""
from __future__ import annotations

from dataclasses import dataclass

from .config import ConfigError, require


EXTRA_HALVES = 2
EXTRA_HALF_SECONDS = 100
# 5 kicks and up to 5 sudden-death kicks per side. The server may also
# spend simulation steps positioning players and announcing the result.
SHOOTOUT_TIMEOUT_ALLOWANCE = 600


@dataclass(frozen=True)
class Periods:
    normal_half: int
    normal_end: int
    extra_half: int
    timed_end: int
    starts: tuple[int, ...]


def periods(rule):
    step = rule["simulator_step"]
    halves = rule["nr_normal_halfs"]
    extra_halves = rule["nr_extra_halfs"]
    half = rule["half_time"] * 1000 // step
    extra = rule.get("extra_half_time", 0) * 1000 // step
    normal = halves * half
    extra_starts = range(normal, normal + extra_halves * extra, extra) if extra_halves else ()
    return Periods(half, normal, extra, normal + extra_halves * extra,
                   (*range(0, normal, half), *extra_starts))


def with_options(base, extra, shootout):
    rule = dict(base)
    if extra:
        rule.update(nr_extra_halfs=EXTRA_HALVES, extra_half_time=EXTRA_HALF_SECONDS,
                    golden_goal=False)
        rule["match_timeout"] += EXTRA_HALVES * EXTRA_HALF_SECONDS
    if shootout:
        rule.update(penalty_shoot_outs=True, pen_nr_kicks=5, pen_max_extra_kicks=5,
                    pen_random_winner=False)
        rule["match_timeout"] += SHOOTOUT_TIMEOUT_ALLOWANCE
    return rule


def profile_label(plan):
    if plan.get("engine") == "simple":
        return "تست ساده"
    rules = plan["rules"]
    extra, shootout = bool(rules["nr_extra_halfs"]), rules["penalty_shoot_outs"]
    if "timing" not in rules:
        return "تنظیمات پیشین"
    if plan["sync"] or plan["type_seed_policy"] != "server" or extra != shootout:
        return "تنظیمات سفارشی"
    return "حذفی ۲۰۲۶" if extra else "گروهی ۲۰۲۶"


def check_rules(candidate, base):
    require(isinstance(candidate, dict), "Invalid server rules")
    exact = with_options(base, bool(candidate.get("nr_extra_halfs")),
                         candidate.get("penalty_shoot_outs") is True)
    if candidate != exact:
        raise ConfigError("Plan server rules differ from the supported profiles")
