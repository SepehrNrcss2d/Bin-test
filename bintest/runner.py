from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import tarfile
import time
import zipfile
from contextlib import ExitStack, contextmanager
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory

from .archives import cache_archive, inspect_team, unpack
from .config import ConfigError, ROOT, require, write_json
from .isolation import container_prefix, player_network
from .launch_players import TEAM_INTERVAL
from .planning import batches
from .protocol import BEFORE_KICK_OFF, RED, TIME_OVER, Monitor, choose_ports, connected
from .records import SEED, match_detail_fa, match_stats, pack_logs
from .rules import periods
from .verification import LogAudit


class MatchError(ConfigError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def process_environment():
    # Keep runner tokens and service variables outside team and server processes.
    return {"PATH": os.environ.get("PATH", os.defpath), "LANG": "C.UTF-8", "LC_ALL": "C"}


def model_warnings(log):
    # Keep a count even when the log retention policy removes successful logs.
    with log.open("rb") as stream:
        return sum(b"Neither " in line and b".net can be opened" in line for line in stream)


def group_alive(process):
    process.poll()
    try:
        os.killpg(process.pid, 0)
    except ProcessLookupError:
        return False
    return True


def signal_group(process, sig):
    try:
        os.killpg(process.pid, sig)
    except ProcessLookupError:
        pass


@contextmanager
def process_group(command, cwd, env, log):
    with open(log, "wb") as stream:
        process = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                   stdout=stream, stderr=subprocess.STDOUT, start_new_session=True)
    try:
        yield process
    finally:
        if group_alive(process):
            signal_group(process, signal.SIGTERM)
            deadline = time.monotonic() + 2
            while group_alive(process) and time.monotonic() < deadline:
                time.sleep(0.05)
            if group_alive(process):
                signal_group(process, signal.SIGKILL)
        process.wait(timeout=5)


def server_arguments(server, rules, match, sync, ports, directory):
    port, trainer_port, coach_port = ports
    flags = {k: rules[k] for k in ("half_time", "nr_normal_halfs", "nr_extra_halfs",
                                   "penalty_shoot_outs", "simulator_step", "game_log_version")}
    for key in ("extra_half_time", "golden_goal", "pen_nr_kicks", "pen_max_extra_kicks",
                "pen_random_winner"):
        if key in rules:
            flags[key] = rules[key]
    flags.update(rules["timing"])
    flags.update(
        port=port, coach_port=trainer_port, olcoach_port=coach_port,
        synch_mode=sync, keepaway=False, keepaway_logging=False,
        text_logging=True, game_logging=True, text_log_fixed=True, game_log_fixed=True,
        text_log_fixed_name="match", game_log_fixed_name="match",
        text_log_dated=False, game_log_dated=False,
        text_log_dir=str(directory), game_log_dir=str(directory),
        text_log_compression=0, game_log_compression=0,
    )
    argv = [str(server), *(f"server::{k}={str(v).lower() if type(v) is bool else v}" for k, v in flags.items())]
    if match["seed"] is not None:
        argv.append(f'player::random_seed={match["seed"]}')
    return argv


def team_launch(package, spec, match, side, ports, directory, state, attempt, network=None):
    port, trainer_port, coach_port = ports
    cwd, launcher, libraries = inspect_team(package, spec)
    opponent = "right" if side == "left" else "left"
    state.mkdir(parents=True, exist_ok=True)
    options = {
        "host": "127.0.0.1", "port": port, "trainer_port": trainer_port, "coach_port": coach_port,
        "name": match[f"name_{side}"], "state_dir": state,
    }
    args = [value.format(**options) for value in spec["args"]]
    command = [str(launcher), *args]
    if spec["launcher"] == "robocup_player":
        require(launcher.is_relative_to(cwd), "Official start must be inside the working directory")
        entry = "./" + str(launcher.relative_to(cwd))
        prefix = container_prefix(network, cwd, libraries) if network else []
        host = network[1] if network else "127.0.0.1"
        command = [sys.executable, str(ROOT / "bintest/launch_players.py"),
                   str(directory / f".{side}-exits"), *prefix, entry, host, "."]
    elif spec["launcher"] != "exec":
        command.insert(0, spec["launcher"])
    env = process_environment() | {
        "BINTEST_STATE_DIR": str(state),
        "TD_DATA_DIR": str(directory / f"{side}-records"),
        "TD_OPPONENT_DIR": str(state / "opponents"),
        "TD_LOG_OPPONENT": "1",
        "TD_LOG_PASS": "0",
        "TD_LOG_UNMARK": "0",
        "TD_OPPONENT_REVISION": match[f"archive_{opponent}"],
        "TD_MATCH_ID": f'{match["id"]}-a{attempt}',
        "TD_LAUNCH_ID": f'{match["id"]}-a{attempt}-{side}',
    }
    if spec["launcher"] == "robocup_player":
        env.update(RCSS_PORT=str(port), RCSS_COACH_PORT=str(coach_port))
    if libraries and not network:
        env["LD_LIBRARY_PATH"] = os.pathsep.join(map(str, libraries))
    return process_group(command, cwd, env, directory / f"{side}.stderr.log")


