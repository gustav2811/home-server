#!/bin/bash
# Runs every test file in its own process, JOBS (default 4) at a time. Usage: ./run-tests.sh [FOLDER...]
# CLEAN_AUDIO_MODELS=/path runs the tests that need real speech models; they skip without it.
# The Jellyfin tests need a Docker daemon and skip without one.
set -uo pipefail
cd "$(dirname "$0")"
export PYTHON="${PYTHON:-python3}"
areas=("$@")
[ $# -gt 0 ] || areas=(contract pipeline files jellyfin eval tests)
run_one() {
  log=$(mktemp)
  if "$PYTHON" -m unittest "$1" > "$log" 2>&1; then
    printf 'ok      %-32s %s\n' "$1" "$(grep -E '^(Ran|OK)' "$log" | tr '\n' ' ')"
    rm -f "$log"
  else
    { echo "FAILED  $1"; cat "$log"; } | flock . cat
    rm -f "$log"
    return 1
  fi
}
export -f run_one
for area in "${areas[@]}"; do
  compgen -G "$area/test_*.py" || echo "no tests in $area" >&2
done | xargs -r -P "${JOBS:-4}" -I{} bash -c 'run_one "$1"' _ {}
