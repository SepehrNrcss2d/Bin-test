from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path, PurePosixPath
from string import Formatter


REPO = "SepehrNrcss2d/Bin-test"
ROOT = Path(__file__).resolve().parents[1]
RULES = ROOT / "server/regulation.json"
ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,47}")
NAME = re.compile(r"[A-Za-z0-9_+-]{1,15}")
ASSET = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
SHA256 = re.compile(r"[0-9a-f]{64}")
FIELDS = {"host", "port", "coach_port", "trainer_port", "name", "state_dir"}
ARCHIVE_SUFFIXES = (".tar.gz", ".tgz", ".tar.xz", ".zip")


class ConfigError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise ConfigError(message)


def format_name(value):
    require(isinstance(value, str) and NAME.fullmatch(value) and value != "null",
            "Team name must have 1–15 ASCII letters, digits, underscores, pluses or dashes")
    return value


def bounded_int(value, field, minimum, maximum):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,12}", value):
        value = int(value)
    require(type(value) is int and minimum <= value <= maximum,
            f"{field} must be an integer from {minimum} to {maximum}")
    return value


def relative_path(path, *, dot=False):
    require(isinstance(path, str) and path and "\\" not in path
            and not any(ord(ch) < 32 or ord(ch) == 127 for ch in path),
            "Expected a relative POSIX file path")
    if dot and path == ".":
        return PurePosixPath(path)
    require(not path.startswith("/") and all(p not in ("", ".", "..") for p in path.split("/")),
            f"Unsafe path {path!r}")
    return PurePosixPath(path)


def sha256_file(path):
    with open(path, "rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                         encoding="utf-8")
    temporary.replace(path)


def read_json(path):
    def unique(pairs):
        obj = dict(pairs)
        require(len(obj) == len(pairs), f"Duplicate JSON key in {path}")
        return obj

    return json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=unique)


def validate_team(team_id, team):
    require(isinstance(team_id, str) and ID.fullmatch(team_id), "Invalid catalog ID")
    required = {"name", "archive", "sha256", "start", "release_confirmed"}
    optional = {"workdir", "args", "launcher", "libraries", "executables", "label"}
    require(isinstance(team, dict) and required <= team.keys() <= required | optional,
            f"{team_id}: missing or unknown catalog fields")
    require(team["release_confirmed"] is True,
            f"{team_id}: publishing permission must be confirmed by the catalog maintainer")
    format_name(team["name"])
    if "label" in team:
        label = team["label"]
        require(isinstance(label, str) and re.fullmatch(r"[A-Za-z0-9_+-][A-Za-z0-9 _+-]{0,62}", label)
                and label == label.strip() and label != "none", f"{team_id}: invalid display label")
    require(isinstance(team["sha256"], str) and SHA256.fullmatch(team["sha256"]),
            f"{team_id}: expected lowercase SHA-256")
    archive = team["archive"]
    require(isinstance(archive, dict), f"{team_id}: expected archive object")
    if archive.keys() == {"path"}:
        path = relative_path(archive["path"])
        require(path.parts[:2] == ("teams", "packages") and len(path.parts) >= 3,
                "Repository packages must be under teams/packages")
        filename = path.name
    else:
        require(archive.keys() == {"tag", "asset"} and all(
            isinstance(archive[k], str) and ASSET.fullmatch(archive[k]) for k in archive),
            "Expected a Release tag and asset in Bin-test")
        filename = archive["asset"]
    require(filename.lower().endswith(ARCHIVE_SUFFIXES), f"{team_id}: unsupported package format")
    relative_path(team["start"])
    relative_path(team.get("workdir", "."), dot=True)
    launcher = team.get("launcher", "bash")
    require(launcher in ("bash", "sh", "exec", "robocup_player"), f"{team_id}: invalid launcher")
    for field in ("libraries", "executables"):
        values = team.get(field, [])
        require(isinstance(values, list) and len(values) <= 24, f"{team_id}: invalid {field}")
        for value in values:
            relative_path(value, dot=field == "libraries")
    default_args = [] if launcher == "robocup_player" else ["-h", "{host}", "-p", "{port}", "-t", "{name}"]
    args = team.get("args", default_args)
    require(launcher != "robocup_player" or args == [], f"{team_id}: use the official three-argument launcher")
    require(isinstance(args, list) and len(args) <= 64, f"{team_id}: invalid arguments")
    for arg in args:
        require(isinstance(arg, str) and len(arg) <= 256
                and all(ord(ch) >= 32 and ord(ch) != 127 for ch in arg), f"{team_id}: invalid argument")
        for _, name, spec, convert in Formatter().parse(arg):
            require(name is None or (name in FIELDS and not spec and convert is None),
                    f"{team_id}: unsupported argument placeholder")
    return {**team, "args": args, "launcher": launcher,
            "libraries": team.get("libraries", []), "executables": team.get("executables", []),
            "workdir": team.get("workdir", ".")}


def load_catalog(path):
    raw = read_json(path)
    require(isinstance(raw, dict) and raw.keys() == {"schema", "teams"}
            and type(raw["schema"]) is int and raw["schema"] == 1
            and isinstance(raw["teams"], dict), "Invalid catalog schema")
    return {key: validate_team(key, val) for key, val in raw["teams"].items()}
