"""Sequential binary matches in one network-disabled container per game."""
from __future__ import annotations

import argparse
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path

from .archives import inspect_team
from .config import ROOT, RULES, bounded_int, load_catalog, read_json, require, write_json
from .isolation import docker
from .planning import FRA_NO_DONE, as_boolean, build_plan
from .records import SEED, aggregate, match_stats
from .runner import MatchError, model_warnings, process_environment, process_group, run_batch, server_arguments
from .verification import LogAudit


IMAGE = "bintest-player:simple"
PORTS = (6000, 6001, 6002)
TIMING = dict(connect_wait=1_000_000, kick_off_wait=35, game_over_wait=10, synch_offset=1)
TYPE_SEED = 75_000


def simple_plan(inputs, catalog):
    rules = read_json(RULES)
    half = bounded_int(inputs.get("half_time", 300), "half_time", 1, 32_767)
    rounds = bounded_int(inputs.get("rounds", 1), "rounds", 1, 1024)
    keep = as_boolean(inputs.get("keep_logs", False), "keep_logs")
    rules.update(half_time=half, startup_timeout=45, match_timeout=2 * half + 120,
                 timing=rules["timing"] | TIMING)
    choices = {k: inputs[k] for k in ("main_team", "opponent_1", "opponent_2", "opponent_3") if k in inputs}
    if not choices:
        choices = {k: inputs[k] for k in ("team_a", "team_b", "mode") if k in inputs}
    plan = build_plan(choices | dict(games=rounds, retries=0, parallel=1, logs="all" if keep else "failed"),
                      catalog, rules)
    plan.update(engine="simple", sync=True, type_seed_policy="paired")
    for match in plan["matches"]:
        match["seed"] = TYPE_SEED + (match["game"] - 1) // 2
        match["sync"] = not any(plan["teams"][match[side]]["sha256"] == FRA_NO_DONE
                                for side in ("left", "right"))
    return plan


@contextmanager
def match_container(server_dir, teams):
    command = ["run", "--detach", "--rm", "--init", "--network", "none", "--pull=never",
               "--user", f"{os.getuid()}:{os.getgid()}", "--cap-drop", "ALL",
               "--security-opt=no-new-privileges", "--read-only",
               "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,mode=1777", "-e", "HOME=/tmp"]
    command.extend(["--mount", f"type=bind,src={server_dir},dst=/opt/rcssserver,readonly"])
    for side, path in teams.items():
        command.extend(["--mount", f"type=bind,src={path},dst=/teams/{side}"])
    container = docker(*command, IMAGE, "sleep", "infinity")
    try:
        yield container
    finally:
        docker("rm", "-f", container)


def start_team(stack, container, package, spec, name, side, directory):
    cwd, launcher, libraries = inspect_team(package, spec)
    root = Path("/teams") / side
    workdir = str(root / cwd.relative_to(package))
    entry = str(root / launcher.relative_to(package))
    ld = ":".join(str(root / p.relative_to(package)) for p in libraries)
    remote = ["docker", "exec", "--workdir", workdir, "-e", "LD_LIBRARY_PATH=" + ld, container]
    log = directory / f"{side}.stderr.log"
    if spec["launcher"] == "robocup_player":
        # The foreground start command is the official per-client launcher.
        for slot in range(1, 13):
            player = stack.enter_context(process_group(
                [*remote, entry, "127.0.0.1", ".", str(slot)],
                directory, process_environment(), log.with_name(f"{side}-{slot:02d}.log")))
            time.sleep(0.5)
            if player.poll() is not None:
                raise MatchError("team_exit", f"{name} client {slot} exited during registration ({player.returncode})")
    else:
        state = "/tmp/state-" + side
        docker("exec", container, "mkdir", "-p", state)
        args = [p.format(host="127.0.0.1", port=PORTS[0], trainer_port=PORTS[1], coach_port=PORTS[2],
                         name=name, state_dir=state) for p in spec["args"]]
        command = [entry, *args] if spec["launcher"] == "exec" else [spec["launcher"], entry, *args]
        stack.enter_context(process_group([*remote, *command], directory, process_environment(), log))
    time.sleep(0.3)


def wait_for_roster(server, log, names, coaches, timeout):
    deadline = time.monotonic() + timeout
    expected = {(name, str(n)) for name in names for n in range(1, 12)}
    while time.monotonic() < deadline:
        banner = log.read_text(encoding="utf-8", errors="replace")
        if server.poll() is not None:
            raise MatchError("server_exit", f"Server exited during registration ({server.returncode})")
        players = set(re.findall(r"player \(([^ ()]+) (\d+)\) connected\.", banner))
        online = set(re.findall(r"online coach \(([^ ()]+)\) connected\.", banner))
        if players == expected and set(coaches) <= online and "Waiting to kick off" in banner:
            return
        time.sleep(0.25)
    raise MatchError("startup_timeout", "Missing players or coaches in the simple test")


