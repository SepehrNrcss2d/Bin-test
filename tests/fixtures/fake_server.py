#!/usr/bin/env python3
"""Protocol and recording fixture. No simulation, AI or football physics."""
import json
import socket
import sys
import time
from pathlib import Path

params = dict(a.split("=", 1) for a in sys.argv[1:])
assert params["server::auto_mode"] == "true"
assert params["server::synch_mode"] == "false"
assert params["server::kick_off_wait"] == params["server::game_over_wait"] == "100"
assert params["server::connect_wait"] == "5000"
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
print("rcssserver-19.0.0\nSimulator Random Seed: 9876", flush=True)


def players():
    return " ".join(
        f"(({side} {n}) 0 {hex((9 if n == 1 else 1) if i < len(names) else 0)} {i*10} {n-1} 0 0 0 0)"
        for i, side in enumerate("lr") for n in range(1, 12)
    )


def emit(cycle, mode):
    n = (names + ["null", "null"])[:2]
    packet = f"(show {cycle} (pm {mode}) (tm {' '.join(n)} 0 0) ((b) 0 0 0 0) {players()})"
    data.sendto(packet.encode()+b"\0", readiness)


deadline = time.monotonic() + 10
while len(names) < 2:
    assert time.monotonic() < deadline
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
    if readiness:
        emit(0, 1)

time.sleep(0.1)
emit(1, 3)
emit(rules, 1)
emit(rules+1, 3)
end = rules*2
with (folder / "match.rcg").open("w") as rcg, (folder / "match.rcl").open("w") as rcl:
    rcg.write("ULG6\n")
    ref = json.loads(Path(__file__).with_name("rc26-reference.json").read_text())
    ref["player_param"]["random_seed"] = int(params.get("player::random_seed", 9876))
    for k, values in ref.items():
        rcg.write(f"({k} " + "".join(f"({n} {v})" for n, v in values.items()) + ")\n")
    rcg.write("(player_type (id 0)(player_size 0.3)(kickable_margin 0.7))\n")
    rcg.write(f"(playmode 1 play_on)\n(team 1 {' '.join(names)} 0 0)\n")
    roster = players()
    for name in names:
        for i in range(1, 12):
            goalie = " (goalie)" if i == 1 else ""
            rcl.write(f"0,{i}\tRecv {name}_{i}: (init {name} (version 19){goalie})\n")
    rcl.write(f"0,99\t(referee kick_off_l)\n1,0\tRecv {names[0]}_1: (kick 50 0)\n")
    for cycle in range(1, end + 1):
        if cycle == rules:
            rcl.write(f"{rules},0\t(referee half_time)\n{rules},99\t(referee kick_off_r)\n")
            continue
        if cycle == rules+1:
            rcl.write(f"{cycle},0\t(referee yellow_card_r_1)\n{cycle},0\t(referee foul_charge_r)\n")
        if cycle % 80 == 1:
            for name in names:
                for i in range(1, 12):
                    rcl.write(f"{cycle},0\tRecv {name}_{i}: (turn 0)\n")
        if cycle == end:
            rcg.write(f"(playmode {end} time_over)\n")
        rcg.write(f"(show {cycle} ((b) 0.25 0 0 0) {roster})\n")
    rcg.write(f"(team {end} {' '.join(names)} 1 0)\n")
    rcl.write(f"{end-1},0\t(referee goal_l_1)\n{end},0\t(referee time_up)\n{end},0\t(referee time_over)\n")
emit(end, 2)
time.sleep(0.2)
try:
    unexpected, _ = data.recvfrom(1024)
except BlockingIOError:
    pass
else:
    raise AssertionError(f"Unexpected manual control packet {unexpected}")
