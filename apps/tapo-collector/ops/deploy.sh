#!/usr/bin/env bash
set -euo pipefail
[[ ${1:-} =~ ^ghcr.io/[a-zA-Z0-9_./-]+@sha256:[0-9a-f]{64}$ ]] || { echo 'Usage: deploy.sh ghcr.io/owner/image@sha256:<64 hex>' >&2; exit 2; }
cd /opt/home-collector
[[ -f /etc/home-collector/maintenance ]] || { echo 'Create maintenance marker before upgrade; disable watchdog first' >&2; exit 1; }
[[ -f release.env ]] || { echo 'Provision release.env using operator runbook first' >&2; exit 1; }
# The root-owned systemd unit loads /etc/home-collector/backup.env itself.
# Verify this invocation's unit result before replacing the running release.
./ops/verified-backup.sh
cp --no-clobber release.env "release-$(date -u +%Y%m%dT%H%M%SZ).env"
image=$1
sed "s|^COLLECTOR_IMAGE=.*|COLLECTOR_IMAGE=$image|" release.env > release.env.next
chmod 600 release.env.next
docker compose --env-file release.env.next config -q
docker compose --env-file release.env.next pull collector
mv release.env.next release.env
docker compose --env-file release.env up -d --wait --wait-timeout 120
# This confirms liveness only; operator verifies per-device progress and commit.
docker compose --env-file release.env exec -T collector collector status --json
