#!/usr/bin/env bash
# DRAFT ONLY: the real backup and recovery test, deployment review, and
# external alert delivery verification are pending. Do not schedule yet.
set -Eeuo pipefail
umask 077

readonly mount=/srv/home-storage
readonly uuid=237acf70-f474-4a5e-af5e-da1e7bf9fed6
readonly dest="$mount/household/backups"
readonly ha=/var/backups/homeassistant
readonly collector=/var/lib/home-collector
exec 9>/run/lock/home-server-wd-backup.lock
flock -n 9 || { echo 'WD backup already running' >&2; exit 1; }
status_dir=/var/lib/home-server-wd-backup
install -d -o root -g root -m 0755 "$status_dir"
write_status() {
  local tmp
  tmp=$(mktemp "$status_dir/.status.XXXXXXXX")
  printf '%s\n' "$1" > "$tmp"
  chmod 0644 "$tmp"
  mv -f -- "$tmp" "$status_dir/status"
}
write_status running

guard() {
  [[ "$(findmnt -n -o TARGET -M "$mount" | wc -l)" -eq 1 ]] || {
    echo 'WD mount missing or obscured by another mount' >&2; return 1;
  }
  [[ "$(findmnt -n -o UUID -M "$mount")" == "$uuid" ]] || {
    echo 'WD missing or unexpected filesystem' >&2; return 1;
  }
  [[ "$(findmnt -n -o OPTIONS -M "$mount")" == rw,* ]] || {
    echo 'WD is not writable' >&2; return 1;
  }
  [[ -d "$dest" && ! -L "$dest" && "$(stat -c '%u:%a' "$dest")" == 0:700 ]] || {
    echo 'Backup destination is not a root-owned directory' >&2; return 1;
  }
}

guard
source /etc/home-collector/backup.env
[[ "${AGE_RECIPIENT:-}" =~ ^age1[0-9a-z]+$ ]] || { echo 'Invalid age recipient' >&2; exit 1; }
[[ "$(systemctl show homeassistant-backup.service -p Result --value)" == success ]] || {
  echo 'Latest Home Assistant backup job failed' >&2; exit 1;
}
latest=$(find "$ha" -maxdepth 1 -type f -name 'homeassistant-*.tar.gz.age' -mmin -1560 -printf '%T@ %p\n' | sort -nr | head -1 | cut -d' ' -f2-)
[[ -n "$latest" && -s "$latest" ]] || { echo 'No recent encrypted Home Assistant backup' >&2; exit 1; }
ha_start=$(systemctl show homeassistant-backup.service -p ExecMainStartTimestamp --value)
ha_start_epoch=$(date -d "$ha_start" +%s)
[[ "$(TZ=Africa/Johannesburg date -d "@$ha_start_epoch" +%F)" == "$(TZ=Africa/Johannesburg date +%F)" ]] || {
  echo 'No successful Home Assistant backup started today' >&2; exit 1;
}
[[ "$(stat -c %Y "$latest")" -ge "$ha_start_epoch" ]] || {
  echo 'Home Assistant archive predates latest backup job' >&2; exit 1;
}
free_bytes=$(df -B1 --output=avail "$mount" | tail -1 | tr -d ' ')
ha_bytes=$(stat -c %s "$latest")
db_bytes=$(stat -c %s "$collector/collector.sqlite3")
needed=$((2147483648 + ha_bytes + 2 * db_bytes))
[[ "$free_bytes" =~ ^[0-9]+$ && "$free_bytes" -ge "$needed" ]] || {
  echo 'Insufficient WD free space for backup and headroom' >&2; exit 1;
}

work=$(mktemp -d "$collector/wd-backup.XXXXXXXX")
ha_tmp= collector_tmp=
cleanup() {
  rc=$?
  rm -f -- "$work/collector.sqlite3"
  rmdir -- "$work" || true
  if guard >/dev/null 2>&1; then
    [[ -z "$ha_tmp" ]] || rm -f -- "$ha_tmp"
    [[ -z "$collector_tmp" ]] || rm -f -- "$collector_tmp"
  fi
  exit "$rc"
}
trap cleanup EXIT
chown 10001:10001 "$work"
chmod 0700 "$work"

guard
install -d -o root -g root -m 0700 "$dest/homeassistant" "$dest/collector"
for d in "$dest/homeassistant" "$dest/collector"; do
  [[ ! -L "$d" && "$(stat -c %u "$d")" == 0 ]] || exit 1
done
stamp=$(date -u +%Y%m%dT%H%M%SZ)
ha_tmp=$(mktemp "$dest/homeassistant/.backup.XXXXXXXX")
cp -- "$latest" "$ha_tmp"
cmp -- "$latest" "$ha_tmp"
guard
ha_final="$dest/homeassistant/$(basename "$latest")"
if [[ -e "$ha_final" ]]; then
  cmp -- "$latest" "$ha_final"
  rm -f -- "$ha_tmp"
else
  mv --no-clobber -- "$ha_tmp" "$ha_final"
fi
ha_tmp=
(cd "$dest/homeassistant" && sha256sum -- "$(basename "$ha_final")" > "$(basename "$ha_final").sha256")
(cd "$dest/homeassistant" && sha256sum --check -- "$(basename "$ha_final").sha256")

docker compose -f /opt/home-collector/compose.yaml --env-file /opt/home-collector/release.env exec -T collector \
  python /opt/ops/backup.py backup /data/collector.sqlite3 "/data/$(basename "$work")/collector.sqlite3"
guard
collector_tmp=$(mktemp "$dest/collector/.backup.XXXXXXXX")
tar -C "$work" -cf - collector.sqlite3 -C /etc home-collector -C /opt/home-collector release.env \
  | age -r "$AGE_RECIPIENT" -o "$collector_tmp"
[[ -s "$collector_tmp" ]] || exit 1
guard
collector_final="$dest/collector/home-collector-${stamp}.tar.age"
[[ ! -e "$collector_final" ]] || { echo 'Backup already exists' >&2; exit 1; }
mv --no-clobber -- "$collector_tmp" "$collector_final"
collector_tmp=
(cd "$dest/collector" && sha256sum -- "$(basename "$collector_final")" > "$(basename "$collector_final").sha256")
(cd "$dest/collector" && sha256sum --check -- "$(basename "$collector_final").sha256")
# Prune only after both new recovery points were successfully created and checked.
# The private, root-owned directories prevent unprivileged path substitution.
for kind in homeassistant collector; do
  guard
  plan_file=$(mktemp /run/home-server-wd-retention.XXXXXXXX)
  if ! python3 /opt/home-server-wd-backup/retention.py "$dest/$kind" "$kind" > "$plan_file"; then
    rm -f -- "$plan_file"
    echo "Could not calculate $kind retention" >&2
    exit 1
  fi
  while IFS= read -r -d '' obsolete; do
    guard
    [[ "$obsolete" == "$dest/$kind/"* && -f "$obsolete" && ! -L "$obsolete" ]] || exit 1
    rm -f -- "$obsolete"
  done < "$plan_file"
  rm -f -- "$plan_file"
done
write_status success
echo "WD encrypted backup complete: $(basename "$ha_final"), $(basename "$collector_final")"
