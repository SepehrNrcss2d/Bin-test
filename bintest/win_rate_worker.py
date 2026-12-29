"""Run one private block. Only bounded scores and validated identifiers leave the runner."""
from __future__ import annotations

import shutil
import subprocess
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from . import isolated
from .config import ConfigError, SHA256, read_json, require
from .major_job import game_failure
from .major_report import REASONS, fingerprint, planned, valid_game, version
from .win_rate import attempt_seconds, schedule, split

ERRORS = set(REASONS) - {"interrupted"}


def assignments(req, plan):
    blocks, _, _ = split(req, plan)
    # Validate all slots once with one protected fetch. No extra download per shard.
    return [list(range(1, req.games + 1))] if req.validate else blocks


def checked_result(req, plan, match, stats):
    result = valid_game(req, plan, match, stats)
    require(all(result["goals_" + s] == result["regulation_goals_" + s]
                and result["penalty_goals_" + s] == 0 for s in ("left", "right")),
            "unexpected period result")
    return result


def trial(req, plan, match, state, root, server, label):
    # Each attempt uses two disposable copies. Never mount the pristine pair.
    with TemporaryDirectory(dir=root) as tmp:
        logs = Path(tmp) / "logs"
        logs.mkdir()
        dirs = {key: shutil.copytree(src, Path(tmp) / key, symlinks=True)
                for key, src in state.items()}
        try:
            stats = isolated.play(server, match, plan, dirs, logs, label)
        except FileNotFoundError as exc:
            if exc.filename not in (str(logs / "match.rcg"), str(logs / "match.rcl")):
                raise
            return None, "invalid"
        except (ConfigError, subprocess.TimeoutExpired) as exc:
            # Unknown, policy, environment and engine-integrity errors propagate.
            return None, game_failure(exc)
        result = checked_result(req, plan, match, stats)
        return result, None


def perform(req, bundle, part, teams, root, server, label, deadline):
    plan = schedule(req, bundle, teams)
    blocks = assignments(req, plan)
    require(1 <= part <= len(blocks), "block")
    slots = blocks[part - 1]
    state = isolated.prepare(req.pair(0), teams, root)
    versions = {k: version(k, teams[k]) for k in state}
    rows, stop = [], None
    if not req.validate:
        require((server / "bin/rcssserver").is_file(), "server runtime")
    for slot in slots:
        match = plan["matches"][slot - 1]
        row = planned(match, plan)
        if req.validate:
            rows.append(row | dict(status="planned", attempts=0, errors=[]))
            continue
        if not stop and time.monotonic() + 2 * attempt_seconds(plan) > deadline:
            stop = "time"
        if stop:
            rows.append(row | dict(status="skipped", attempts=0, errors=[], reason=stop))
            continue
        errors = []
        for attempt in (1, 2):
            valid, reason = trial(req, plan, match, state, root, server, label)
            if valid is not None:
                rows.append(valid | dict(attempts=attempt, errors=errors))
                break
            require(reason in ERRORS, "technical reason")
            errors.append(reason)
        else:
            rows.append(row | dict(status="invalid", attempts=2, errors=errors))
    return dict(block=part, versions=versions, matches=rows)


def check_block(obj, req, plan, part, slots):
    """Rebuild the allowlist before upload and again after downloading a block."""
    versions = obj["versions"]
    require(set(versions) == set(req.pair(0)["ids"])
            and all(SHA256.fullmatch(v) for v in versions.values()), "versions")
    rows, stopped = [], None
    for slot, raw in zip(slots, obj["matches"], strict=True):
        m = plan["matches"][slot - 1]
        row = planned(m, plan)
        errors = raw["errors"]
        require(type(errors) is list and len(errors) <= 2 and all(e in ERRORS for e in errors),
                "error code")
        if req.validate:
            row.update(status="planned", attempts=0, errors=[])
        elif stopped or raw["status"] == "skipped":
            stopped = stopped or "time"
            row.update(status="skipped", attempts=0, errors=[], reason=stopped)
        elif raw["status"] == "valid":
            require(len(errors) <= 1, "attempts")
            row = checked_result(req, plan, m, raw) | dict(attempts=1+len(errors), errors=errors)
        else:
            require(len(errors) == 2, "missing retry")
            row.update(status="invalid", attempts=2, errors=errors)
        rows.append(row)
    clean = dict(block=part, versions=versions, matches=rows)
    require(fingerprint(obj) == fingerprint(clean), "block mismatch")
    return clean


def collect(req, plan, folder):
    versions, rows = {}, []
    blocks = assignments(req, plan)
    expected = {f"part-{n}.json" for n in range(1, len(blocks) + 1)}
    require(not folder.is_symlink() and (not folder.exists()
            or {p.name for p in folder.iterdir()} <= expected), "unexpected files")
    for part, slots in enumerate(blocks, 1):
        path = folder / f"part-{part}.json"
        require(not path.is_symlink(), "unsafe block path")
        if not path.exists():
            for n in slots:
                rows.append(planned(plan["matches"][n-1], plan) |
                            dict(status="unconfirmed", attempts=None, errors=[], reason="interrupted"))
            continue
        require(path.is_file() and path.stat().st_size <= 512 * 1024, "block size")
        item = check_block(read_json(path), req, plan, part, slots)
        require(not versions or versions == item["versions"], "version drift")
        versions = item["versions"]
        rows.extend(item["matches"])
    require([r["game"] for r in rows] == list(range(1, req.games+1)), "incomplete partition")
    return versions, rows
