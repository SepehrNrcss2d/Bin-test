from __future__ import annotations

import os
import shutil
import stat
import struct
import subprocess
import tarfile
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile
from urllib.parse import quote

from .config import ConfigError, REPO, relative_path, require, sha256_file


MAX_ARCHIVE = 512 * 1024**2
MAX_EXPANDED = 2 * 1024**3
MAX_MEMBERS = 18000


def contained(root, relative):
    root = Path(root).resolve()
    path = (root / relative).resolve(strict=True)
    require(path.is_relative_to(root), f"Path leaves the team directory: {relative}")
    return path


def cache_archive(root, team, cache):
    given = team["archive"]
    cache = Path(cache)
    cache.mkdir(parents=True, exist_ok=True)
    suffix = given.get("asset") or Path(given["path"]).name
    path = cache / f'{team["sha256"]}-{suffix}'
    if path.exists():
        require(path.stat().st_size <= MAX_ARCHIVE and sha256_file(path) == team["sha256"],
                "Cached package hash mismatch")
        return path
    if "path" in given:
        original = contained(root, relative_path(given["path"]))
        require(original.is_file() and original.stat().st_size <= MAX_ARCHIVE,
                "Invalid package size or file type")
        require(sha256_file(original) == team["sha256"], "Repository package hash mismatch")
        return original
    url = f'https://github.com/{REPO}/releases/download/{quote(given["tag"])}/{quote(given["asset"])}'
    with NamedTemporaryFile(dir=cache, prefix="package-", delete=False) as tmp:
        staged = Path(tmp.name)
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "Bin-test/1"})
            with urllib.request.urlopen(request, timeout=30) as response:
                total = 0
                while data := response.read(1024**2):
                    total += len(data)
                    require(total <= MAX_ARCHIVE, "Release package exceeds 512 MiB")
                    tmp.write(data)
            tmp.close()
            require(sha256_file(staged) == team["sha256"], "Release package hash mismatch")
            staged.replace(path)
        finally:
            staged.unlink(missing_ok=True)
    return path


def member_name(raw):
    while raw.startswith("./"):
        raw = raw[2:]
    if raw in ("", "."):
        return PurePosixPath(".")
    return relative_path(raw.rstrip("/"))


def link_target(path, raw):
    require(raw and not raw.startswith("/") and "\\" not in raw
            and all(ord(ch) >= 32 and ord(ch) != 127 for ch in raw) and len(raw) <= 4096,
            f"Invalid symlink target for {path}")
    parts = list(path.parent.parts)
    for part in raw.split("/"):
        if part == "..":
            require(parts, f"Symlink leaves package: {path}")
            parts.pop()
        elif part not in ("", "."):
            parts.append(part)
    return PurePosixPath(*parts)


def archive_members(archive):
    if isinstance(archive, zipfile.ZipFile):
        for info in archive.infolist():
            mode = info.external_attr >> 16
            is_link = stat.S_ISLNK(mode)
            require(info.is_dir() or stat.S_IFMT(mode) in (0, stat.S_IFREG, stat.S_IFLNK),
                    f"Unsupported ZIP member: {info.filename}")
            if is_link:
                require(info.file_size <= 4096, "Oversized symlink target")
            kind = "link" if is_link else "dir" if info.is_dir() else "file"
            yield info, info.filename, kind, info.file_size, mode
    else:
        for info in archive:
            require(info.isfile() or info.isdir() or info.issym() or info.islnk(),
                    f"Unsupported TAR member: {info.name}")
            kind = ("dir" if info.isdir() else "link" if info.issym()
                    else "hardlink" if info.islnk() else "file")
            yield info, info.name, kind, info.size, info.mode


def unpack(path, dest):
    """Extract files before links, allowing only links to contained archive members."""
    dest = Path(dest).resolve()
    require(not dest.exists(), "Use a fresh extraction directory")
    is_zip = str(path).lower().endswith(".zip")
    archive = zipfile.ZipFile(path) if is_zip else tarfile.open(path, "r:*")
    seen, links = {}, {}
    total = 0
    dest.mkdir(parents=True)
    try:
        with archive:
            for index, (info, raw, kind, size, mode) in enumerate(archive_members(archive), 1):
                require(index <= MAX_MEMBERS, "Too many archive members")
                total += size
                require(total <= MAX_EXPANDED, "Package exceeds 2 GiB after extraction")
                rel = member_name(raw)
                require(rel.parts or kind == "dir", "Invalid archive root member")
                require(rel not in seen or seen[rel] == kind == "dir", f"Duplicate archive entry {raw!r}")
                seen[rel] = kind
                target = dest / rel
                if kind == "dir":
                    target.mkdir(parents=True, exist_ok=True)
                elif kind in ("link", "hardlink"):
                    raw_target = archive.read(info).decode("utf-8") if is_zip else info.linkname
                    links[rel] = (kind, raw_target)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    stream = archive.open(info) if is_zip else archive.extractfile(info)
                    with stream, target.open("xb") as file:
                        shutil.copyfileobj(stream, file, length=1024**2)
                    target.chmod(0o755 if mode & 0o111 else 0o644)
        for rel, (kind, raw_target) in links.items():
            require(not (dest / rel).exists(), f"Archive puts files under a link: {rel}")
            (dest / rel).parent.mkdir(parents=True, exist_ok=True)
            if kind == "hardlink":
                source = member_name(raw_target)
                require(seen.get(source) == "file", f"Invalid hard link {rel}")
                os.link(dest / source, dest / rel)
            else:
                link_target(rel, raw_target)
                (dest / rel).symlink_to(raw_target)
        for rel in links:
            try:
                contained(dest, rel)
            except (OSError, RuntimeError) as error:
                raise ConfigError(f"Broken or cyclic link {rel}") from error
    except Exception:
        shutil.rmtree(dest)
        raise


def inspect_executable(path, libraries):
    with open(path, "rb") as stream:
        header = stream.read(20)
    if header.startswith(b"\x7fELF"):
        require(len(header) == 20 and header[4:6] == b"\x02\x01"
                and struct.unpack_from("<H", header, 18)[0] == 62,
                f"{path.name} must be Linux x86-64 ELF")
        require(os.access(path, os.X_OK), f"Missing executable mode: {path.name}")
        process = subprocess.run(["ldd", str(path)], text=True, capture_output=True, timeout=10,
                                 env={"PATH": os.defpath, "LC_ALL": "C",
                                      "LD_LIBRARY_PATH": os.pathsep.join(map(str, libraries))})
        diagnostics = process.stdout + process.stderr
        require("not found" not in diagnostics and
                (process.returncode == 0 or "not a dynamic executable" in diagnostics
                 or "statically linked" in diagnostics),
                f"{path.name} has unresolved dependencies\n{diagnostics[:1400]}")
    else:
        require(header.startswith(b"#!") and os.access(path, os.X_OK),
                f"{path.name} must be a runnable ELF file or script")


def inspect_team(root, team):
    cwd = contained(root, team["workdir"])
    launch = contained(root, team["start"])
    require(cwd.is_dir() and launch.is_file(), "Invalid launcher or working directory")
    libraries = [contained(root, name) for name in team["libraries"]]
    require(all(p.is_dir() for p in libraries), "Library paths must be directories")
    targets = team["executables"] + ([team["start"]] if team["launcher"] == "exec" else [])
    for name in dict.fromkeys(targets):
        executable = contained(root, name)
        require(executable.is_file(), f"Executable is missing: {name}")
        inspect_executable(executable, libraries)
    return cwd, launch, libraries
