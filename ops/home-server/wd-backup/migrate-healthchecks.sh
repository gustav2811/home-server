#!/usr/bin/env bash
# Replace only the WD freshness monitor; preserve the backup and host heartbeat.
set -Eeuo pipefail
umask 077
[[ $(id -u) == 0 ]]
stage=${1:?reviewed staging directory required}
target=/opt/home-server-wd-backup
unit=/etc/systemd/system/home-server-wd-backup-monitor.service
credential=/etc/home-server-monitoring/healthchecks-wd-backup-url
heartbeat=/etc/home-server-monitoring/healthchecks-heartbeat-url
[[ "$(sha256sum "$stage/SHA256SUMS" | cut -d' ' -f1)" == 37c329605c146ce29b689eb6f248d2a0374b8e1e1011dcb4e72261cd31b58ba1 ]]
(cd "$stage" && sha256sum --check SHA256SUMS)
[[ "$(sha256sum "$target/monitor.py" | cut -d' ' -f1)" == bffa3cd613d1f32da923a3550f497af74a41b1db947fe7a80750433c01e4b02a ]]
[[ "$(sha256sum "$unit" | cut -d' ' -f1)" == ce3655b4f0e1d9388360856af14ec5d4ba9a102432cb6c7fc460335b3a8f36e0 ]]
[[ -f "$credential" && ! -L "$credential" && -s "$credential" && $(stat -c '%u:%a' "$credential") == 0:600 ]]
if python3 - "$credential" "$heartbeat" <<'PY'
from pathlib import Path
import sys
first = Path(sys.argv[1]).read_text().strip().rstrip("/")
second = Path(sys.argv[2]).read_text().strip().rstrip("/")
raise SystemExit(0 if first == second else 1)
PY
then echo 'WD check must differ from host heartbeat' >&2; exit 1; fi
[[ "$(cat /var/lib/home-server-wd-backup/status)" == success ]] || { echo 'WD backup status is not successful' >&2; exit 1; }
systemctl is-enabled --quiet home-server-wd-backup-monitor.timer
systemctl is-active --quiet home-server-wd-backup-monitor.timer
release=$(mktemp -d /var/lib/home-server-wd-healthchecks-release.XXXXXXXX)
cp -p "$target/monitor.py" "$release/monitor.py"
cp -p "$unit" "$release/monitor.service"
changed=0
rollback() {
  result=$?
  if (( result != 0 && changed )); then
    install -o root -g root -m 0644 "$release/monitor.py" "$target/monitor.py"
    install -o root -g root -m 0644 "$release/monitor.service" "$unit"
    systemctl daemon-reload || true
    systemctl start home-server-wd-backup-monitor.timer || true
  fi
  exit "$result"
}
trap rollback EXIT
systemctl stop home-server-wd-backup-monitor.timer
changed=1
install -o root -g root -m 0644 "$stage/monitor.py" "$target/monitor.py"
install -o root -g root -m 0644 "$stage/home-server-wd-backup-monitor.service" "$unit"
systemctl daemon-reload
systemd-analyze verify "$unit"
systemctl start home-server-wd-backup-monitor.service
systemctl start home-server-wd-backup-monitor.timer
trap - EXIT
echo "WD monitoring migrated; previous files saved in $release"
