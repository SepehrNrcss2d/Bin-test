#!/usr/bin/env python3
"""Emit a few protocol and log records. No simulation, AI, or football physics."""
import os
import signal
import socket
import sys
import time
from pathlib import Path

params = dict(a.split("=", 1) for a in sys.argv[1:])
assert params["server::auto_mode"] == "false"
assert params["server::nr_normal_halfs"] == "2"
assert params["server::nr_extra_halfs"] == "0"
assert params["server::penalty_shoot_outs"] == "false"
folder = Path(params["server::game_log_dir"])
rules = int(params["server::half_time"]) * 1000 // int(params["server::simulator_step"])
main = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
main.bind(("127.0.0.1", int(params["server::port"])))
main.settimeout(0.03)
data = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
data.bind(("127.0.0.1", 0))
data.setblocking(False)
readiness = None
names = []
stage = 0
cycle = 0
finish = False
print("rcssserver-19.0.0\nSimulator Random Seed: 9876", flush=True)


def stop(*unused):
    global finish
    finish = True


signal.signal(signal.SIGTERM, stop)
deadline = time.monotonic() + 12
rcg = (folder / "match.rcg").open("w")
rcl = (folder / "match.rcl").open("w")
rcg.write("ULG6\n(server_param (ball_size 0.085))\n"
          "(player_type (id 0)(player_size 0.3)(kickable_margin 0.7))\n")


def players():
    return " ".join(
        f"(({side} {n}) 0 {hex(1 if i < len(names) else 0)} {i*10} {n-1} 0 0 0 0)"
        for i, side in enumerate("lr") for n in range(1, 12)
    )


while not finish and time.monotonic() < deadline:
    try:
        msg, who = main.recvfrom(1024)
        if msg == b"(dispinit version 3)\0":
            readiness = who
        elif msg.startswith(b"JOIN "):
            name = msg.decode().split()[1]
            if name not in names:
                names.append(name)
    except TimeoutError:
        pass
    try:
        msg, who = data.recvfrom(1024)
    except BlockingIOError:
        msg, who = b"", None
    if who == readiness and msg == b"(dispstart)\0":
        assert len(names) == 2
        if stage == 0:
            cycle = 1
            rcl.write(f"1,0\tRecv {names[0]}_1: (kick 50 0)\n")
            rcg.write(f"(playmode 1 play_on)\n(team 1 {' '.join(names)} 0 0)\n"
                      f"(show 1 (b 0.25 0 0 0) {players()})\n")
            stage = 1
        elif stage == 2:
            cycle = 2*rules
            rcl.write(f"{rules+1},0\t(referee yellow_card_r_1)\n")
            rcl.write(f"{rules+1},0\t(referee foul_charge_r)\n")
            rcg.write(f"(playmode {rules+1} play_on)\n(show {rules+1} (b 0.2 0 0 0) {players()})\n"
                      f"(playmode {cycle} time_over)\n(show {cycle} (b 0 0 0 0) {players()})\n"
                      f"(team {cycle} {' '.join(names)} 1 0)\n")
            stage = 3
    if readiness:
        n = (names + ["null", "null"])[:2]
        mode = (1, 3, 1, 2)[stage]
        packet = f"(show {cycle} (pm {mode}) (tm {' '.join(n)} 0 0) (b 0 0 0 0) {players()})"
        data.sendto(packet.encode()+b"\0", readiness)
    if stage == 1:
        cycle = rules
        rcl.write(f"{rules},0\t(referee half_time)\n")
        stage = 2
rcg.close()
rcl.close()
sys.exit(0 if stage == 3 else 1)
