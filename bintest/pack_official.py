"""Repack the verified RoboCup finals runtime trees without executing them."""
from __future__ import annotations

import argparse
import copy
import gzip
import io
import subprocess
import tarfile
from contextlib import ExitStack
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory

from .archives import inspect_team, member_name, unpack
from .config import ROOT, ConfigError, read_json, require, sha256_file, validate_team, write_json


def credit(source, team):
    return (
        f'RoboCup 2026 Soccer Simulation 2D finals binary — {team["label"]}\n'
        f'Official rank: {team["rank"]}\n'
        "Credit: RoboCup Simulation 2D League and the respective team authors.\n"
        f'Upstream dataset: {source["upstream"]}\n'
        f'Original archive: {source["archive"]}\n'
        f'Original SHA-256: {source["sha256"]}\n'
        f'License of the dataset: CC BY-NC 4.0, {source["license"]}\n'
        "Change: the selected team's bin/ tree was separated into an individual archive. "
        "Executable contents and launchers are unchanged. Upstream Dockerfiles were omitted.\n"
        "This redistribution is for noncommercial evaluation and does not imply endorsement.\n"
    )


def subset(archive, output, source):
    labels = {row["id"]: row for row in source["teams"]}
    counts = dict.fromkeys(labels, 0)
    require(sha256_file(archive) == source["sha256"], "Unexpected official archive contents")
    output.mkdir(parents=True)
    with ExitStack() as stack:
        writers = {}
        for key in labels:
            path = output / f"{key}.tar.gz"
            stream = stack.enter_context(path.open("wb"))
            compressed = stack.enter_context(gzip.GzipFile(
                filename="", fileobj=stream, mode="wb", mtime=0, compresslevel=6))
            writers[key] = stack.enter_context(tarfile.open(fileobj=compressed, mode="w|"))
        with tarfile.open(archive, mode="r|gz") as src:
            for info in src:
                parts = member_name(info.name).parts
                if len(parts) < 3 or parts[0] != "bins" or parts[1] not in labels:
                    continue
                key = parts[1]
                if parts[2] != "bin" and not (
                        len(parts) == 3 and parts[2].upper().startswith(("LICENSE", "COPYING", "NOTICE"))):
                    continue
                require(info.isfile() or info.isdir() or info.issym() or info.islnk(),
                        f"Unsupported member {info.name}")
                item = copy.copy(info)
                item.name = PurePosixPath(*parts[1:]).as_posix()
                item.uid, item.gid, item.uname, item.gname = 0, 0, "", ""
                item.mtime, item.mode, item.pax_headers = 0, info.mode & 0o777, {}
                if item.islnk():
                    target = member_name(item.linkname).parts
                    require(target[:3] == ("bins", key, "bin"), f"External hardlink {item.name}")
                    item.linkname = PurePosixPath(*target[1:]).as_posix()
                data = src.extractfile(info) if info.isfile() else None
                writers[key].addfile(item, data)
                if data:
                    data.close()
                counts[key] += 1
        for key, writer in writers.items():
            require(counts[key] > 1, f"Missing runtime tree {key}")
            data = credit(source, labels[key]).encode("utf-8")
            notice = tarfile.TarInfo(f"{key}/BIN-TEST-SOURCE.txt")
            notice.mode, notice.size = 0o644, len(data)
            writer.addfile(notice, io.BytesIO(data))


def validate(output, source):
    teams = {}
    annotations = [
        "# RoboCup 2026 finals binaries · ranks 1–9",
        "",
        "Repackaged runtime trees for noncommercial competition analysis.",
        "Credit to the RoboCup Simulation 2D League and respective team authors.",
        f'[Official data and notices]({source["upstream"]}) · [Final ranking]({source["ranking"]})'
        f' · [CC BY-NC 4.0]({source["license"]})',
        "",
        f'Original archive SHA-256: {source["sha256"]}',
        "Only each team's runtime tree was repackaged. Team executables and original launchers retain their contents.",
        "",
        "| Rank | Team | Package | SHA-256 |",
        "|---:|---|---|---|",
    ]
    for row in source["teams"]:
        key = row["id"]
        root = f"{key}/bin"
        path = output / f"{key}.tar.gz"
        digest = sha256_file(path)
        team = validate_team(key, {
            "label": row["label"], "name": row["name"],
            "archive": {"tag": source["release"], "asset": path.name}, "sha256": digest,
            "start": f"{root}/start", "workdir": root,
            "launcher": "robocup_player", "args": [], "release_confirmed": True,
            "libraries": [root if k == "." else f"{root}/{k}" for k in row["libraries"]],
            "executables": [f"{root}/{k}" for k in row["executables"]],
        })
        with TemporaryDirectory(prefix="verify-package-") as work:
            folder = Path(work) / "runtime"
            unpack(path, folder)
            cwd, entrypoint, _ = inspect_team(folder, team)
            subprocess.run(["bash", "-n", str(entrypoint)], check=True, cwd=cwd)
        teams[key] = team
        annotations.append(f'| {row["rank"]} | {row["label"]} | {path.name} | {digest} |')
        print(f'PACKAGE {row["rank"]} {key} {path.stat().st_size} {digest}', flush=True)
    write_json(output / "catalog.json", {"schema": 1, "teams": teams})
    (output / "release-notes.md").write_text("\n".join(annotations) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    source = read_json(ROOT / "teams/robocup2026-source.json")
    try:
        subset(args.archive, args.destination, source)
        validate(args.destination, source)
    except (OSError, ConfigError, tarfile.TarError, subprocess.SubprocessError) as error:
        parser.exit(1, f"Package preparation failed: {error}\n")


if __name__ == "__main__":
    main()
