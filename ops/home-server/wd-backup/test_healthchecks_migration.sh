#!/usr/bin/env bash
set -euo pipefail
test -f /.dockerenv
mkdir -p /tmp/mockbin /opt/home-server-wd-backup /etc/home-server-monitoring /var/lib/home-server-wd-backup
cp /old/monitor.py /opt/home-server-wd-backup/monitor.py
cp /old/monitor.service /etc/systemd/system/home-server-wd-backup-monitor.service
printf 'https://hc-ping.com/wd-test\n' > /etc/home-server-monitoring/healthchecks-wd-backup-url
printf 'https://hc-ping.com/host-test\n' > /etc/home-server-monitoring/healthchecks-heartbeat-url
chmod 600 /etc/home-server-monitoring/healthchecks-wd-backup-url
printf 'success\n' > /var/lib/home-server-wd-backup/status
cat > /tmp/mockbin/systemctl <<'SH'
#!/bin/sh
if [ "${FAIL_VERIFY:-0}" = 1 ] && [ "$1" = start ] && [ "$2" = home-server-wd-backup-monitor.service ]; then exit 1; fi
exit 0
SH
cat > /tmp/mockbin/systemd-analyze <<'SH'
#!/bin/sh
exit 0
SH
chmod +x /tmp/mockbin/*
export PATH="/tmp/mockbin:$PATH"
if FAIL_VERIFY=1 bash /test/migrate-healthchecks.sh /test; then echo 'injected migration failure accepted' >&2; exit 1; fi
cmp /old/monitor.py /opt/home-server-wd-backup/monitor.py
cmp /old/monitor.service /etc/systemd/system/home-server-wd-backup-monitor.service
bash /test/migrate-healthchecks.sh /test
cmp /test/monitor.py /opt/home-server-wd-backup/monitor.py
cmp /test/home-server-wd-backup-monitor.service /etc/systemd/system/home-server-wd-backup-monitor.service
echo 'Healthchecks migration and rollback checks passed'
