# Media management stack

The Compose project contains Sonarr, Radarr and Bazarr. The images are
upstream LinuxServer stable releases pinned to their Linux AMD64 manifest
digests. The [rollout plan](../media-arr-plan.md) covers the library and
subtitle pilot.

The containers share the default Compose bridge so Bazarr can reach the
other applications by service name and query subtitle providers over HTTPS.
Each UI is published on host loopback. App state lives under
`/var/lib/media-arr` on the SSD. The media bind mounts target only the
existing Movies and Shows library roots. The apps use UID/GID 1000.

## Validate from the checkout

```sh
docker compose -f ops/home-server/media-arr/compose.yaml config --quiet
```

## Install on the Lenovo

Run these commands on the Lenovo from a staged copy of this directory.
Confirm the expected WD mount, media permissions, and port availability
before installing. Keep the config directories private because they hold
API keys, admin authentication state and subtitle provider credentials.

```sh
set -eu
mountpoint -q /srv/home-storage
sudo -n docker compose -f compose.yaml config --quiet
SYSTEMD_UNIT_PATH=/run/systemd/generator: systemd-analyze verify ./media-arr.service
sudo -n install -d -m 0755 /opt/media-arr
sudo -n install -m 0644 media-arr.conf /etc/tmpfiles.d/media-arr.conf
sudo -n systemd-tmpfiles --create /etc/tmpfiles.d/media-arr.conf
sudo -n install -m 0644 compose.yaml /opt/media-arr/compose.yaml
sudo -n install -m 0644 media-arr.service /etc/systemd/system/media-arr.service
sudo -n docker compose -f /opt/media-arr/compose.yaml pull
sudo -n systemctl daemon-reload
sudo -n systemctl enable --now media-arr.service
```

Use systemd for start, stop and restart. Its mount dependency and explicit
mountpoint check gate startup, and it stops the project when the mount
unit stops. Docker's container restart policy is disabled so the daemon
cannot bypass the mount gate after a reboot. If a container exits, Compose
stops the project and systemd restarts all three together. This keeps each
restart behind the same mount check.

```sh
systemctl status media-arr.service --no-pager
sudo -n docker compose -f /opt/media-arr/compose.yaml ps
ss -lnt '( sport = :8989 or sport = :7878 or sport = :6767 )'
curl -fsS http://127.0.0.1:8096/health
```

## Initial admin access

From your Mac, open the temporary tunnels over the tailnet.

```sh
ssh -N -o ExitOnForwardFailure=yes \
  -o HostName=home-server.tail26188d.ts.net -o HostKeyAlias=192.168.10.78 \
  -L 127.0.0.1:8989:127.0.0.1:8989 \
  -L 127.0.0.1:7878:127.0.0.1:7878 \
  -L 127.0.0.1:6767:127.0.0.1:6767 home-server
```

Open [Sonarr](http://127.0.0.1:8989), [Radarr](http://127.0.0.1:7878) and
[Bazarr](http://127.0.0.1:6767). Enable application authentication during
setup. Enter the OpenSubtitles.com credentials directly in Bazarr.
Private tailnet URLs are the long-term access plan.

## Stop and recover

Run `sudo -n systemctl disable --now media-arr.service` to stop the
project and disable boot startup. Configs and subtitles persist. Take
app-consistent backups of the private config directories with the service
stopped before upgrading the image digests. Restore into an isolated
project and verify the restored app databases before relying on the backup.
