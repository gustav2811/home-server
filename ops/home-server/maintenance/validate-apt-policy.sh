#!/usr/bin/env bash
# Run on Ubuntu as root, outside an active APT transaction.
set -euo pipefail
umask 077

if (( EUID != 0 )) || (( $# != 1 )); then
  printf 'Usage: sudo -n bash %s CANDIDATE_FILE\n' "$0" >&2
  exit 2
fi

stage=$(mktemp -d /tmp/home-server-apt.XXXXXXXX)
trap 'find "$stage" -depth -delete' EXIT
mkdir "$stage/parts"
for file in /etc/apt/apt.conf.d/*; do
  ln -s -- "$file" "$stage/parts/${file##*/}"
done

# Replace the candidate only inside the staging directory. Keep its actual
# destination name so APT applies the same precedence as on production.
candidate="$stage/parts/90-home-server-security"
if [[ -L "$candidate" ]]; then
  unlink "$candidate"
fi
install -m 0600 -- "$1" "$candidate"
printf 'Dir::Etc::Parts "%s/parts";\n' "$stage" > "$stage/bootstrap"
export APT_CONFIG="$stage/bootstrap"

apt-config dump | grep -E 'APT::Periodic::(Enable|Update-Package-Lists|Unattended-Upgrade)|Automatic-Reboot|Allowed-Origins|Origins-Pattern'

# Debug output may include operational details. Print only the policy and
# transaction summary, and preserve the real dry-run exit status.
status=0
unattended-upgrade --dry-run --debug > "$stage/dry-run.log" 2>&1 || status=$?
grep -E 'Allowed origins|No packages found|Packages that will be upgraded' "$stage/dry-run.log" || true
if (( status != 0 )); then
  printf 'Unattended upgrade dry run failed with status %s\n' "$status" >&2
fi
exit "$status"
