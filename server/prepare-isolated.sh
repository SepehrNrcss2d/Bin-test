#!/usr/bin/env bash
# The source is checked out at the pinned revision in a credential-free job.
set -euo pipefail
sudo apt-get update
sudo apt-get install -y --no-install-recommends build-essential cmake ninja-build bison flex libfl-dev libboost-system-dev zlib1g-dev
server/build.sh vendor/rcssserver "$RUNNER_TEMP/build"
python3 -m tools.verify_rc26 --server "$RUNNER_TEMP/build/rcssserver/bin/rcssserver"
