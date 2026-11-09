#!/usr/bin/env bash
set -Eeuo pipefail

if (( $# != 2 )); then
  echo 'Usage: pull-recovery.sh SSH_HOST AGE_IDENTITY_FILE' >&2
  exit 2
fi

readonly ssh_host=$1
readonly identity_file=$2
readonly local_dir="${HOME:?HOME is unavailable}/Library/Application Support/Home Server Network Backups"
age_command=$(command -v age) || { echo 'age_command_unavailable' >&2; exit 1; }

[[ -r "$identity_file" ]] || { echo 'age_identity_unavailable' >&2; exit 1; }
/bin/mkdir -p "$local_dir"
/bin/chmod 0700 "$local_dir"
/usr/bin/rsync --archive "$ssh_host:/var/lib/home-server-network/exports/" "$local_dir/"

shopt -s nullglob
archives=("$local_dir"/home-server-network-*.tar.gz.age)
(( ${#archives[@]} > 0 )) || { echo 'network_recovery_archive_missing' >&2; exit 1; }

for archive in "${archives[@]}"; do
  name=${archive##*/}
  (
    cd "$local_dir"
    /usr/bin/shasum -a 256 -c "$name.sha256"
  )
  "$age_command" --decrypt --identity "$identity_file" "$archive" | /usr/bin/tar -tzf - >/dev/null
done

retained=0
while IFS= read -r archive; do
  retained=$((retained + 1))
  if (( retained > 3 )); then
    /bin/rm -f -- "$archive" "$archive.sha256"
  fi
done < <(printf '%s\n' "${archives[@]}" | /usr/bin/sort -r)

printf 'Retained %d verified encrypted network recovery point(s) in %s\n' "$((retained < 3 ? retained : 3))" "$local_dir"
