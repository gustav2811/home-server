#!/usr/bin/env bash
set -euo pipefail

target=/var/lib/home-collector/time-sync-status.json
sync_state=unsynchronized

if [[ "$(/usr/bin/timedatectl show --property=NTPSynchronized --value 2>/dev/null || true)" == yes ]]; then
  sync_state=synchronized
fi

checked_at=$(/usr/bin/date -u +%Y-%m-%dT%H:%M:%SZ)
tmp=$(/usr/bin/mktemp /var/lib/home-collector/time-sync-status.json.XXXXXX)

trap '/usr/bin/rm -f "$tmp"' EXIT

/usr/bin/printf '{"status":"%s","checked_at":"%s"}\n' \
  "$sync_state" "$checked_at" > "$tmp"

/usr/bin/chown root:10001 "$tmp"
/usr/bin/chmod 0640 "$tmp"
/usr/bin/mv -f "$tmp" "$target"

trap - EXIT
