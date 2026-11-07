#!/usr/bin/env bash
# Upgrade the first manual-test install; timers must still be disabled.
set -Eeuo pipefail
umask 077
[[ $(id -u) == 0 ]]
stage=${1:?staging directory required}
target=/opt/home-server-wd-backup
[[ "$(sha256sum "$stage/SHA256SUMS" | cut -d' ' -f1)" == 79c9ad1e989a8ac79694926fd1fea06fdaa890bdf802168f03e9c258ca7118bc ]]
(cd "$stage" && sha256sum --check SHA256SUMS)
[[ "$(sha256sum "$target/backup.sh" | cut -d' ' -f1)" == 2f4d674bb4970db5c32a3d176985c1482985435dc5bcbda441ff414d264ab9aa ]]
[[ "$(sha256sum "$target/monitor.py" | cut -d' ' -f1)" == a85b13a91202c7a016a6c2bddf1f3c57678a9581fb95afd396a83f60c35031c7 ]]
! systemctl is-active --quiet home-server-wd-backup.service
! systemctl is-enabled --quiet home-server-wd-backup.timer
! systemctl is-enabled --quiet home-server-wd-backup-monitor.timer
release=$(mktemp -d /var/lib/home-server-wd-backup-release.XXXXXXXX)
cp -p "$target/backup.sh" "$target/monitor.py" "$release/"
rollback() {
  result=$?
  if (( result != 0 )); then
    install -o root -g root -m 0750 "$release/backup.sh" "$target/backup.sh"
    install -o root -g root -m 0644 "$release/monitor.py" "$target/monitor.py"
  fi
  exit "$result"
}
trap rollback EXIT
install -o root -g root -m 0750 "$stage/backup.sh" "$target/backup.sh"
install -o root -g root -m 0644 "$stage/monitor.py" "$target/monitor.py"
bash -n "$target/backup.sh"
python3 -m py_compile "$target/monitor.py"
trap - EXIT
echo "Updated status bridge; previous files saved in $release"
