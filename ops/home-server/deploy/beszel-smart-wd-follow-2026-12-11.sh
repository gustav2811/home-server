#!/usr/bin/env bash
# Let the WD SMART collector follow the USB drive when it moves from sda to sdb.
# Run as root on the server from a staged copy of ops/home-server/monitoring:
#   sudo bash beszel-smart-wd-follow-2026-12-11.sh <stage-dir>
set -euo pipefail
stage=${1:?provide the staged monitoring directory}
test "$(id -u)" = 0
py=/opt/home-server-monitoring/beszel_smart_snapshot.py
unit=/etc/systemd/system/home-server-beszel-smart-wd.service
# Refuse if the live files drifted from what this change was written against.
test "$(sha256sum "$py" | cut -d' ' -f1)" = 4e9735973ad9681cd3c4bb1299fe6c2f0651c40ae784b1b170bc91f4615b8557
test "$(sha256sum "$unit" | cut -d' ' -f1)" = 51d339ab8c1fe1154da871de2ef7bb56bacdfe1fc08687bcb756ca4aa44100b0
(cd "$stage" && grep -E ' (beszel_smart_snapshot\.py|home-server-beszel-smart-wd\.service)$' beszel-smart-sha256sums.txt \
  | sed "s#  home-server-beszel-smart-wd.service#  systemd/home-server-beszel-smart-wd.service#" | sha256sum -c -)
backup=/var/backups/beszel-smart-wd-2026-12-11
install -d -m 0700 "$backup"
cp -a "$py" "$unit" "$backup/"
rollback() {
  status=$?
  if (( status != 0 )); then
    echo 'Deploy failed; restoring the previous collector' >&2
    cp -a "$backup/beszel_smart_snapshot.py" "$py"
    cp -a "$backup/home-server-beszel-smart-wd.service" "$unit"
    systemctl daemon-reload || true
  fi
  exit "$status"
}
trap rollback EXIT
install -o root -g root -m 0644 "$stage/beszel_smart_snapshot.py" "$py"
install -o root -g root -m 0644 "$stage/systemd/home-server-beszel-smart-wd.service" "$unit"
systemctl daemon-reload
systemd-analyze verify "$unit"
systemctl reset-failed home-server-beszel-smart-wd.service || true
systemctl start home-server-beszel-smart-wd.service
# A fresh snapshot, or the drive is asleep (the collector then leaves the old one alone).
f=/var/lib/home-server-monitoring/beszel-smart/wd.json
if [ -f "$f" ] && [ $(( $(date +%s) - $(stat -c %Y "$f") )) -lt 60 ]; then
  echo 'WD SMART snapshot is fresh'
else
  journalctl -u home-server-beszel-smart-wd.service -n 3 --no-pager | grep -q 'standby' \
    && echo 'WD is asleep; the next awake run will write a snapshot' \
    || { echo 'No fresh WD snapshot'; exit 1; }
fi
trap - EXIT
echo "Done; backup in $backup"
