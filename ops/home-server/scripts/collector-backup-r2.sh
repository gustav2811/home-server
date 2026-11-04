#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

: "${R2_REMOTE:?R2_REMOTE is required}"
: "${AGE_RECIPIENT:?AGE_RECIPIENT is required}"

case "$AGE_RECIPIENT" in
  age1*REPLACE*|age1REPLACE*) echo "Replace the example age recipient" >&2; exit 1 ;;
  age1*) ;;
  *) echo "Invalid age recipient" >&2; exit 1 ;;
esac

cd /opt/home-collector

work=$(mktemp -d /var/lib/home-collector/backup.XXXXXXXX)
cleanup() { rm -rf -- "$work"; }
trap cleanup EXIT

mark_failed() {
  docker compose --env-file release.env exec -T collector python -c '
import sqlite3, datetime
db = sqlite3.connect("/data/collector.sqlite3")
now = datetime.datetime.now(datetime.timezone.utc).isoformat()
db.execute(
    "INSERT INTO diagnostics(key,value,updated_at) VALUES(?,?,?) "
    "ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
    ("offdevice_backup_error", "backup_failed", now)
)
db.commit()
db.close()
' >/dev/null 2>&1 || true
}
trap mark_failed ERR

# Allow the unprivileged container to write its snapshot.
chown 10001:10001 "$work"
chmod 0700 "$work"

echo "Creating consistent SQLite snapshot..."

docker compose --env-file release.env exec -T collector \
  python /opt/ops/backup.py backup \
  /data/collector.sqlite3 \
  "/data/$(basename "$work")/collector.sqlite3"

echo "Encrypting SQLite and configuration..."

tar -C "$work" -cf - collector.sqlite3 \
  -C /etc home-collector \
  -C /opt/home-collector release.env \
  | age -r "$AGE_RECIPIENT" -o "$work/backup.tar.age"

stamp=$(date -u +%Y%m%dT%H%M%SZ)
name="home-collector-${stamp}.tar.age"
remote="${R2_REMOTE%/}/$name"

echo "Uploading encrypted archive to R2..."

rclone copyto --immutable "$work/backup.tar.age" "$remote"

echo "Downloading independent copy for verification..."

rclone copyto "$remote" "$work/verified.tar.age"
cmp "$work/backup.tar.age" "$work/verified.tar.age"

echo "Recording successful backup..."

docker compose --env-file release.env exec -T collector python - <<'PY'
import sqlite3
import datetime

db = sqlite3.connect("/data/collector.sqlite3")
now = datetime.datetime.now(datetime.timezone.utc).isoformat()

db.execute(
    "INSERT INTO diagnostics(key,value,updated_at) VALUES(?,?,?) "
    "ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
    ("offdevice_backup", "verified", now)
)
db.execute(
    "DELETE FROM diagnostics WHERE key='offdevice_backup_error'"
)
db.commit()
db.close()
PY

trap - ERR
echo "Encrypted R2 backup uploaded and byte-verified: $name"
