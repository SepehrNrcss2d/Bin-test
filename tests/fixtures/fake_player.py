#!/usr/bin/env python3
"""Registers a fixture label and writes a mock persistent counter."""
import argparse
import os
import socket
import time
from pathlib import Path

args = argparse.ArgumentParser()
args.add_argument("--host")
args.add_argument("--port", type=int)
args.add_argument("--name")
opts = args.parse_args()
state = Path(os.environ["BINTEST_STATE_DIR"])
counter = state / "attempts"
count = int(counter.read_text()) + 1 if counter.exists() else 1
counter.write_text(str(count))
print(f"local memory count {count}", flush=True)
if Path("fail-on-first").exists() and os.environ["TD_MATCH_ID"].endswith("-a1"):
    raise SystemExit(14)
with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
    sock.sendto(f"JOIN {opts.name}".encode(), (opts.host, opts.port))
time.sleep(30)
