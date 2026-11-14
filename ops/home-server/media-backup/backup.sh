#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

if (( $# != 2 )); then echo 'Usage: backup.sh PROJECT AGE_RECIPIENT' >&2; exit 2; fi
readonly project=$1 recipient=$2
readonly backup_dir=/var/backups/home-server-media lock_file=/run/lock/home-server-media-backup.lock
readonly age=/usr/bin/age docker=/usr/bin/docker systemctl=/usr/bin/systemctl
[[ "$project" =~ ^(jellyfin|media-arr|prowlarr|seerr)$ ]] || { echo 'media_backup_project_invalid' >&2; exit 2; }
[[ "$recipient" =~ ^age1[0-9a-z]+$ ]] || { echo 'media_backup_recipient_invalid' >&2; exit 1; }
[[ -x "$age" && -x "$docker" && -x "$systemctl" ]] || { echo 'media_backup_dependency_missing' >&2; exit 1; }

case "$project" in
  jellyfin) compose=/opt/jellyfin/compose.yaml; state=(/var/lib/jellyfin/config); units=(jellyfin.service);;
  media-arr) compose=/opt/media-arr/compose.yaml; state=(/var/lib/media-arr /var/lib/prowlarr); units=(media-arr.service);;
  prowlarr) compose=/opt/prowlarr/compose.yaml; state=(/var/lib/prowlarr); units=();;
  seerr) compose=/opt/seerr/compose.yaml; state=(/var/lib/seerr); units=();;
esac
[[ -r "$compose" ]] || { echo 'media_backup_compose_missing' >&2; exit 1; }
for path in "${state[@]}"; do [[ -d "$path" && ! -L "$path" ]] || { echo 'media_backup_state_missing' >&2; exit 1; }; done

/usr/bin/install -d -o root -g root -m 0700 "$backup_dir"
exec 9>"$lock_file"
/usr/bin/flock -n 9 || { echo 'media_backup_already_running' >&2; exit 1; }
service_mode=compose
if ((${#units[@]})); then
  if "$systemctl" cat "${units[0]}" >/dev/null 2>&1; then
    "$systemctl" is-active --quiet "${units[0]}" || { echo 'media_backup_owner_inactive' >&2; exit 1; }
    service_mode=systemd
  else
    units=()
  fi
fi
expected_services=()
while IFS= read -r service; do expected_services+=("$service"); done < <("$docker" compose -f "$compose" config --services)
(( ${#expected_services[@]} > 0 )) || { echo 'media_backup_services_missing' >&2; exit 1; }
running_services() { "$docker" compose -f "$compose" ps --status running --services; }
require_all_running() {
  local actual service
  actual=$(running_services) || return 1
  for service in "${expected_services[@]}"; do
    if ! grep -Fxq "$service" <<<"$actual"; then
      echo "media_backup_service_not_running: $service" >&2
      return 1
    fi
  done
}
start_app() {
  local attempt
  if [[ "$service_mode" == systemd ]]; then
    "$systemctl" start "${units[0]}" || return 1
    "$systemctl" is-active --quiet "${units[0]}" || return 1
  else
    "$docker" compose -f "$compose" start || return 1
  fi
  for ((attempt = 0; attempt < 60; attempt++)); do
    if require_all_running 2>/dev/null; then return 0; fi
    sleep 2
  done
  echo 'media_backup_service_start_timeout' >&2
  return 1
}

stamp=$(/usr/bin/date -u +%Y%m%dT%H%M%SZ); name="${project}-${stamp}.tar.gz.age"; archive="$backup_dir/$name"
tmp_dir=$(/usr/bin/mktemp -d /var/tmp/home-server-media-backup.XXXXXXXX); tmp_archive="$backup_dir/.${name}.tmp"; tmp_checksum="$backup_dir/.${name}.sha256.tmp"
restart_needed=0
cleanup() {
  local rc=$?
  trap - EXIT
  if (( restart_needed )); then start_app || rc=1; fi
  /bin/rm -f -- "$tmp_archive" "$tmp_checksum" || rc=1
  /bin/rm -rf -- "$tmp_dir" || rc=1
  exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

require_all_running
restart_needed=1
if [[ "$service_mode" == systemd ]]; then "$systemctl" stop "${units[0]}"; else "$docker" compose -f "$compose" stop --timeout 60; fi

manifest="$tmp_dir/manifest"
{
  printf 'project=%s\ncreated=%s\n' "$project" "$stamp"
  sha256sum "$compose"
  if ((${#units[@]})); then
    for unit in "${units[@]}"; do "$systemctl" cat "$unit"; done
  fi
} > "$manifest"
tar_args=(); for path in "${state[@]}" "$compose"; do tar_args+=("${path#/}"); done
if ((${#units[@]})); then
  for unit in "${units[@]}"; do tar_args+=("etc/systemd/system/$unit"); done
fi
tar -C / --xattrs --acls -czf - "${tar_args[@]}" -C "$tmp_dir" manifest | "$age" --encrypt --recipient "$recipient" -o "$tmp_archive"
[[ -s "$tmp_archive" ]] || { echo 'media_backup_archive_empty' >&2; exit 1; }
chmod 0600 "$tmp_archive"
(sha256sum "$tmp_archive" | awk -v name="$name" '{print $1 "  " name}') > "$tmp_checksum"
chmod 0600 "$tmp_checksum"
mv -T -- "$tmp_archive" "$archive"; mv -T -- "$tmp_checksum" "$archive.sha256"; sync -f "$archive"
start_app; restart_needed=0
printf 'Encrypted media recovery point ready: %s\n' "$archive"
