#!/usr/bin/env bash
set -euo pipefail

base_ref=${BASE_REF:-origin/master}
git rev-parse --verify "${base_ref}^{commit}" >/dev/null
base_commit=$(git merge-base "$base_ref" HEAD)

protected_paths=(
  ops/home-server/homeassistant
  apps/tapo-collector/compose.yaml
  apps/tapo-collector/ops/diagnostics.py
  ops/home-server/tailscale-serve.md
  ops/home-server/nftables/homeassistant.nft
  ops/home-server/systemd
)

if ! git diff --quiet "$base_commit" -- "${protected_paths[@]}"; then
  git diff -- "$base_commit" -- "${protected_paths[@]}"
  echo "Protected Home Assistant, collector, or Tailscale configuration changed." >&2
  exit 1
fi

echo "Home Assistant, collector, and recorded Tailscale configuration match $base_commit."
