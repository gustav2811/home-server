#!/usr/bin/env bash
# Replug recovery for the WD drive (docs/home-server-storage.md, "Replug recovery").
# The stacks on the drive are BindsTo= its mount, so they stop when it drops off USB, which is right. But nothing
# brought them back: the fstab entry is nofail, so a returning drive was not even mounted. Two plain wants links fix it:
#   drive appears  -> its device unit wants the mount (the fstab mount runs systemd-fsck first; a damaged
#                     filesystem fails the check and nothing mounts)
#   mount comes up -> the mount wants the five stacks
# A stack stopped on purpose stays stopped until the next replug or reboot. Run as root. Idempotent.
set -euo pipefail
UUID=237acf70-f474-4a5e-af5e-da1e7bf9fed6
STACKS=(immich media-arr jellyfin ebooks bookkeep)
DEVICE=$(systemd-escape --path --suffix=device "/dev/disk/by-uuid/$UUID")
MOUNT=$(systemd-escape --path --suffix=mount /srv/home-storage)
grep -q "^UUID=$UUID[[:space:]]\+/srv/home-storage[[:space:]]" /etc/fstab || { echo "fstab has no /srv/home-storage entry for $UUID" >&2; exit 1; }
mkdir -p "/etc/systemd/system/$DEVICE.wants" "/etc/systemd/system/$MOUNT.wants"
ln -sfn "/run/systemd/generator/$MOUNT" "/etc/systemd/system/$DEVICE.wants/$MOUNT"
for s in "${STACKS[@]}"; do
  unit=$(systemctl show -P FragmentPath "$s.service")
  [[ -n $unit ]] || { echo "$s.service is not installed" >&2; exit 1; }
  ln -sfn "$unit" "/etc/systemd/system/$MOUNT.wants/$s.service"
done
systemctl daemon-reload
# systemctl prints escaped names with doubled backslashes and quotes, so match loosely
echo "device wants the mount: $(systemctl show -P Wants "$DEVICE" | grep -q 'srv-home.*storage\.mount' && echo yes || echo NO)"
echo "mount wants: $(systemctl show -P Wants "$MOUNT" | tr ' ' '\n' | grep -c -E "^($(IFS='|'; echo "${STACKS[*]}"))\.service$") of ${#STACKS[@]} stacks"
