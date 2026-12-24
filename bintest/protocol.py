from __future__ import annotations

import re
import socket
import time
from contextlib import ExitStack
from dataclasses import dataclass

from .config import ConfigError


FLOAT = r"[-+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][-+]?[0-9]+)?"
PLAYER = re.compile(r"\(\(([lr]) (\d+)\) (-?\d+) (0x[0-9a-fA-F]+|0)(?=[ )])")
POSITIONS = re.compile(rf"\(\(([lr]) (\d+)\) (-?\d+) (0x[0-9a-fA-F]+|0) ({FLOAT}) ({FLOAT}) ")
BALL = re.compile(rf"\(b ({FLOAT}) ({FLOAT}) ")
MONITOR = re.compile(r"^\(show (\d+) \(pm (\d+)\) \(tm ([^ ()]+) ([^ ()]+) \d+ \d+")
RED = 0x80000
DISCARD = 0x100
LOST = 0x200
BEFORE_KICK_OFF = 1
TIME_OVER = 2


def connected(state):
    return state != 0 and not state & (DISCARD | LOST | RED)


@dataclass
class MonitorFrame:
    cycle: int
    mode: int
    names: tuple[str, str]
    roster: dict


def monitor_frame(message):
    row = MONITOR.match(message)
    if row:
        cycle, mode, left, right = row.groups()
        players = {(side, int(number)): int(state, 16)
                   for side, number, _, state in PLAYER.findall(message)}
        return MonitorFrame(int(cycle), int(mode), (left, right), players)
    return None


def choose_ports(official=False):
    """Use competition ports for official launchers, otherwise find an available block."""
    import random

    candidates = [6000] if official else (random.randrange(18000, 54000) for _ in range(50))
    for base in candidates:
        with ExitStack() as stack:
            try:
                for port in range(base, base+3):
                    probe = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
                    probe.bind(("127.0.0.1", port))
            except OSError:
                continue
            return base, base+1, base+2
    raise ConfigError("Required competition ports 6000–6002 are busy" if official
                      else "Unable to allocate three UDP ports")


class Monitor:
    """Read v3 frames and send only lifecycle commands to the local server."""
    def __init__(self, port):
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.socket.bind(("127.0.0.1", 0))
        self.base = ("127.0.0.1", port)
        self.peer = None
        self.last_init = float("-inf")

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.socket.close()

    def frame(self):
        now = time.monotonic()
        if self.peer is None and now - self.last_init >= 1:
            self.socket.sendto(b"(dispinit version 3)\0", self.base)
            self.last_init = now
        self.socket.settimeout(0.20)
        try:
            payload, addr = self.socket.recvfrom(65535)
        except TimeoutError:
            return None
        if addr[0] != self.base[0] or (self.peer and addr != self.peer):
            return None
        value = payload.rstrip(b"\0").decode("ascii", "replace")
        if value.startswith(("(server_param ", "(player_param ", "(player_type ", "(show ")):
            self.peer = addr
            return monitor_frame(value)
        return None

    def kickoff(self):
        if self.peer is None:
            raise ConfigError("Monitor is not connected")
        self.socket.sendto(b"(dispstart)\0", self.peer)
