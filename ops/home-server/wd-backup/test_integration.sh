#!/usr/bin/env bash
# Run only inside a disposable container with /test mounted read-only.
set -euo pipefail
test -f /.dockerenv
mkdir -p /tmp/mockbin /srv/home-storage/household/backups /var/backups/homeassistant \
  /var/lib/home-collector /etc/home-collector /opt/home-collector /opt/home-server-wd-backup
chmod 700 /srv/home-storage/household/backups
cp /test/retention.py /opt/home-server-wd-backup/retention.py
printf 'AGE_RECIPIENT=age1test\n' > /etc/home-collector/backup.env
printf 'dummy release\n' > /opt/home-collector/release.env
printf 'live database placeholder\n' > /var/lib/home-collector/collector.sqlite3
printf 'encrypted HA placeholder\n' > "/var/backups/homeassistant/homeassistant-$(date -u +%Y%m%dT%H%M%SZ).tar.gz.age"
cat > /tmp/mockbin/findmnt <<'SH'
#!/bin/sh
case "$*" in
  *'-o TARGET'*) [ "${MOUNT_MISSING:-0}" = 1 ] || [ -f /tmp/simulated-wd-loss ] || echo /srv/home-storage;;
  *'-o UUID'*) echo 237acf70-f474-4a5e-af5e-da1e7bf9fed6;;
  *'-o OPTIONS'*) echo rw,noatime;;
esac
SH
cat > /tmp/mockbin/systemctl <<'SH'
#!/bin/sh
case "$*" in
  *ExecMainStartTimestamp*) if [ "${HA_STALE:-0}" = 1 ]; then date -u -d '1 minute' '+%Y-%m-%d %H:%M:%S UTC'; else date -u -d '1 minute ago' '+%Y-%m-%d %H:%M:%S UTC'; fi;;
  *) [ "${HA_FAILED:-0}" = 1 ] && echo failed || echo success;;
esac
SH
cat > /tmp/mockbin/df <<'SH'
#!/bin/sh
printf 'Avail\n'
[ "${DISK_FULL:-0}" = 1 ] && echo 1000 || echo 1099511627776
SH
cat > /tmp/mockbin/docker <<'SH'
#!/bin/sh
[ "${SNAPSHOT_FAIL:-0}" = 1 ] && exit 1
for arg do target=$arg; done
case "$target" in /data/wd-backup.*/collector.sqlite3) :;; *) exit 2;; esac
printf 'consistent snapshot placeholder\n' > "/var/lib/home-collector/${target#/data/}"
SH
cat > /tmp/mockbin/age <<'SH'
#!/bin/sh
[ "${AGE_FAIL:-0}" = 1 ] && exit 1
while [ "$1" != -o ]; do shift; done
cat > "$2"
SH
cat > /tmp/mockbin/cmp <<'SH'
#!/bin/sh
[ "${COPY_MISMATCH:-0}" = 1 ] && exit 1
[ "${LOSS_AFTER_COPY:-0}" = 1 ] && touch /tmp/simulated-wd-loss
exec /usr/bin/cmp "$@"
SH
chmod +x /tmp/mockbin/*
export PATH="/tmp/mockbin:$PATH"
if MOUNT_MISSING=1 bash /test/backup.sh; then echo 'missing mount accepted' >&2; exit 1; fi
test "$(cat /var/lib/home-server-wd-backup/status)" = running
if HA_FAILED=1 bash /test/backup.sh; then echo 'failed HA accepted' >&2; exit 1; fi
if HA_STALE=1 bash /test/backup.sh; then echo 'stale HA archive accepted' >&2; exit 1; fi
if DISK_FULL=1 bash /test/backup.sh; then echo 'full disk accepted' >&2; exit 1; fi
if COPY_MISMATCH=1 bash /test/backup.sh; then echo 'copy mismatch accepted' >&2; exit 1; fi
if LOSS_AFTER_COPY=1 bash /test/backup.sh; then echo 'drive loss accepted' >&2; exit 1; fi
test -z "$(find /srv/home-storage/household/backups/homeassistant -name '*.age' -print -quit)"
rm -f /tmp/simulated-wd-loss
find /srv/home-storage/household/backups/homeassistant -name '.backup.*' -type f -delete
if SNAPSHOT_FAIL=1 bash /test/backup.sh; then echo 'snapshot failure accepted' >&2; exit 1; fi
if AGE_FAIL=1 bash /test/backup.sh; then echo 'encryption failure accepted' >&2; exit 1; fi
for kind in collector homeassistant; do
  dir="/srv/home-storage/household/backups/$kind"
  for day in $(seq -w 1 16); do
    if [ "$kind" = collector ]; then name="home-collector-202610${day}T060000Z.tar.age"; else name="homeassistant-202610${day}T060000Z.tar.gz.age"; fi
    printf 'old fixture\n' > "$dir/$name"
    (cd "$dir" && sha256sum "$name" > "$name.sha256")
  done
  printf 'keep me\n' > "$dir/unrelated.txt"
done
bash /test/backup.sh
test "$(cat /var/lib/home-server-wd-backup/status)" = success
test "$(find /srv/home-storage/household/backups/homeassistant -name '*.age' | wc -l)" -eq 14
test "$(find /srv/home-storage/household/backups/homeassistant -name '*.sha256' | wc -l)" -eq 14
test "$(find /srv/home-storage/household/backups/collector -name '*.tar.age' | wc -l)" -eq 14
test "$(find /srv/home-storage/household/backups/collector -name '*.sha256' | wc -l)" -eq 14
test -f /srv/home-storage/household/backups/collector/unrelated.txt
test -f /srv/home-storage/household/backups/homeassistant/unrelated.txt
test -z "$(find /srv/home-storage/household/backups -name '.backup.*' -print -quit)"
echo 'WD backup integration checks passed'
