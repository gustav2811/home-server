#!/usr/bin/env bash
set -euo pipefail

repo_root=$(git rev-parse --show-toplevel)
test_dir="$repo_root/ops/home-server/monitoring/tests"

python3 -m unittest discover -s "$test_dir" -v
bash "$test_dir/test-isolation.sh"