def collect_logs(container, outputs):
    # Docker's filesystem copy cannot see the running container's tmpfs.
    with (outputs / "log-copy.stderr.log").open("ab") as errors:
        for suffix in ("rcg", "rcl"):
            path = outputs / f"match.{suffix}"
            with path.open("wb") as stream:
                copied = subprocess.run(["docker", "exec", container, "cat", f"/tmp/{path.name}"],
                                        stdout=stream, stderr=errors, timeout=30, check=False)
            if copied.returncode:
                path.unlink()


def run_trial(server, match, plan, packages, outputs, _state, _attempt, scratch):
    rules = plan["rules"]
    sync = match["sync"]
    names = (match["name_left"], match["name_right"])
    sides = ("left", "right")
    coaches = [name for s, name in zip(sides, names) if plan["teams"][match[s]]["launcher"] == "robocup_player"]
    server_dir = server.parent.parent if server.parent.name == "bin" else server.parent
    remote_server = Path("/opt/rcssserver") / server.relative_to(server_dir)
    args = server_arguments(remote_server, rules, match, sync, PORTS, Path("/tmp"))
    image = docker("image", "inspect", "--format", "{{.Id}}", IMAGE)
    write_json(outputs / "server-settings.json", {
        "engine": "simple", "version": rules["version"], "commit": rules["commit"],
        "argv": args[1:], "sync": sync, "player_image": image, "network": "none",
    })
    log = outputs / "server.log"
    working = {}
    for side in sides:
        working[side] = scratch / side
        shutil.copytree(packages[match[side]], working[side], symlinks=True)
    with match_container(server_dir, working) as container, ExitStack() as stack:
        game = stack.enter_context(process_group(
            ["docker", "exec", "-e", "RCSS_CONF_DIR=/tmp/rcss", "--workdir", "/tmp", container,
             "stdbuf", "-oL", "-eL", *args], outputs, process_environment(), log))
        try:
            time.sleep(1)
            if game.poll() is not None:
                raise MatchError("server_exit", "rcssserver failed to start")
            for side, name in zip(sides, names):
                start_team(stack, container, working[side], plan["teams"][match[side]], name, side, outputs)
            wait_for_roster(game, log, names, coaches, rules["startup_timeout"])
            if game.wait(timeout=rules["match_timeout"]) != 0:
                raise MatchError("server_exit", f"rcssserver exited with status {game.returncode}")
        except subprocess.TimeoutExpired as error:
            raise MatchError("match_timeout", "rcssserver did not finish in time") from error
        finally:
            # Preserve whatever the server wrote before cleanup, including failed matches.
            collect_logs(container, outputs)

    banner = log.read_text(encoding="utf-8", errors="replace")
    if "Waiting too long for clients!" in banner:
        raise MatchError("sync_timeout", "Server timed out waiting for client done messages")
    require(f'rcssserver-{rules["version"]}\n' in banner, "Unexpected server version")
    require("Game Over. Exiting..." in banner, "Missing normal server shutdown")
    seed = SEED.search(banner)
    require(seed, "Missing simulator seed in server log")
    score = re.findall(r"(?m)^[ \t]*Score: (\d+) - (\d+)[ \t]*$", banner)
    teams = re.findall(r"(?m)^[ \t]*'([^']+)' vs '([^']+)'[ \t]*$", banner)
    require(score and teams and teams[-1] == names, "Missing or unexpected server scoreboard")
    require(all((outputs / f"match.{suffix}").is_file() for suffix in ("rcg", "rcl")),
            "Missing match logs from the simple test container")
    audit = LogAudit(match, rules, sync, coaches, int(seed[1]), simple=True)
    stats = match_stats(outputs / "match.rcg", outputs / "match.rcl", match, rules, audit=audit)
    require((stats["goals_left"], stats["goals_right"]) == tuple(map(int, score[-1])),
            "Final server and log scores disagree")
    return stats | {
        "physics_seed": int(seed[1]), "player_image": image,
        "type_warnings": banner.count("no_left_of_that_type"),
        "model_warnings_left": sum(model_warnings(p) for p in outputs.glob("left*.log")),
        "model_warnings_right": sum(model_warnings(p) for p in outputs.glob("right*.log")),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", required=True, type=Path)
    parser.add_argument("--server", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--plan-only", action="store_true")
    args = parser.parse_args()
    if not args.plan_only and args.server is None:
        parser.error("--server is required for running matches")
    inputs = read_json(args.inputs)
    plan = simple_plan(inputs.get("inputs", inputs), load_catalog(ROOT / "teams/catalog.json"))
    output = args.output.resolve()
    write_json(output / "plan.json", plan)
    if args.plan_only:
        print(f'{len(plan["matches"])} بازی برای تست ساده برنامه‌ریزی شد.')
        return 0
    incoming = output / "games"
    run_batch(args.server.resolve(strict=True), plan, None, ROOT, incoming, execute_trial=run_trial)
    invalid = aggregate(plan, incoming, output / "report")
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary).open("a", encoding="utf-8") as stream:
            stream.write((output / "report/report.md").read_text(encoding="utf-8"))
    return 2 if invalid else 0


if __name__ == "__main__":
    from .__main__ import interrupt

    signal.signal(signal.SIGTERM, interrupt)
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit("Bin-test interrupted")
    except (OSError, ValueError, KeyError) as error:
        sys.exit(f"Bin-test: {error}")
