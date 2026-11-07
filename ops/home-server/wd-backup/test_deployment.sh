#!/usr/bin/env bash
# Disposable container only. Verify initial install and injected rollback.
set -euo pipefail
test -f /.dockerenv
mkdir -p /tmp/mockbin /srv/home-storage/household/backups /opt/home-server-monitoring/venv/bin
chmod 755 /srv/home-storage/household/backups
ln -s /usr/local/bin/python3 /opt/home-server-monitoring/venv/bin/python
printf 'def load_healthchecks_heartbeat_url(): pass\ndef send_healthchecks_heartbeat(*a): pass\n' > /opt/home-server-monitoring/home_server_monitor.py
cat > /tmp/mockbin/findmnt <<'SH'
#!/bin/sh
case "$*" in *'-o TARGET'*) echo /srv/home-storage;; *'-o UUID'*) echo 237acf70-f474-4a5e-af5e-da1e7bf9fed6;; esac
SH
cat > /tmp/mockbin/systemctl <<'SH'
#!/bin/sh
exit 0
SH
cat > /tmp/mockbin/systemd-analyze <<'SH'
#!/bin/sh
[ "${VERIFY_FAIL:-0}" != 1 ]
SH
chmod +x /tmp/mockbin/*
export PATH="/tmp/mockbin:$PATH"
if VERIFY_FAIL=1 bash /test/prepare-deployment.sh /test; then echo 'injected failure accepted' >&2; exit 1; fi
test ! -e /opt/home-server-wd-backup
test ! -e /etc/systemd/system/home-server-wd-backup.service
test "$(stat -c %a /srv/home-storage/household/backups)" = 755
bash /test/prepare-deployment.sh /test
test -x /opt/home-server-wd-backup/backup.sh
test -f /etc/systemd/system/home-server-wd-backup-monitor.timer
test "$(stat -c %a /srv/home-storage/household/backups)" = 700
if bash /test/prepare-deployment.sh /test; then echo 'existing deployment accepted' >&2; exit 1; fi
echo 'deployment and rollback checks passed'
