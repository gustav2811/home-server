#!/usr/bin/env bash
set -euo pipefail
test -f /.dockerenv
mkdir -p /tmp/mockbin /opt/home-server-wd-backup
cp /old/backup.sh /old/monitor.py /opt/home-server-wd-backup/
cat > /tmp/mockbin/systemctl <<'SH'
#!/bin/sh
case "$1" in is-active|is-enabled) exit 1;; *) exit 0;; esac
SH
chmod +x /tmp/mockbin/systemctl
export PATH="/tmp/mockbin:$PATH"
bash /test/update-status-bridge.sh /test
cmp /test/backup.sh /opt/home-server-wd-backup/backup.sh
cmp /test/monitor.py /opt/home-server-wd-backup/monitor.py
test -n "$(find /var/lib -maxdepth 1 -name 'home-server-wd-backup-release.*' -type d -print -quit)"
echo 'status bridge upgrade checks passed'