def next_frame(monitor, server, deadline, stage, running=()):
    while time.monotonic() < deadline:
        if server.poll() is not None:
            raise MatchError("server_exit", f"Server exited with status {server.returncode} during {stage}")
        for process in running:
            code = process.poll()
            if code not in (0, None) or (code == 0 and not group_alive(process)):
                raise MatchError("team_exit", f"A team launch group stopped during {stage} (status {code})")
        if frame := monitor.frame():
            return frame
    raise MatchError("startup_timeout" if stage != "play" else "match_timeout",
                     f"Timed out during {stage}")


def wait_left(monitor, server, team, name, deadline, not_before=0):
    while True:
        frame = next_frame(monitor, server, deadline, "left connection", (team,))
        if frame.names != ("null", "null"):
            if frame.names != (name, "null"):
                raise MatchError("invalid", f"Unexpected first registered team {frame.names!r}, expected {name}")
            if time.monotonic() >= not_before:
                return


def wait_roster(monitor, server, running, names, expected, deadline, coaches=(), log=None):
    pending = set(coaches)
    while True:
        frame = next_frame(monitor, server, deadline, "roster registration", running)
        if frame.mode != BEFORE_KICK_OFF:
            if pending:
                raise MatchError("invalid", f"Missing online coach at kick-off: {sorted(pending)}")
            raise MatchError("invalid", "The server kicked off before roster validation")
        if frame.names[0] != names[0] or frame.names[1] not in ("null", names[1]):
            raise MatchError("invalid", f"Expected {names!r}, received {frame.names!r}")
        team_sizes = [sum(connected(state) for key, state in frame.roster.items() if key[0] == side)
                      for side in ("l", "r")]
        if frame.names == names and team_sizes == [expected, expected]:
            if pending:
                with log.open(encoding="utf-8", errors="replace") as stream:
                    banner = stream.read(131072)
                pending = {n for n in pending if f"online coach ({n}) connected." not in banner}
            if not pending:
                return


def play_periods(monitor, server, teams, names, rules, exit_dirs=()):
    schedule = periods(rules)
    deadline = time.monotonic() + rules["match_timeout"]
    last_progress = time.monotonic()
    last_cycle = -1
    stopped = {}
    while True:
        # A launcher may exit normally once server sends time_over. Read that
        # frame before judging launcher exits and shutdown.
        stall_deadline = last_progress + 50
        try:
            frame = next_frame(monitor, server, min(deadline, stall_deadline), "play")
        except MatchError as error:
            if error.status == "match_timeout" and stall_deadline < deadline:
                raise MatchError("stalled", f"No cycle progress after {last_cycle}") from error
            raise
        if frame.names != names:
            raise MatchError("invalid", "Team identities changed after kick-off")
        if frame.mode == TIME_OVER:
            if frame.cycle < schedule.normal_end:
                raise MatchError("invalid", f"Early time_over at cycle {frame.cycle}")
            return
        now = time.monotonic()
        if frame.cycle > last_cycle:
            last_progress, last_cycle = now, frame.cycle
        if now - last_progress > 50:
            raise MatchError("stalled", f"No cycle progress after {frame.cycle}")
        for side, directory in exit_dirs:
            if not directory.exists():
                continue
            for entry in directory.iterdir():
                slot = int(entry.name)
                if frame.roster.get((side, slot), 0) & RED:
                    continue
                # Allow time for an in-flight red card or time_over frame.
                if now - stopped.setdefault((side, slot), now) >= 1:
                    raise MatchError("team_exit", f"{side} client {slot} exited at cycle {frame.cycle}")
        for team in teams:
            code = team.poll()
            if code not in (None, 0) or (code == 0 and not group_alive(team)):
                # UDP may contain slightly older frames than the launcher.
                since = stopped.setdefault(team.pid, now)
                if frame.cycle < schedule.normal_end - 5 or now - since >= 1:
                    raise MatchError("team_exit", f"Launch group failed at cycle {frame.cycle}")


