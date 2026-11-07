#!/usr/bin/env bash
# Prepare first installation only. Does not run a backup or enable any timer.
set -Eeuo pipefail
umask 077
[[ $(id -u) == 0 ]] || { echo 'Must run as root' >&2; exit 1; }
stage=${1:?Supply the reviewed staging directory}
target=/opt/home-server-wd-backup
unitdir=/etc/systemd/system
dest=/srv/home-storage/household/backups
units=(home-server-wd-backup.service home-server-wd-backup.timer home-server-wd-backup-monitor.service home-server-wd-backup-monitor.timer)
[[ -d "$stage" && ! -L "$stage" ]] || exit 1
[[ "$(sha256sum "$stage/SHA256SUMS" | cut -d' ' -f1)" == 37c329605c146ce29b689eb6f248d2a0374b8e1e1011dcb4e72261cd31b58ba1 ]] || {
  echo 'Staged manifest does not match reviewed source' >&2; exit 1;
}
(cd "$stage" && sha256sum --check SHA256SUMS)
[[ "$(findmnt -n -o TARGET -M /srv/home-storage | wc -l)" -eq 1 ]]
[[ "$(findmnt -n -o UUID -M /srv/home-storage)" == 237acf70-f474-4a5e-af5e-da1e7bf9fed6 ]]
[[ -d "$dest" && ! -L "$dest" && $(stat -c '%u:%g' "$dest") == 0:0 ]]
[[ -z "$(find "$dest" -mindepth 1 -maxdepth 1 -print -quit)" ]] || { echo 'Backup directory is not empty' >&2; exit 1; }
[[ ! -e "$target" && ! -L "$target" ]] || { echo 'Backup installation already exists' >&2; exit 1; }
for unit in "${units[@]}"; do [[ ! -e "$unitdir/$unit" && ! -L "$unitdir/$unit" ]] || exit 1; done
[[ -r /opt/home-server-monitoring/home_server_monitor.py && -x /opt/home-server-monitoring/venv/bin/python ]] || {
  echo 'Required C2 monitoring runtime is missing' >&2; exit 1;
}
/opt/home-server-monitoring/venv/bin/python -c 'import sys; sys.path.insert(0,"/opt/home-server-monitoring"); import home_server_monitor as m; assert callable(m.load_healthchecks_heartbeat_url) and callable(m.send_healthchecks_heartbeat)'
oldmode=$(stat -c %a "$dest")
created=0
mounted_correctly() {
  [[ "$(findmnt -n -o TARGET -M /srv/home-storage | wc -l)" -eq 1 ]] &&
    [[ "$(findmnt -n -o UUID -M /srv/home-storage)" == 237acf70-f474-4a5e-af5e-da1e7bf9fed6 ]]
}
rollback() {
  result=$?
  if (( result != 0 && created )); then
    for unit in "${units[@]}"; do rm -f -- "$unitdir/$unit"; done
    rm -f -- "$target/backup.sh" "$target/retention.py" "$target/monitor.py"
    rmdir -- "$target" || true
    if mounted_correctly; then chmod "$oldmode" "$dest"; else echo 'WD unavailable; prior destination mode not restored' >&2; fi
    systemctl daemon-reload || true
  fi
  exit "$result"
}
trap rollback EXIT
mounted_correctly
chmod 0700 "$dest"
created=1
install -d -o root -g root -m 0755 "$target"
install -o root -g root -m 0750 "$stage/backup.sh" "$target/backup.sh"
install -o root -g root -m 0644 "$stage/retention.py" "$target/retention.py"
install -o root -g root -m 0644 "$stage/monitor.py" "$target/monitor.py"
for unit in "${units[@]}"; do install -o root -g root -m 0644 "$stage/$unit" "$unitdir/$unit"; done
systemctl daemon-reload
systemd-analyze verify "${units[@]/#/$unitdir/}"
trap - EXIT
echo "Installed draft; timers remain disabled. Run and verify a manual backup and restore before enabling."
