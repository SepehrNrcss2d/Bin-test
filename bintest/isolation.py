"""One private bridge per trial and one unprivileged container per official client."""
from __future__ import annotations

import ipaddress
import subprocess
import uuid
from contextlib import contextmanager

from .config import ConfigError, require


IMAGE = "bintest-player:rc26"


def docker(*args):
    proc = subprocess.run(["docker", *args], text=True, capture_output=True, timeout=30)
    if proc.returncode:
        raise ConfigError(f"Docker {args[0]} failed: {proc.stderr.strip()[:500]}")
    return proc.stdout.strip()


@contextmanager
def player_network():
    name = "bintest-" + uuid.uuid4().hex
    image = docker("image", "inspect", "--format", "{{.Id}}", IMAGE)
    docker("network", "create", "--internal", name)
    try:
        # The host server listens on the bridge gateway as well as loopback.
        gateway = docker("network", "inspect", "--format", "{{(index .IPAM.Config 0).Gateway}}", name)
        yield name, str(ipaddress.IPv4Address(gateway)), image
    finally:
        remaining = docker("ps", "-aq", "--filter", f"label=bintest.trial={name}").split()
        if remaining:
            docker("rm", "-f", *remaining)
        docker("network", "rm", name)


def container_prefix(network, cwd, libraries):
    name, gateway, image = network
    require(all(p.is_relative_to(cwd) for p in libraries),
            "Container libraries must be in the team working directory")
    dirs = ":".join("/home/" + str(p.relative_to(cwd)) for p in libraries)
    return ["docker", "run", "--rm", "--pull=never", "--network", name,
            "--label", f"bintest.trial={name}", "--user", "1000:1000",
            "--security-opt=no-new-privileges", "--workdir", "/home",
            "--mount", f"type=bind,src={cwd},dst=/bintest-release,readonly",
            "-e", "ip=" + gateway, "-e", "num",
            "-e", "RCSS_PORT=6000", "-e", "RCSS_COACH_PORT=6002",
            "-e", "LD_LIBRARY_PATH=" + dirs, image,
            # Some official players use std::fstream with in|out even for
            # loading model weights. Each container owns its working copy.
            "sh", "-ec", 'cp -a --no-preserve=ownership /bintest-release/. /home/; exec "$@"', "bintest"]