def run_trial(server, match, plan, packages, outputs, state, attempt, scratch, isolate_players=False):
    rules = plan["rules"]
    official = {s for s in ("left", "right") if plan["teams"][match[s]]["launcher"] == "robocup_player"}
    coaches = [match[f"name_{s}"] for s in sorted(official)]
    ports = choose_ports(official=bool(official))
    server_env = process_environment() | {"RCSS_CONF_DIR": str(scratch / "server-config")}
    argv = server_arguments(server, rules, match, plan["sync"], ports, outputs)
    names = (match["name_left"], match["name_right"])
    server_log = outputs / "server.log"
    with ExitStack() as stack:
        network = stack.enter_context(player_network()) if isolate_players and official else None
        image = network[2] if network else None
        write_json(outputs / "server-settings.json", {
            "version": rules["version"], "commit": rules["commit"],
            "argv": argv[1:], "sync": plan["sync"], "player_image": image,
            "isolated_clients": sorted(official) if network else [],
            "server_cpu_count": len(os.sched_getaffinity(0)),
        })
        prepared = {}
        for side in ("left", "right"):
            key = match[side]
            dest = scratch / side
            shutil.copytree(packages[key], dest, symlinks=True)
            prepared[side] = team_launch(dest, plan["teams"][key], match, side, ports, outputs,
                                         state / key, attempt, network if side in official else None)
        server_started = time.monotonic()
        proc = stack.enter_context(process_group(argv, scratch, server_env, server_log))
        monitor = stack.enter_context(Monitor(ports[0]))
        deadline = time.monotonic() + rules["startup_timeout"]
        next_frame(monitor, proc, deadline, "server startup")
        with server_log.open(encoding="utf-8", errors="replace") as stream:
            banner = stream.read(32768)
        require(f'rcssserver-{rules["version"]}\n' in banner, "Unexpected server version")
        physics = SEED.search(banner)
        require(physics is not None, "Missing simulator seed in server log")
        if official:
            # SS2DTR allows one second for the server check and three to warm up.
            time.sleep(max(3.0, server_started + 4.0 - time.monotonic()))
        # SS2DTR starts the entire left team (including coach) before the right.
        not_before = time.monotonic() + (TEAM_INTERVAL if "left" in official else 0)
        left = stack.enter_context(prepared["left"])
        wait_left(monitor, proc, left, names[0], deadline, not_before)
        right = stack.enter_context(prepared["right"])
        wait_roster(monitor, proc, (left, right), names, rules["players_per_team"], deadline,
                    coaches, server_log)
        try:
            exits = [(s[0], outputs / f".{s}-exits") for s in official]
            play_periods(monitor, proc, (left, right), names, rules, exits)
        except MatchError as error:
            if error.status != "server_exit" or proc.returncode != 0:
                raise
            # The final UDP packet can be lost. Only accept complete RCG + RCL evidence below.
        # Give auto_mode its full post-game window to flush both logs.
        if proc.wait(timeout=rules["timing"]["game_over_wait"] * rules["simulator_step"] / 1000 + 15) != 0:
            raise MatchError("server_exit", f"Abnormal server shutdown ({proc.returncode})")
    diagnostics = server_log.read_text(encoding="utf-8", errors="replace")
    if "Waiting too long for clients!" in diagnostics:
        raise MatchError("sync_timeout", "Server timed out waiting for client done messages")
    audit = LogAudit(match, rules, plan["sync"], coaches, int(physics[1]))
    result = match_stats(outputs / "match.rcg", outputs / "match.rcl", match, rules, audit=audit)
    return {**result, "physics_seed": int(physics[1]), "player_image": image,
            "model_warnings_left": model_warnings(outputs / "left.stderr.log"),
            "model_warnings_right": model_warnings(outputs / "right.stderr.log"),
            "missed_sync_cycles": diagnostics.count("Someone missed a cycle"),
            "type_warnings": diagnostics.count("no_left_of_that_type")}


