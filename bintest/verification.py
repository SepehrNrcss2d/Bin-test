"""Cross-check the actual server logs, not just the intended command line."""
from __future__ import annotations

import re
from collections import Counter

from .config import ROOT, read_json, require
from .protocol import FLOAT, GOALIE, connected
from .rules import periods


REFERENCE = ROOT / "server/rc26-reference.json"
NUMBER = re.compile(rf"\((\w+) ({FLOAT})\)")
CLIENT = re.compile(r"^(\d+)(?:,(\d+))?\s+Recv ([^ ()]+)_(\d+|Coach): (.*)")
GOAL = re.compile(r"goal_([lr])_(\d+)")
DISMISSAL = re.compile(r"red_card_([lr])_(\d+)")


class LogAudit:
    def __init__(self, match, rules, sync, coaches, physics_seed=None, *, simple=False):
        self.rules = rules
        self.names = (match["name_left"], match["name_right"])
        self.coaches = set(coaches)
        self.seed = match["seed"]
        self.physics_seed = physics_seed
        self.expected = read_json(REFERENCE)
        # In a very short simple test the referee can finish both halves
        # without the ball entering play. Registration is still mandatory.
        self.allow_no_play_on = (simple and
                                 periods(rules).normal_half <= self.expected["server_param"]["drop_ball_time"])
        self.expected["server_param"].update(
            synch_mode=int(sync), nr_extra_halfs=rules["nr_extra_halfs"],
            penalty_shoot_outs=int(rules["penalty_shoot_outs"]),
        )
        if simple:
            keys = ("connect_wait", "kick_off_wait", "game_over_wait", "synch_offset")
            self.expected["server_param"].update({key: rules["timing"][key] for key in keys},
                                                 half_time=rules["half_time"])
        self.parameters = {}
        self.last = 0
        self.gaps = set()
        self.registered = {}
        self.goalies = set()
        self.last_recv = {}
        self.max_silence = 0
        self.dismissed = {}
        self.ref = []
        self.goals = [0, 0]
        self.kicks = Counter()

    def header(self, name, line):
        require(name not in self.parameters, f"Duplicate {name} in RCG")
        actual = {k: float(v) for k, v in NUMBER.findall(line)}
        for key, value in self.expected[name].items():
            require(actual.get(key) == value,
                    f"RCG setting mismatch: {name}.{key}={actual.get(key)}, expected {value}")
        self.parameters[name] = actual

    def frame(self, cycle, players):
        # Logger omits PM_BeforeKickOff; a period boundary can therefore be absent.
        if cycle > self.last + 1:
            require(cycle == self.last + 2, f"Missing RCG cycles after {self.last}")
            self.gaps.add(self.last + 1)
        if not self.last:
            require(cycle == 1, "Missing first RCG cycle")
            for side in "lr":
                states = [players.get((side, n), 0) for n in range(1, 12)]
                require(all(connected(s) for s in states), "Incomplete starting eleven")
                require(sum(bool(s & GOALIE) for s in states) == 1, "Missing or duplicate goalkeeper")
        self.last = cycle

    def client(self, line):
        row = CLIENT.match(line)
        if not row or row[3] not in self.names:
            return
        cycle, name, number, command = int(row[1]), row[3], row[4], row[5]
        key = name, number
        if command.startswith("(init "):
            require(not cycle and key not in self.registered, f"Unexpected registration: {key}")
            self.registered[key] = int(row[2] or 0)
            if "(goalie)" in command:
                self.goalies.add(key)
        elif cycle and number != "Coach":
            self.max_silence = max(self.max_silence, cycle - self.last_recv.get(key, 0) - 1)
            self.last_recv[key] = cycle

    def referee(self, cycle, event):
        if event == "time_up_without_a_team":
            require(False, "Referee reported an absent team")
        if card := DISMISSAL.fullmatch(event):
            self.dismissed[self.names[card[1] == "r"], card[2]] = cycle
        if goal := GOAL.fullmatch(event):
            index = int(goal[1] == "r")
            self.goals[index] += 1
            require(self.goals[index] == int(goal[2]), "Missing or duplicate referee goal")
        if event.startswith(("penalty_score_", "penalty_miss_")):
            self.kicks[event] += 1
        self.ref.append((cycle, event))

    def finish(self, score, scores):
        require(self.parameters.keys() == self.expected.keys(), "Missing RCG parameters")
        seed = self.parameters["player_param"].get("random_seed")
        desired = self.seed if self.seed is not None else self.physics_seed
        require(seed is not None and seed >= 0 and seed.is_integer()
                and (desired is None or seed == desired), "Unexpected player seed in RCG")
        end = score["end_cycle"]
        timeline = periods(self.rules)
        starts = set(timeline.starts[1:] if score["extra_time_played"] else [timeline.normal_half])
        require(self.last == scores[-1][0] == end and self.gaps <= starts,
                "Incomplete RCG cycle coverage")
        for index, start in enumerate(timeline.starts if score["extra_time_played"] else timeline.starts[:2]):
            mode = "kick_off_" + ("r" if index % 2 else "l")
            require((start, mode) in self.ref, f"Missing {mode} at period start {start}")
        require((end, "time_over") in self.ref, "Missing time_over in referee log")
        if not score["penalties_played"]:
            expected_end = timeline.timed_end if score["extra_time_played"] else timeline.normal_end
            require(expected_end <= end <= expected_end + 1, "Unexpected end cycle before shootout")
            require((end, "time_up") in self.ref, "Missing time_up in referee log")
        require(tuple(self.goals) == scores[-1][2], "Goals disagree with referee")
        kicks = tuple(self.kicks[f"penalty_{kind}_{side}"] for side in "lr" for kind in ("score", "miss"))
        require(kicks == scores[-1][3], "Penalty scoreboard disagrees with referee")
        if score["penalties_played"]:
            require(any(e.startswith(("penalty_winner_", "penalty_draw")) for _, e in self.ref),
                    "Missing shootout verdict")
        for name in self.names:
            if name in self.coaches:
                require((name, "Coach") in self.registered, f"Missing online coach: {name}")
                require((name, "1") in self.goalies, f"Expected goalkeeper #1 for {name}")
            for n in range(1, 12):
                key = name, str(n)
                require(key in self.registered, f"Missing player registration: {key}")
                last = self.last_recv.get(key, 0)
                until = self.dismissed.get(key, end)
                self.max_silence = max(self.max_silence, until - last - 1)
                require(last or until <= 1, f"No live messages from player: {key}")
        # A local health guard, not a rule of the competition. A connected
        # UDP socket alone does not establish that the agent kept running.
        require(self.max_silence < 100, f"Player silent for {self.max_silence} cycles")
        return {
            "player_seed": int(seed), "verified_parameters": sum(map(len, self.expected.values())),
            "max_silent_cycles": self.max_silence,
            "coach_count": sum(key[1] == "Coach" for key in self.registered),
            "registered_players": sum(key[1] != "Coach" for key in self.registered),
            "synch_mode": bool(self.parameters["server_param"]["synch_mode"]),
            "auto_mode": bool(self.parameters["server_param"]["auto_mode"]),
        }
