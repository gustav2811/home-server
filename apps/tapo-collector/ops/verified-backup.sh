#!/usr/bin/env bash
set -euo pipefail

systemctl_bin=${1:-/usr/bin/systemctl}
"$systemctl_bin" reset-failed home-collector-backup.service
"$systemctl_bin" start home-collector-backup.service
result=$("$systemctl_bin" show --property=Result --value home-collector-backup.service)
[[ "$result" == success ]] || { echo 'Off-device backup service did not complete successfully' >&2; exit 1; }
