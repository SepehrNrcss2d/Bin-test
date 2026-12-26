"""Check the nine ready-to-use releases and the Docker transport without starting agents."""
from pathlib import Path
from contextlib import ExitStack
import socket
import subprocess
import time
from tempfile import TemporaryDirectory

from bintest.archives import cache_archive, inspect_team, unpack
from bintest.config import ROOT, load_catalog
from bintest.isolation import container_prefix, player_network
from bintest.launch_players import TEAM_INTERVAL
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
        if test -f data/deep/helios_golie_origin; then
            # Verify the same open mode as the model loader. Do not write to the file.
            exec 3<>data/deep/helios_golie_origin
            test -s data/deep/helios_golie_origin
            exec 3>&-
        fi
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
    # No soccer binaries or server are used here. Use an ephemeral UDP echo socket.
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind((network[1], 0))
        port = sock.getsockname()[1]
        sock.settimeout(12)
        demo = scratch / "probe"
        demo.mkdir()
        stub = demo / "start"
        stub.write_text('#!/bin/bash\nset -eu\ntest "$2" = .\ntest "$PWD" = /home\n'
                        'test "$ip" = "$1" && test "$num" = "$3" || exit 1\n'
                        'test "$pp:$cp:$run_path" = "6000:6002:."\n'
                        f'exec 3<>"/dev/udp/$1/{port}"\necho "$3" >&3\n'
                        # Bash read consumes one byte at a time, and UDP discards the rest.
                        'read -r -t 4 -N 1 reply <&3\ntest "$reply" = Y\necho ack >&3\nexec sleep 65\n')
        stub.chmod(0o755)
        spec = dict(launcher="robocup_player", args=[], libraries=[], executables=[],
                    workdir=".", start="start")
        match = dict(id="stub", name_left="stub1", name_right="stub2", archive_left="none", archive_right="none")
        try:
            with ExitStack() as stack:
                starts, addresses, groups = [], set(), []
                begin = time.monotonic()
                for side in ("left", "right"):
                    if side == "right":
                        time.sleep(max(0, begin + TEAM_INTERVAL - time.monotonic()))
                    group = team_launch(demo, spec, match, side, (6000, 6001, 6002), scratch,
                                        scratch / "state", 1, network)
                    groups.append(stack.enter_context(group))
                    for n in range(1, 13):
                        payload, addr = sock.recvfrom(1024)
                        assert int(payload) == n and all(p.poll() is None for p in groups)
                        starts.append(time.monotonic())
                        addresses.add(addr[0])
                        sock.sendto(b"Y", addr)
                        response = sock.recvfrom(1024)
                        assert response == (b"ack\n", addr), (side, n, response)
                assert len(addresses) == 24
                print("UDP stub: 24 independent slots with replies, first-to-last seconds",
                      round(starts[-1] - starts[0], 2))
        except Exception:
            for path in scratch.glob("*.stderr.log"):
                print(path.name, path.read_text()[-1500:])
            raise


if __name__ == "__main__":
    with TemporaryDirectory() as work, player_network() as network:
        check_archives(Path(work), network)
        check_transport(Path(work), network)
