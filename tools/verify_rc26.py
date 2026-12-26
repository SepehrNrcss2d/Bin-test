"""Offline checks for already downloaded official recordings or a server with no clients."""
from __future__ import annotations

import argparse
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from bintest.config import RULES, read_json
from bintest.protocol import BEFORE_KICK_OFF, Monitor, choose_ports
from bintest.records import SEED, log_lines, match_stats
from bintest.rules import with_options
from bintest.runner import next_frame, process_environment, process_group, server_arguments
from bintest.verification import LogAudit


def check_recording(path):
    stamp, label = path.name.removesuffix(".rcg.gz").split("-", 1)
    left, right = (part.split("_") for part in label.split("-vs-"))
    names = (left[0], right[0])
    match = dict(name_left=names[0], name_right=names[1], left=names[0], right=names[1], seed=None)
    cup = path.parent.name == "Finals"
    rules = with_options(read_json(RULES), cup, cup)
    audit = LogAudit(match, rules, False, names)
    rcl = path.with_name(path.name.replace(".rcg.gz", ".rcl.gz"))
    row = match_stats(path, rcl, match, rules, audit=audit)
    for side, expected in zip(("left", "right"), (left, right)):
        assert row["goals_" + side] == int(expected[1]), row
        assert row["penalty_goals_" + side] == (int(expected[2]) if len(expected) > 2 else 0), row
    assert row["sampled_play_on"] > 0 and row["missing_play_on"] == 0, row
    print(stamp, label, *(f"{k}={row[k]}" for k in ("decided_by", "end_cycle", "sampled_play_on",
          "max_silent_cycles", "verified_parameters", "player_seed")), flush=True)


def check_server(server):
    # No player, coach, trainer or kick-off. Read only the initial monitor and log headers.
    for extra, pen, sync, seed in [(False, False, False, None), (True, True, False, None),
                                   (True, False, False, 1200), (False, True, True, 0)]:
        rules = with_options(read_json(RULES), extra, pen)
        match = dict(seed=seed, name_left="L", name_right="R")
        with TemporaryDirectory() as work:
            folder, ports = Path(work), choose_ports()
            args = server_arguments(server.resolve(), rules, match, sync, ports, folder)
            env = process_environment() | {"RCSS_CONF_DIR": str(folder / "conf")}
            with process_group(args, folder, env, folder / "server.log") as proc, Monitor(ports[0]) as mon:
                frame = next_frame(mon, proc, time.monotonic() + 6, "server startup")
                assert frame.cycle == 0 and frame.mode == BEFORE_KICK_OFF and frame.names == ("null", "null")
            banner = (folder / "server.log").read_text()
            assert "player (" not in banner and "Kick_off" not in banner
            audit = LogAudit(match, rules, sync, (), int(SEED.search(banner)[1]))
            lines = iter(log_lines(folder / "match.rcg"))
            assert next(lines) == "ULG6"
            for name in ("server_param", "player_param"):
                audit.header(name, next(lines))
            assert audit.parameters["player_param"]["random_seed"] == (seed if seed is not None else audit.physics_seed)
            print("Empty server verified", extra, pen, sync, seed, sum(map(len, audit.expected.values())))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server", type=Path)
    parser.add_argument("--records", type=Path)
    args = parser.parse_args()
    if args.server:
        check_server(args.server)
    if args.records:
        games = sorted(args.records.glob("*/*.rcg.gz"))
        assert games, "Expected logs/{GroupA,Finals}/...rcg.gz"
        for game in games:
            check_recording(game)
    if not (args.server or args.records):
        parser.error("Provide --records or --server")