def move_state(state, prior):
    prior.parent.mkdir(parents=True, exist_ok=True)
    old = prior.with_name(prior.name + "-previous")
    if prior.exists():
        prior.rename(old)
    try:
        # Scratch and prior share the job's temporary filesystem.
        state.rename(prior)
    except OSError:
        if old.exists():
            old.rename(prior)
        raise
    if old.exists():
        shutil.rmtree(old)


def run_series(server, plan, fixture, packages, package_errors, output, scratch, execute_trial):
    match = {**fixture, "archive_left": plan["teams"][fixture["left"]]["sha256"],
             "archive_right": plan["teams"][fixture["right"]]["sha256"]}
    history = []
    for key in (match["left"], match["right"]):
        if key in package_errors:
            return {**match, "status": "setup_error", "detail": package_errors[key], "attempts": history}
    prior = scratch / "memory" / match["pair"]
    result, status, detail = {}, "invalid", "Match did not complete"
    for attempt in range(1, plan["retries"]+2):
        logs = output / match["id"] / f"attempt-{attempt}"
        logs.mkdir(parents=True, exist_ok=False)
        start = time.monotonic()
        with TemporaryDirectory(prefix="match-", dir=scratch) as work:
            work = Path(work)
            state = work / "state"
            try:
                if plan["memory"] == "continuous" and prior.exists():
                    shutil.copytree(prior, state, symlinks=True)
                result = execute_trial(server, match, plan, packages, logs, state, attempt, work)
                if plan["memory"] == "continuous":
                    move_state(state, prior)
                status, detail = "ok", ""
            except (ConfigError, OSError, subprocess.SubprocessError) as error:
                status, detail = getattr(error, "status", "invalid"), str(error)[:2000]
                result = {}
        history.append({"attempt": attempt, "status": status, "detail": detail,
                        "elapsed_seconds": round(time.monotonic() - start, 2)})
        # Only server and launcher logs are intended as public artifacts.
        for side in ("left", "right"):
            shutil.rmtree(logs / f"{side}-records", ignore_errors=True)
        if plan["logs"] == "summary" or (plan["logs"] == "failed" and status == "ok"):
            shutil.rmtree(logs)
        else:
            pack_logs(logs)
        outcome = match_detail_fa({"status": status, "detail": detail})
        print(f'{match["id"]} · تلاش {attempt} · {outcome}', flush=True)
        if status == "ok":
            break
    return {**match, **result, "status": status, "detail": detail, "attempts": history}


def run_batch(server, plan, key, root, output, *, isolate_players=False, execute_trial=None):
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    wanted = set(batches(plan)[key]) if key is not None else set(plan["pending"])
    if execute_trial is None:
        execute_trial = partial(run_trial, isolate_players=isolate_players)
    fixtures = [m for m in plan["matches"] if m["id"] in wanted]
    team_ids = sorted({m[s] for m in fixtures for s in ("left", "right")})
    packages, package_errors = {}, {}
    invalid = 0
    with TemporaryDirectory(prefix="bintest-") as work:
        scratch = Path(work).resolve()
        for team_id in team_ids:
            spec = plan["teams"][team_id]
            try:
                archive = cache_archive(root, spec, scratch / "archives")
                package = scratch / "packages" / team_id
                unpack(archive, package)
                inspect_team(package, spec)
                packages[team_id] = package
            except (OSError, ConfigError, ValueError, tarfile.TarError, zipfile.BadZipFile,
                    subprocess.SubprocessError) as error:
                package_errors[team_id] = str(error)[:2000]
        for fixture in fixtures:
            result = run_series(server, plan, fixture, packages, package_errors, output, scratch, execute_trial)
            write_json(output / f'result-{fixture["id"]}.json', result)
            invalid += result["status"] != "ok"
    print(f'{len(fixtures)-invalid} نتیجهٔ معتبر از {len(fixtures)} مسابقه', flush=True)
    return invalid
