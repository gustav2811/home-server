#!/usr/bin/env bash
set -Eeuo pipefail
if (( $# != 2 )); then echo 'Usage: verify-recovery.sh AGE_IDENTITY_FILE ENCRYPTED_ARCHIVE' >&2; exit 2; fi
identity=$1 archive=$2
[[ -r "$identity" && -r "$archive" && -r "$archive.sha256" ]] || { echo 'media_recovery_input_unavailable' >&2; exit 1; }
age_command=$(command -v age) || { echo 'media_recovery_age_unavailable' >&2; exit 1; }
(cd "$(dirname "$archive")" && sha256sum -c "$(basename "$archive").sha256")
restore=$(/usr/bin/mktemp -d /tmp/home-server-media-restore.XXXXXXXX); chmod 0700 "$restore"
cleanup() { rm -rf -- "$restore"; }; trap cleanup EXIT; trap 'exit 130' INT; trap 'exit 143' TERM
"$age_command" --decrypt --identity "$identity" "$archive" | tar -xzf - -C "$restore" --no-same-owner --no-same-permissions
manifest=$(find "$restore" -type f -path '*/manifest' -print -quit)
[[ -s "$manifest" ]] || { echo 'media_recovery_manifest_missing' >&2; exit 1; }
project=$(sed -n 's/^project=//p' "$manifest")
[[ "$project" =~ ^(jellyfin|media-arr|prowlarr|seerr)$ ]] || { echo 'media_recovery_project_invalid' >&2; exit 1; }
compose="$restore/opt/$project/compose.yaml"
[[ -s "$compose" ]] || { echo 'media_recovery_compose_missing' >&2; exit 1; }
sqlite_count=0
while IFS= read -r db; do
  sqlite_count=$((sqlite_count + 1)); command -v sqlite3 >/dev/null || { echo 'media_recovery_sqlite3_unavailable' >&2; exit 1; }
  result=$(sqlite3 "$db" 'PRAGMA integrity_check;' 2>/dev/null || true)
  [[ "$result" == ok ]] || { echo "media_recovery_sqlite_integrity_failed: ${db#$restore}" >&2; exit 1; }
done < <(find "$restore/var/lib" -type f \( -name '*.db' -o -name '*.db3' -o -name '*.sqlite' -o -name '*.sqlite3' \) -print)
(( sqlite_count > 0 )) || { echo 'media_recovery_sqlite_missing' >&2; exit 1; }
docker compose --project-name "$project" --file "$compose" config --quiet
printf 'Verified encrypted archive, manifest, Compose syntax and %d SQLite database(s). No live service was started.\n' "$sqlite_count"
