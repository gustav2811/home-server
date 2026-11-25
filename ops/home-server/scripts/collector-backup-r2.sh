#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

source /usr/local/lib/home-server/r2-budget.sh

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

trap r2_budget_mark_collector_failed ERR

# Allow the unprivileged container to write its snapshot.
chown 10001:10001 "$work"
chmod 0700 "$work"

echo "Creating consistent SQLite snapshot..."

docker compose --env-file release.env exec -T collector \
  python /opt/ops/backup.py backup \
  /data/collector.sqlite3 \
  "/data/$(basename "$work")/collector.sqlite3"

echo "Compacting the offline snapshot..."
python3 - "$work/collector.sqlite3" <<'SNAPSHOT'
import sqlite3
import sys
from contextlib import closing

with closing(sqlite3.connect(sys.argv[1])) as db:
    db.execute("VACUUM")
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise RuntimeError("Compacted collector snapshot failed integrity check")
SNAPSHOT

echo "Compressing and encrypting SQLite and configuration..."

tar -C "$work" -cf - collector.sqlite3 \
  -C /etc home-collector \
  -C /opt/home-collector release.env \
  | gzip -1 | age -r "$AGE_RECIPIENT" -o "$work/backup.tar.gz.age"

stamp=$(date -u +%Y%m%dT%H%M%SZ)
name="home-collector-${stamp}.tar.gz.age"
remote="${R2_REMOTE%/}/$name"

echo "Uploading encrypted archive to R2..."

r2_budget_guarded_copyto "$work/backup.tar.gz.age" "$remote" --immutable

echo "Downloading independent copy for verification..."

rclone copyto "$remote" "$work/verified.tar.gz.age"
cmp "$work/backup.tar.gz.age" "$work/verified.tar.gz.age"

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

# A local retention failure is distinct from an already verified R2 backup.
if [[ -n "${COLLECTOR_DELIVERED_RETENTION_DAYS:-}" ]]; then
  echo "Retiring delivered data covered by the verified snapshot..."
  setpriv --reuid 10001 --regid 10001 --clear-groups \
    python3 /usr/local/lib/home-server/collector-retire-delivered.py \
    /var/lib/home-collector/collector.sqlite3 "$work/collector.sqlite3" \
    --days "$COLLECTOR_DELIVERED_RETENTION_DAYS"
fi
