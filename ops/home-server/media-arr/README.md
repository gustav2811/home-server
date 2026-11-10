# Media management stack

The Compose project contains Sonarr, Radarr and Bazarr. The images are
upstream LinuxServer stable releases pinned to their Linux AMD64 manifest
digests. The [rollout plan](../media-arr-plan.md) covers the library and
subtitle pilot.

The containers share the default Compose bridge so Bazarr can reach the
other applications by service name and query subtitle providers over HTTPS.
Each UI is published on host loopback. App state lives under
`/var/lib/media-arr` on the SSD. Radarr and Sonarr mount `/srv/home-storage/household` at `/media`, preserving
their existing library paths and allowing a future `/media/downloads`
directory on the same filesystem for hardlink imports. Bazarr mounts the
two library roots. The apps use UID/GID 1000. See the [Prowlarr runbook](../prowlarr/README.md)
for indexer sync on the same Docker network.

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
  -L 127.0.0.1:6767:127.0.0.1:6767 \
  -L 127.0.0.1:9696:127.0.0.1:9696 home-server
```

Open [Sonarr](http://127.0.0.1:8989), [Radarr](http://127.0.0.1:7878) and
[Bazarr](http://127.0.0.1:6767). Enable application authentication during
setup. Enter the OpenSubtitles.com credentials directly in Bazarr.
Private tailnet URLs are the long-term access plan.

## Configure the apps after deployment

1. Enable Forms login in all three apps. In Sonarr and Radarr, set
   **Authentication Required** to **Enabled**. For **Allowed Hosts**, use
   `127.0.0.1,localhost,sonarr` in Sonarr and
   `127.0.0.1,localhost,radarr` in Radarr. Test each login in a fresh browser
   session. Keep passwords and API keys out of Git.
2. Leave video renaming and metadata writers off. Use Library Import to
   register existing files in place under `/media/series/Library` in Sonarr
   and `/media/movies/Library` in Radarr. Review title and year matches.
   Leave the titles unmonitored during this phase to avoid automatic grabs
   or upgrades when download infrastructure is added later.
3. In Bazarr's library settings, connect to `sonarr:8989` and `radarr:7878`
   over HTTP using the API keys from each app. Leave path mappings empty
   because the paths match inside the containers. Keep the monitored-only
   sync and download filters off so Bazarr covers these titles.
4. In Bazarr, use an **English** profile with full subtitles even for English
   audio. Set it as the default for new movies and series and assign it
   manually to titles that synced before the default was enabled. Save
   subtitles alongside the video with language codes in the filenames.
   Count suitable embedded English tracks, leave the fallback for unlabelled
   embedded tracks unset, and leave automatic upgrades off during rollout.
5. Enable **OpenSubtitles.com** under Bazarr's Providers and enter the account
   credentials in the UI. A `DownloadLimitExceeded` status means the provider
   quota was reached. Let Bazarr retry at the displayed time. Resetting
   Bazarr's provider status does not reset the provider's quota. Check
   **History** for downloads and **Wanted** for gaps.
6. On the viewer's Jellyfin profile, prefer **English** and use **Always play
   subtitles**. Keep **Secondary Subtitles** off for single-track playback.
   Jellyfin can pick up the sidecar on a library scan. The Bazarr Jellyfin
   integration was left disabled during rollout.

## Rollout record

On 10 November 2026, the stack was deployed from `master` at `71849c1`.
The installed Compose file, tmpfiles declaration and systemd unit matched
the committed files. All three admin pages returned HTTP 200 through SSH
forwarding over the tailnet, the systemd unit was enabled at boot, and
Jellyfin's health endpoint responded successfully.

Bazarr showed both library connections **LIVE**. The initial library import
recorded **7 series and 160 episode files** in Sonarr and **62 movies with
files** in Radarr. The owner confirmed all titles were unmonitored after
the import. Bazarr showed English coverage for all five existing
*The Rings of Power* episode files. Bazarr also logged an English download
for *Forrest Gump* at **91.11%**, and the owner confirmed Jellyfin could play
the external track after sorting out its display. After the full import,
Bazarr showed **142 Wanted** at the time of the screenshot and an
OpenSubtitles quota pause with a retry in about six hours. Backlog completion
and a backup restore test are still pending.

## Recover a Bazarr login

For a Forms login lockout, follow the
[Bazarr password reset procedure](https://wiki.bazarr.media/Troubleshooting/FAQ/#how-do-i-reset-my-password).
On the Lenovo, make a private backup of
`/var/lib/media-arr/bazarr/config/config.yaml`, set only `auth.type` to
`null`, and run `sudo -n systemctl restart media-arr.service`. This
briefly restarts all three apps. Open Bazarr through the SSH tunnel,
enable Forms login with a new password, and verify it in a fresh private
window. Keep the config and its backup on the server.

## Stop and recover

Run `sudo -n systemctl disable --now media-arr.service` to stop the
project and disable boot startup. Configs and subtitles persist. Take
app-consistent backups of the private config directories with the service
stopped before upgrading the image digests. Restore into an isolated
project and verify the restored app databases before relying on the backup.
