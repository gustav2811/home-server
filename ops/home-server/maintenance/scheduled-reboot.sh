#!/usr/bin/env bash
# Unattended single-shot reboot that still obeys every maintenance gate.
# Opens a C2 window, records the boot ID for the post-boot verification, then
# runs reboot-if-required.sh --reboot, which skips (and aborts the window) on
# any failed gate. Start it with: systemd-run --on-calendar='<time>' ... 
set -euo pipefail
umask 077
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
state=/var/lib/home-server-scheduled-reboot
install -d -m 0700 "$state"
systemctl start home-server-maintenance-start.service
cat /proc/sys/kernel/random/boot_id > "$state/previous-boot-id"
if ! /usr/bin/bash /opt/home-server-maintenance/reboot-if-required.sh --reboot; then
  rm -f "$state/previous-boot-id"
  # A skipped run leaves the window marked aborted, which blocks the next attempt and
  # raises a maintenance alert. Close it through the normal gates when health is clean.
  systemctl start home-server-maintenance-complete.service || true
  echo "scheduled reboot skipped by gate; see journal" >&2
  exit 1
fi
