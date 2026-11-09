#!/usr/bin/env bash
# Run only after the operator checks in the Section D runbook.
set -euo pipefail
umask 077
export PATH=/usr/sbin:/usr/bin:/sbin:/bin

if (( EUID != 0 )) || (( $# != 1 )) || [[ "$1" != --check && "$1" != --reboot ]]; then
  printf 'Usage: sudo -n bash %s {--check|--reboot}\n' "$0" >&2
  exit 2
fi

exec 9>/run/home-server-maintenance-reboot.lock
if ! flock -n 9; then
  printf 'Reboot skipped: another operator holds the reboot gate.\n' >&2
  exit 1
fi

if [[ ! -f /run/reboot-required ]]; then
  printf 'Reboot skipped: Ubuntu has no pending reboot marker.\n'
  exit 0
fi

if [[ ! -f /var/lib/home-server-monitoring-c2/maintenance-checkin.json ]]; then
  printf 'Reboot skipped: open a C2 maintenance window first.\n' >&2
  exit 1
fi

skip_reboot() {
  printf 'Reboot skipped: %s\n' "$1" >&2
  if [[ "$mode" == --reboot ]]; then
    systemctl start home-server-maintenance-abort.service ||
      printf 'Could not mark maintenance aborted. Inspect the maintenance journal.\n' >&2
  fi
  exit 1
}
mode=$1

timers=(
  apt-daily.timer
  apt-daily-upgrade.timer
  homeassistant-backup.timer
  home-collector-backup.timer
  home-server-wd-backup.timer
)
active_timers=()
restore_timers() {
  if (( ${#active_timers[@]} )); then
    systemctl start "${active_timers[@]}" ||
      printf 'Timer restoration failed. Inspect the maintenance journal.\n' >&2
  fi
}
if [[ "$1" == --reboot ]]; then
  for timer in "${timers[@]}"; do
    # Enabled timers start again on boot. Refuse drift rather than leaving
    # previously active, manually started timers stopped after reboot.
    if [[ "$(systemctl is-enabled "$timer")" != enabled ||
          "$(systemctl show "$timer" --property=ActiveState --value)" != active ]]; then
      skip_reboot "$timer is not enabled and active."
    fi
    active_timers+=("$timer")
  done
  trap restore_timers EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  # This does not stop an already-running backup or package job. The checks
  # below must still pass after future timer activations have been suspended.
  systemctl stop "${active_timers[@]}" || skip_reboot "could not stop maintenance-conflicting timers."
fi

# Preflight also rejects an aborted or expired C2 maintenance window.
if ! systemctl start home-server-maintenance-preflight.service; then
  skip_reboot "inspect the maintenance preflight journal."
fi

for unit in apt-daily.service apt-daily-upgrade.service; do
  if [[ "$(systemctl show "$unit" --property=ActiveState --value)" != inactive ]]; then
    skip_reboot "$unit is not idle."
  fi
done

jobs=$(systemctl list-jobs --no-legend --no-pager) || skip_reboot "could not inspect systemd jobs."
if awk '$2 ~ /^(apt-daily(-upgrade)?|homeassistant-backup|home-collector-backup|home-server-wd-backup)\.service$/ { found = 1 } END { exit !found }' <<< "$jobs"; then
  skip_reboot "a package or backup job is queued."
fi

printf 'Previous boot ID: %s\n' "$(cat /proc/sys/kernel/random/boot_id)"
if [[ "$1" == --check ]]; then
  printf 'Reboot required. Preflight passed.\n'
  exit 0
fi
if ! systemctl --check-inhibitors=yes reboot; then
  skip_reboot "systemd declined the request."
fi
# The timer enablement was never changed. Boot will restart each timer.
trap - EXIT INT TERM
