from __future__ import annotations

import argparse
import json
import os
import signal
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from .archives import cache_archive, inspect_team, unpack
from .config import ConfigError, ROOT, RULES, load_catalog, read_json, require, sha256_file, validate_team, write_json
from .planning import batches, build_plan, plan_retry
from .records import aggregate
from .runner import run_batch
from .rules import check_rules


CATALOG = ROOT / "teams/catalog.json"


def plan_command(args):
    rules = read_json(RULES)
    catalog = load_catalog(args.catalog)
    if args.prior:
        plan = plan_retry(read_json(args.prior / "plan.json"), read_json(args.prior / "results.json"),
                          catalog, rules)
    else:
        raw = read_json(args.inputs)
        plan = build_plan(raw.get("inputs", raw), catalog, rules)
    write_json(args.output, plan)
    selection = sorted(batches(plan).keys())
    print(f'{len(plan["pending"])} مسابقه در {len(selection)} کار اجرایی برنامه‌ریزی شد', flush=True)
    if args.github_output:
        with args.github_output.open("a", encoding="utf-8") as file:
            print("matrix=" + json.dumps({"batch": selection}, separators=(",", ":")), file=file)
            print(f'parallel={plan["parallel"]}\nretention={plan["retention"]}', file=file)
            print(f'logs={plan["logs"]}', file=file)


def add_team(args):
    require(args.id not in load_catalog(args.catalog), "That catalog ID already exists")
    hash_value = sha256_file(args.archive)
    source = {"tag": args.tag, "asset": args.asset or args.archive.name} if args.tag else {
        "path": str(args.archive.resolve().relative_to(ROOT)),
    }
    spec = validate_team(args.id, {
        "archive": source, "sha256": hash_value, "name": args.name, "start": args.start,
        "workdir": args.workdir, "launcher": args.launcher, "args": args.arg if args.arg is not None
        else [] if args.launcher == "robocup_player" else ["-h", "{host}", "-p", "{port}", "-t", "{name}"],
        "libraries": args.library, "executables": args.executable, "release_confirmed": args.confirm,
    })
    with TemporaryDirectory(prefix="bintest-register-") as work:
        package = Path(work) / "package"
        unpack(args.archive, package)
        inspect_team(package, spec)
    raw = read_json(args.catalog)
    raw["teams"][args.id] = spec
    write_json(args.catalog, raw)
    print(f'Registered {args.id} ({hash_value})')


def main():
    parser = argparse.ArgumentParser(description=__doc__ or "Bin-test binary match harness")
    parser.add_argument("--catalog", type=Path, default=CATALOG)
    commands = parser.add_subparsers(dest="action", required=True)
    plan = commands.add_parser("plan")
    choice = plan.add_mutually_exclusive_group(required=True)
    choice.add_argument("--inputs", type=Path)
    choice.add_argument("--prior", type=Path)
    plan.add_argument("--output", type=Path, required=True)
    plan.add_argument("--github-output", type=Path)
    run = commands.add_parser("run")
    run.add_argument("--server", required=True, type=Path)
    run.add_argument("--isolate-players", action="store_true",
                     help="Run each official entrypoint in the Ubuntu 24.04 player image")
    run.add_argument("--plan", required=True, type=Path)
    run.add_argument("--batch", required=True)
    run.add_argument("--output", required=True, type=Path)
    report = commands.add_parser("report")
    report.add_argument("--plan", required=True, type=Path)
    report.add_argument("--incoming", required=True, type=Path)
    report.add_argument("--output", required=True, type=Path)
    report.add_argument("--github-summary", type=Path)
    check = commands.add_parser("check")
    check.add_argument("ids", nargs="*")
    register = commands.add_parser("register")
    register.add_argument("id")
    register.add_argument("--archive", required=True, type=Path)
    register.add_argument("--start", required=True)
    register.add_argument("--name", required=True)
    register.add_argument("--tag")
    register.add_argument("--asset")
    register.add_argument("--workdir", default=".")
    register.add_argument("--launcher", choices=["bash", "sh", "exec", "robocup_player"], default="bash")
    register.add_argument("--arg", action="append")
    register.add_argument("--library", action="append", default=[])
    register.add_argument("--executable", action="append", default=[])
    register.add_argument("--confirm-publication-rights", dest="confirm", action="store_true")
    args = parser.parse_args()
    if args.action == "plan":
        plan_command(args)
    elif args.action == "run":
        server = args.server.resolve(strict=True)
        require(server.is_file() and os.access(server, os.X_OK), "Expected an executable rcssserver")
        recipe = read_json(args.plan)
        require(args.batch in batches(recipe), "Unknown batch ID")
        check_rules(recipe["rules"], read_json(RULES))
        return 2 if run_batch(server, recipe, args.batch, ROOT, args.output,
                              isolate_players=args.isolate_players) else 0
    elif args.action == "report":
        invalid = aggregate(read_json(args.plan), args.incoming, args.output)
        if args.github_summary:
            content = (args.output / "report.md").read_bytes()
            if len(content) > 850_000:
                content = (content[:850_000].rsplit(b"\n", 1)[0]
                           + "\n\nنسخهٔ کامل در فایل report.md از بستهٔ match-report در دسترس است.\n".encode())
            with args.github_summary.open("a", encoding="utf-8") as stream:
                stream.write(content.decode("utf-8") + "\n")
        return 2 if invalid else 0
    elif args.action == "register":
        add_team(args)
    else:
        catalog = load_catalog(args.catalog)
        print(f"{len(catalog)} catalog entries")
        with TemporaryDirectory(prefix="bintest-check-") as work:
            for team_id in dict.fromkeys(args.ids):
                require(team_id in catalog, f"Unknown team {team_id!r}")
                spec = catalog[team_id]
                package = Path(work) / team_id
                archive = cache_archive(ROOT, spec, Path(work) / "archives")
                unpack(archive, package)
                inspect_team(package, spec)
                print(f"{team_id}: verified archive and launcher")
    return 0


def interrupt(_signal, _frame):
    raise KeyboardInterrupt


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, interrupt)
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit("Bin-test interrupted")
    except (OSError, ValueError, KeyError) as error:
        sys.exit(f"Bin-test: {error}")
