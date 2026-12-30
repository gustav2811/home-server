#!/bin/bash
# Runs every test, one process per folder. Usage: ./run-tests.sh [FOLDER...]
# CLEAN_AUDIO_MODELS=/path runs the tests that need real speech models; they skip without it.
# The Jellyfin tests need a Docker daemon and skip without one.
set -uo pipefail
cd "$(dirname "$0")"
python="${PYTHON:-python3}"
areas=("$@")
[ $# -gt 0 ] || areas=(contract pipeline files jellyfin eval tests)
logs=$(mktemp -d)
trap 'rm -rf "$logs"' EXIT
pids=() names=()
for area in "${areas[@]}"; do
  compgen -G "$area/test_*.py" > /dev/null || { echo "$area: no tests"; continue; }
  "$python" -m unittest discover -s "$area" -t . -p 'test_*.py' > "$logs/$area" 2>&1 &
  pids+=($!) names+=("$area")
done
failed=0
for i in "${!pids[@]}"; do
  if wait "${pids[$i]}"; then
    echo "${names[$i]}: ok  $(tail -n 3 "$logs/${names[$i]}" | tr '\n' ' ')"
  else
    failed=1
    echo "${names[$i]}: FAILED"
    cat "$logs/${names[$i]}"
  fi
done
exit "$failed"
