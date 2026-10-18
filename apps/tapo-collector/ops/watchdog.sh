#!/usr/bin/env bash
set -euo pipefail
# Install as root:root 0750. Docker administration belongs to the host admin.
# Health checks MUST report only a wedged internal loop, never WAN/device errors.
[[ ! -e /etc/home-collector/maintenance ]] || exit 0
cd /opt/home-collector
container=$(docker compose --env-file release.env ps -q collector)
[[ -n "$container" ]] || exit 0
health=$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$container")
[[ "$health" == unhealthy ]] || exit 0
mkdir -p /run/home-collector
exec 9>/run/home-collector/watchdog.lock
flock -n 9 || exit 0
now=$(date +%s)
state=/run/home-collector/restarts
previous=()
if [[ -f "$state" ]]; then
  while read -r timestamp; do
    if [[ "$timestamp" =~ ^[0-9]+$ ]] && (( now - timestamp < 3600 )); then previous+=("$timestamp"); fi
  done < "$state"
fi
if (( ${#previous[@]} >= 3 )); then
  logger -p daemon.err 'home-collector restart limit reached; operator action required'
  exit 1
fi
printf '%s\n' "${previous[@]}" "$now" | sed '/^$/d' > "$state"
docker compose --env-file release.env restart collector
