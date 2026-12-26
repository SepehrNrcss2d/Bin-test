"""Supervise the 12 foreground start commands used by SS2DTR."""
from __future__ import annotations

import subprocess
import sys
import time


CLIENT_INTERVAL = 2.0
TEAM_INTERVAL = 12 * CLIENT_INTERVAL + 1.0


def launch(command):
    children = {}
    try:
        for index in range(1, 13):
            children[index] = subprocess.Popen([*command, str(index)], stdin=subprocess.DEVNULL)
            if index < 12:
                time.sleep(CLIENT_INTERVAL)
        while children:
            for index, child in list(children.items()):
                code = child.poll()
                if code is not None:
                    print(f"Official client {index} exited with status {code}", file=sys.stderr, flush=True)
                    # All nine official scripts run their client in the foreground.
                    # Even a clean early exit must be visible to the monitor.
                    return code or 1
            time.sleep(0.20)
    finally:
        for child in children.values():
            if child.poll() is None:
                child.terminate()


if __name__ == "__main__":
    sys.exit(launch(sys.argv[1:]))
