"""Supervise the 12 foreground start commands used by SS2DTR."""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path


CLIENT_INTERVAL = 2.0
TEAM_INTERVAL = 12 * CLIENT_INTERVAL + 1.0


def launch(command, exits):
    children = {}
    try:
        for index in range(1, 13):
            children[index] = subprocess.Popen([*command, str(index)], stdin=subprocess.DEVNULL,
                                               env={**os.environ, "num": str(index)})
            if index < 12:
                time.sleep(CLIENT_INTERVAL)
                if children[index].poll() is not None:
                    print(f"Client {index} stopped during registration", file=sys.stderr, flush=True)
                    return 1
        while children:
            for index, child in list(children.items()):
                code = child.poll()
                if code is not None:
                    print(f"Official client {index} exited with status {code}", file=sys.stderr, flush=True)
                    # The monitor can distinguish a dismissal from a crash.
                    # Keep the remaining players alive after a red card.
                    exits.mkdir(exist_ok=True)
                    (exits / str(index)).touch()
                    del children[index]
            time.sleep(0.20)
    finally:
        for child in children.values():
            if child.poll() is None:
                child.terminate()


if __name__ == "__main__":
    sys.exit(launch(sys.argv[2:], Path(sys.argv[1])))
