#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

readonly export_dir=/var/lib/home-server-network/exports
readonly private_backup_dir=/var/backups/home-server-network
readonly recipient_file=/etc/home-server-network/backup-recipient
readonly lock_file=/run/lock/home-server-network-backup.lock

[[ -r "$recipient_file" ]] || { echo 'network_backup_recipient_unavailable' >&2; exit 1; }
recipient=$(<"$recipient_file")
[[ "$recipient" =~ ^age1[0-9a-z]+$ ]] || { echo 'network_backup_recipient_invalid' >&2; exit 1; }
[[ -f /var/lib/home-server-network/adguard/conf/AdGuardHome.yaml ]] || { echo 'network_backup_adguard_config_missing' >&2; exit 1; }
[[ -d /var/lib/home-server-network/caddy/data/caddy/pki/authorities/local ]] || { echo 'network_backup_caddy_pki_missing' >&2; exit 1; }

/usr/bin/install -d -o root -g root -m 0700 "$private_backup_dir"
/usr/bin/install -d -o root -g root -m 0755 "$export_dir"
exec 9>"$lock_file"
/usr/bin/flock -n 9 || { echo 'network_backup_already_running' >&2; exit 1; }

restart_needed=0
timestamp=$(/usr/bin/date -u +%Y%m%dT%H%M%S%NZ)
name="home-server-network-${timestamp}.tar.gz.age"
tmp_file="$private_backup_dir/.${name}.tmp"
archive="$private_backup_dir/$name"
export_tmp="$export_dir/.${name}.tmp"
export_archive="$export_dir/$name"
if [[ -e "$archive" || -e "$archive.sha256" || -e "$export_archive" || -e "$export_archive.sha256" ]]; then
  echo 'network_backup_timestamp_collision' >&2
  exit 1
fi

restart_network() {
  if [[ "$restart_needed" == 1 ]]; then
    /usr/bin/systemctl start home-server-network.service
    restart_needed=0
  fi
}

cleanup() {
  local result=$?
  /usr/bin/rm -f -- "$tmp_file"
  /usr/bin/rm -f -- "$export_tmp"
  if [[ "$restart_needed" == 1 ]]; then
    if ! restart_network; then
      echo 'network_backup_service_restart_failed' >&2
      result=1
    fi
  fi
  return "$result"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

/usr/bin/systemctl is-active --quiet home-server-network.service || {
  echo 'network_backup_service_not_active' >&2
  exit 1
}
restart_needed=1
/usr/bin/systemctl stop home-server-network.service

/usr/bin/tar --numeric-owner -C / -czf - \
  etc/home-server-network/Caddyfile \
  opt/home-server-network/compose.yaml \
  var/lib/home-server-network/adguard/conf/AdGuardHome.yaml \
  var/lib/home-server-network/caddy/data/caddy/pki/authorities/local \
  var/lib/home-server-network/caddy/data/caddy/certificates/local \
  | /usr/bin/age --encrypt --recipient "$recipient" -o "$tmp_file"
[[ -s "$tmp_file" ]] || { echo 'network_backup_archive_empty' >&2; exit 1; }
/usr/bin/chmod 0600 "$tmp_file"
/usr/bin/mv -T -- "$tmp_file" "$archive"
(cd "$private_backup_dir" && /usr/bin/sha256sum "$name" > "$name.sha256")
/usr/bin/chmod 0600 "$archive.sha256"
/usr/bin/cp -- "$archive" "$export_tmp"
/usr/bin/chmod 0644 "$export_tmp"
/usr/bin/mv -T -- "$export_tmp" "$export_archive"
(cd "$export_dir" && /usr/bin/sha256sum "$name" > "$name.sha256")
/usr/bin/chmod 0644 "$export_archive.sha256"
/usr/bin/sync -f "$archive" "$export_archive"

restart_network

mapfile -t archives < <(/usr/bin/find "$private_backup_dir" -maxdepth 1 -type f -name 'home-server-network-*.tar.gz.age' -printf '%f\n' | /usr/bin/sort -r)
for old_name in "${archives[@]:3}"; do
  /usr/bin/rm -f -- "$private_backup_dir/$old_name" "$private_backup_dir/$old_name.sha256"
  /usr/bin/rm -f -- "$export_dir/$old_name" "$export_dir/$old_name.sha256"
done

printf 'Encrypted network recovery point ready: %s\n' "$name"
