"""Run an unmodified RoboCup tournament entrypoint for players 1–11 and coach 12."""
from __future__ import annotations

import subprocess
import sys
import time


def launch(entrypoint):
    children = {}
    try:
        for index in range(1, 13):
            children[index] = subprocess.Popen(
                ["bash", entrypoint, "127.0.0.1", ".", str(index)],
                stdin=subprocess.DEVNULL,
            )
            time.sleep(1.0 if index == 1 else 0.1)
        while children:
            for index, child in list(children.items()):
                code = child.poll()
                if code is None:
                    continue
                del children[index]
                if code:
                    print(f"Official entrypoint {index} exited with status {code}", file=sys.stderr)
                    return 1
            if children:
                time.sleep(0.10)
    finally:
        for child in children.values():
            if child.poll() is None:
                child.terminate()
    return 0


if __name__ == "__main__":
    sys.exit(launch(sys.argv[1]))
