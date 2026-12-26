"""Check the nine ready-to-use releases and the Docker transport without starting agents."""
from pathlib import Path
import socket
import subprocess
import time
from tempfile import TemporaryDirectory

from bintest.archives import cache_archive, inspect_team, unpack
from bintest.config import ROOT, load_catalog
from bintest.isolation import container_prefix, player_network
from bintest.runner import team_launch


def check_archives(scratch, network):
    for key, spec in load_catalog(ROOT / "teams/catalog.json").items():
        if spec["launcher"] != "robocup_player":
            continue
        path = cache_archive(ROOT, spec, scratch / "downloads")
        package = scratch / key
        unpack(path, package)
        cwd, launcher, libs = inspect_team(package, spec)
        executables = [str((package / p).relative_to(cwd)) for p in spec["executables"]]
        check = """set -eu
        test -x ./start
        head -1 ./start | grep -Eq '^#!/bin/(ba)?sh$'
        "$(head -1 ./start | cut -c3-)" -n ./start
        for p in "$@"; do
            test -x "$p"
            details=$(ldd "$p" 2>&1) || { echo "$details"; exit 1; }
            if echo "$details" | grep -q 'not found'; then echo "$details"; exit 1; fi
        done
        """
        assert launcher == cwd / "start"
        subprocess.run([*container_prefix(network, cwd, libs), "sh", "-c", check, "check",
                        *executables], check=True, timeout=30)
        print(f"{key}: verified SHA, paths, shell, ELF dependencies in player image", flush=True)


def check_transport(scratch, network):
    # No soccer binaries or server are used here. Echo each slot to an ephemeral UDP sink.
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind((network[1], 0))
        port = sock.getsockname()[1]
        sock.settimeout(12)
        demo = scratch / "probe"
        demo.mkdir()
        stub = demo / "start"
        stub.write_text('#!/bin/bash\nset -eu\ntest "$2" = .\ntest "$PWD" = /home\n'
                        f'echo "$3" > "/dev/udp/$1/{port}"\nexec sleep 65\n')
        stub.chmod(0o755)
        spec = dict(launcher="robocup_player", args=[], libraries=[], executables=[],
                    workdir=".", start="start")
        match = dict(id="stub", name_left="stub", archive_right="none")
        try:
            with team_launch(demo, spec, match, "left", (6000, 6001, 6002), scratch,
                             scratch / "state", 1, network) as proc:
                starts, addresses = [], set()
                for n in range(1, 13):
                    payload, addr = sock.recvfrom(1024)
                    assert int(payload) == n and proc.poll() is None
                    starts.append(time.monotonic())
                    addresses.add(addr[0])
                assert len(addresses) == 12
                print("UDP stub: 12 independent slots, first-to-last seconds", round(starts[-1]-starts[0], 2))
        except Exception:
            print((scratch / "left.stderr.log").read_text()[-1500:])
            raise


if __name__ == "__main__":
    with TemporaryDirectory() as work, player_network() as network:
        check_archives(Path(work), network)
        check_transport(Path(work), network)
