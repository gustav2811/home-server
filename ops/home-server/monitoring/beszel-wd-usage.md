# WD usage in Beszel

Beszel reports the WD filesystem as **WD** on the home-server dashboard.
The agent sees a read-only bind of the empty `.beszel` directory on the
WD, so it can measure the filesystem without access to the media tree.
Choose **Display → Tabs → Disk** to see WD usage directly below Root Usage.
The mount name also identifies the partition for disk I/O statistics.

## Install on the Lenovo

Stage this directory on the Lenovo. Confirm that `/srv/home-storage` is
the mounted WD and that the filesystem containing
`/var/lib/home-server-monitoring` has shared mount propagation. Keep the
base Compose file and the existing private environment file in place.

```sh
set -eu
project=/opt/home-server-monitoring
envfile=/etc/home-server-monitoring/monitoring.env
probe=/var/lib/home-server-monitoring/beszel-disks/sda1__WD
unit=$(systemd-escape -p --suffix=mount "$probe")

mountpoint -q /srv/home-storage
findmnt -no SOURCE,FSTYPE --mountpoint /srv/home-storage
findmnt -no PROPAGATION -T /var/lib/home-server-monitoring
sudo -n install -d -m 0755 /srv/home-storage/.beszel /var/lib/home-server-monitoring/beszel-disks
sudo -n install -m 0644 "systemd/$unit" "/etc/systemd/system/$unit"
sudo -n install -m 0644 compose.wd-usage.yaml "$project/compose.wd-usage.yaml"
sudo -n systemctl daemon-reload
sudo -n systemctl enable --now "$unit"
findmnt -n -o SOURCE,OPTIONS --mountpoint "$probe"
sudo -n docker compose --env-file "$envfile" -f "$project/compose.yaml" \
  -f "$project/compose.wd-usage.yaml" config --quiet
sudo -n docker compose --env-file "$envfile" -f "$project/compose.yaml" \
  -f "$project/compose.wd-usage.yaml" up -d --no-deps --pull never beszel-agent
```

Use both Compose files when recreating the agent. The extra filesystem
parent directory lives on the root filesystem, so the agent can start
without the WD. The probe mount is tied to the WD mount, and Docker does
not require the probe to start. If the WD returns after an agent startup
and the chart is absent, confirm the probe is mounted and recreate the agent
with both Compose files.

## Verification

On 10 November 2026, the agent reported the WD mount separately from the
internal SSD and the Hub stored a fresh `WD` sample showing about **1.2 TiB
used of 3.6 TiB**. The Hub health endpoint remained healthy. The missing-WD
startup behavior follows from the Compose and systemd dependencies. A live
reboot or disconnect was outside this verification.

## Rollback

Recreate just the agent with the base Compose file, then disable the
dedicated probe mount. The Hub retains the samples already collected.

```sh
sudo -n docker compose --env-file /etc/home-server-monitoring/monitoring.env \
  -f /opt/home-server-monitoring/compose.yaml up -d --no-deps --pull never beszel-agent
unit=$(systemd-escape -p --suffix=mount /var/lib/home-server-monitoring/beszel-disks/sda1__WD)
sudo -n systemctl disable --now "$unit"
```
