#!/usr/bin/env bash
set -euo pipefail

src=$(realpath -- "$1")
out=$(realpath -m -- "$2")
root=$(cd -- "$(dirname -- "$0")/.." && pwd)
profile=${3:-"$root/server/regulation.json"}
revision=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["commit"])' "$profile")
test "$(git -C "$src" rev-parse HEAD)" = "$revision"
test -z "$(git -C "$src" status --porcelain --untracked-files=normal)"

mkdir -p -- "$out"
cmake -S "$src" -B "$out/build" -G Ninja \
  -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_POLICY_VERSION_MINIMUM=3.5 \
  -DCMAKE_INSTALL_LIBDIR=lib \
  -DCMAKE_INSTALL_PREFIX="$out/rcssserver" \
  -DCMAKE_INSTALL_RPATH='$ORIGIN/../lib'
cmake --build "$out/build" --parallel 3
cmake --install "$out/build"
test -x "$out/rcssserver/bin/rcssserver"
dependencies=$(ldd "$out/rcssserver/bin/rcssserver")
printf '%s\n' "$dependencies"
if [[ "$dependencies" == *'not found'* ]]; then
  exit 1
fi
printf '%s\n' "Upstream https://github.com/rcsoccersim/rcssserver/tree/$revision" \
  >"$out/rcssserver/SOURCE.txt"
install -m 644 "$src/COPYING.LESSER" "$out/rcssserver/COPYING.LESSER"
tar -C "$out" -czf "$out/rcssserver-linux-x86_64.tar.gz" rcssserver
