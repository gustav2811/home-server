#!/usr/bin/env bash
set -euo pipefail
record_failure() {
  cd /opt/home-collector 2>/dev/null || return 0
  docker compose --env-file release.env exec -T collector python -c 'import sqlite3,datetime; c=sqlite3.connect("/data/collector.sqlite3"); t=datetime.datetime.now(datetime.timezone.utc).isoformat(); c.execute("insert into diagnostics(key,value,updated_at) values(?,?,?) on conflict(key) do update set value=excluded.value,updated_at=excluded.updated_at",("offdevice_backup_error","backup_failed",t)); c.commit()' >/dev/null 2>&1 || true
}
trap record_failure ERR
fail_backup() { record_failure; logger -p daemon.err "$1"; exit 1; }
# Requires age and a mounted separate user-controlled filesystem. Never configure
# a directory on the same SSD as the protected data as the backup destination.
: "${BACKUP_DESTINATION:?Set a mounted off-device directory}"
: "${AGE_RECIPIENT:?Set an age public recipient; keep its private key elsewhere}"
mountpoint -q "$BACKUP_DESTINATION" || fail_backup 'home-collector backup destination unavailable'
source_dir=/var/lib/home-collector
[[ "$(stat -c %d "$source_dir")" != "$(stat -c %d "$BACKUP_DESTINATION")" ]] || fail_backup 'Backup destination must use a different filesystem'
umask 077
work=$(mktemp -d /var/lib/home-collector/backup.XXXXXX)
chown 10001:10001 "$work"
trap 'rm -f "$work/collector.sqlite3" "$work/backup.tar.age"; rmdir "$work"' EXIT
cd /opt/home-collector
docker compose --env-file release.env exec -T collector python /opt/ops/backup.py backup /data/collector.sqlite3 "/data/$(basename "$work")/collector.sqlite3"
# Encrypt configuration and release metadata as well as the consistent spool.
tar -C "$work" -cf - collector.sqlite3 -C /etc home-collector -C /opt/home-collector release.env | age -r "$AGE_RECIPIENT" -o "$work/backup.tar.age"
stamp=$(date -u +%Y%m%dT%H%M%SZ)
target="$BACKUP_DESTINATION/home-collector-$stamp.tar.age"
cp --no-clobber "$work/backup.tar.age" "$target"
sync "$target"
cmp -s "$work/backup.tar.age" "$target"
# Verified durable copy; record no filesystem paths or secret material in status.
docker compose --env-file release.env exec -T collector python -c 'import sqlite3,datetime; c=sqlite3.connect("/data/collector.sqlite3"); t=datetime.datetime.now(datetime.timezone.utc).isoformat(); c.execute("insert into diagnostics(key,value,updated_at) values(?,?,?) on conflict(key) do update set value=excluded.value,updated_at=excluded.updated_at",("offdevice_backup", "verified",t)); c.execute("delete from diagnostics where key=?",("offdevice_backup_error",)); c.commit()'
if [[ -f /etc/home-collector/restore-qualified ]]; then
  python3 /opt/home-collector/retention.py "$BACKUP_DESTINATION" --apply
fi
echo 'Encrypted off-device backup verified. Keep seven daily and four weekly copies; restore-test before deleting older copies.'
