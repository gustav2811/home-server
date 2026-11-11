#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

readonly CONFIG_ROOT=/opt/homeassistant
readonly BACKUP_DIR=/var/backups/homeassistant
readonly VERIFICATION_DIR=/var/lib/homeassistant-backup
readonly REMOTE_ROOT=r2backup:home-collector-backups/homeassistant
readonly ENV_FILE=/etc/home-collector/backup.env
readonly DOCKER=/usr/bin/docker
readonly AGE=/usr/bin/age
readonly RCLONE=/usr/bin/rclone
readonly TAR=/usr/bin/tar
readonly FLOCK=/usr/bin/flock
readonly CURL=/usr/bin/curl

source "$ENV_FILE"
: "${AGE_RECIPIENT:?AGE_RECIPIENT is missing from $ENV_FILE}"
[[ "$AGE_RECIPIENT" =~ ^age1[0-9a-z]+$ ]] || {
  echo 'AGE_RECIPIENT is not a valid age recipient' >&2
  exit 1
}
source /usr/local/lib/home-server/r2-budget.sh

install -d -o root -g root -m 0700 "$BACKUP_DIR"
exec 9>/run/lock/homeassistant-backup.lock
"$FLOCK" -n 9 || exit 1

# This directory contains only a public timestamp, never backup material.
install -d -o root -g root -m 0755 "$VERIFICATION_DIR"
rm -f -- "$VERIFICATION_DIR/verified-at"
sync -f "$VERIFICATION_DIR"

container=$("$DOCKER" compose --file "$CONFIG_ROOT/compose.yaml" ps --quiet homeassistant)
[[ "$container" =~ ^[a-f0-9]{64}$ ]] || {
  echo 'Expected exactly one running Home Assistant Compose container; skipping backup' >&2
  exit 1
}
running=$("$DOCKER" inspect --format '{{.State.Running}}' "$container")
[[ "$running" == true ]] || {
  echo 'Home Assistant is not running; skipping backup' >&2
  exit 1
}

timestamp=$(date -u +%Y%m%dT%H%M%SZ)
name="homeassistant-${timestamp}.tar.gz.age"
tmp_file="$BACKUP_DIR/.${name}.tmp"
backup_file="$BACKUP_DIR/$name"
remote_object="$REMOTE_ROOT/$name"
stopped=0

cleanup() {
  local result=$?
  if [[ "$stopped" == 1 ]]; then
    if "$DOCKER" start "$container" >/dev/null; then
      stopped=0
    else
      echo 'Failed to restart Home Assistant after backup' >&2
      result=1
    fi
  fi
  rm -f -- "$tmp_file"
  return "$result"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# Stop HA briefly so SQLite and .storage files share one consistent snapshot.
stopped=1
"$DOCKER" stop --time 60 "$container" >/dev/null
"$TAR" -C "$CONFIG_ROOT" -czf - config \
  | "$AGE" --encrypt --recipient "$AGE_RECIPIENT" > "$tmp_file"
"$DOCKER" start "$container" >/dev/null

ready=0
for _ in {1..60}; do
  http_status=$("$CURL" --silent --output /dev/null --max-time 2 \
    --write-out '%{http_code}' http://127.0.0.1:8123/api/ || true)
  if [[ "$http_status" == 200 || "$http_status" == 401 ]]; then
    ready=1
    break
  fi
  sleep 1
done
[[ "$ready" == 1 ]] || {
  echo 'Home Assistant did not become ready after the snapshot' >&2
  exit 1
}
stopped=0

chmod 0600 "$tmp_file"
mv -- "$tmp_file" "$backup_file"
r2_budget_guarded_copyto "$backup_file" "$remote_object"
"$RCLONE" cat "$remote_object" | cmp - "$backup_file"
verification_tmp=$(mktemp "$VERIFICATION_DIR/.verified-at.XXXXXX")
date -u +%Y-%m-%dT%H:%M:%SZ > "$verification_tmp"
chmod 0644 "$verification_tmp"
mv -T -- "$verification_tmp" "$VERIFICATION_DIR/verified-at"
sync -f "$VERIFICATION_DIR"
printf 'Home Assistant backup verified: %s\n' "$remote_object"
