# Media management stack

The Compose project contains Sonarr, Radarr, Bazarr and qBittorrent. The images are
upstream LinuxServer stable releases pinned to their Linux AMD64 manifest
digests. The [rollout plan](../media-arr-plan.md) covers the library and
subtitle pilot.

The containers share the default Compose bridge so Bazarr can reach the
other applications by service name and query subtitle providers over HTTPS.
Each UI is published on host loopback. App state lives under
`/var/lib/media-arr` on the SSD. Radarr and Sonarr mount `/srv/home-storage/household` at `/media`, preserving
their existing library paths. qBittorrent mounts the WD downloads directory
at `/media/downloads` for hardlink imports. Bazarr mounts the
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
sudo -n install -d -o 1000 -g 1000 -m 0775 \
  /srv/home-storage/household/downloads \
  /srv/home-storage/household/downloads/incomplete \
  /srv/home-storage/household/downloads/complete \
  /srv/home-storage/household/downloads/complete/movies \
  /srv/home-storage/household/downloads/complete/tv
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
stops the project and systemd restarts all four together. This keeps each
restart behind the same mount check.

```sh
systemctl status media-arr.service --no-pager
sudo -n docker compose -f /opt/media-arr/compose.yaml ps
ss -lnt '( sport = :8989 or sport = :7878 or sport = :6767 or sport = :8080 )'
curl -fsS http://127.0.0.1:8096/health
```

## Apply the health and logging update

The staged probes require HTTP 200 on Sonarr and Radarr's `/ping` and on the
Bazarr and qBittorrent UI roots. The UI probes check web availability. An
unhealthy status is visible in Docker and Beszel. Process exits continue to
trigger the existing systemd restart policy. Docker keeps up to three 10 MB
log files per service.

In a maintenance window, confirm app-consistent backups and an isolated
restore of the media configuration. From the staged directory on the Lenovo,
validate `compose.yaml` and save a root-only copy of the deployed manifest
before replacing it. Run `sudo -n systemctl restart media-arr.service` to
recreate the four containers. Check `docker compose ps` for four healthy
services, verify Prowlarr and Seerr are still attached to `media-arr_default`,
and verify existing downloads and imports. To roll back, restore the saved
manifest and restart `media-arr.service` again.

## Initial admin access

From your Mac, open the temporary tunnels over the tailnet.

```sh
ssh -N -o ExitOnForwardFailure=yes \
  -o HostName=home-server.tail26188d.ts.net -o HostKeyAlias=192.168.10.78 \
  -L 127.0.0.1:8989:127.0.0.1:8989 \
  -L 127.0.0.1:7878:127.0.0.1:7878 \
  -L 127.0.0.1:6767:127.0.0.1:6767 \
  -L 127.0.0.1:8080:127.0.0.1:8080 \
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
   Keep existing titles unmonitored until you want automatic grabs or upgrades.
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
briefly restarts all four apps. Open Bazarr through the SSH tunnel,
enable Forms login with a new password, and verify it in a fresh private
window. Keep the config and its backup on the server.

## Stop and recover

Run `sudo -n systemctl disable --now media-arr.service` to stop the
project and disable boot startup. Configs and subtitles persist. Take
app-consistent backups of the private config directories with the service
stopped before upgrading the image digests. Restore into an isolated
project and verify the restored app databases before relying on the backup.


## Configure qBittorrent and the download clients

The Web UI binds to Lenovo loopback. Use the SSH tunnel above and open
[qBittorrent](http://127.0.0.1:8080/) as `admin`. The bootstrap script generates
a password and stores it on the Lenovo at
`/var/lib/media-arr/qbittorrent-webui.password` with mode `0600` and root
ownership. Retrieve it privately from the host when signing in. Back up
the password file together with the private qBittorrent state.

After restoring or creating the Radarr and Sonarr library roots and starting
the stack, run the repository script on the Lenovo from the staged directory.

```sh
sudo -n python3 connect-qbittorrent.py --apply
sudo -n python3 connect-qbittorrent.py
```

The second invocation verifies the live configuration. Both clients use
`qbittorrent:8080` on `media-arr_default` with authentication and matching
container paths. No remote path mapping is needed. Both Arr apps use
completed download handling and hardlinks. Client-side removal is disabled
so an imported torrent can keep seeding.

| Category | Completed downloads | Library root |
| --- | --- | --- |
| `radarr` | `/media/downloads/complete/movies` | `/media/movies/Library` |
| `sonarr` | `/media/downloads/complete/tv` | `/media/series/Library` |

qBittorrent uses automatic torrent management and stages unfinished files in
`/media/downloads/incomplete`. qBittorrent has no network of its own: it shares
the namespace of the `gluetun` container, so every peer connection leaves through
Proton VPN. The Web UI stays on loopback, published by `gluetun`.

The client keeps qBittorrent's queue, with a larger active set than the
factory defaults (3 downloads, 3 uploads, 5 torrents, slow torrents counting
against the cap). The deployed policy (8 December) is 8 downloads, 10 uploads
and **no combined cap**, and slow torrents do not consume a slot. Seeding can
therefore never block a download: before this, a combined cap of 30 filled up
with seeders and new grabs sat at "queued" with 0%. A torrent below
2 KiB/s drops out of the active count after 60 seconds, so a dead swarm
cannot pin the queue. [connect-qbittorrent.py](connect-qbittorrent.py)
writes and checks these preferences. Re-run it with `--apply` after a
recreate.

Speed is capped at 15 MiB/s down and 5 MiB/s up (about 42 Mbit/s, which also
leaves the upstream free for family streams from tv.klingbiel.org). A 14 November sample showed
that downloads at 4-10 MB/s pushed gateway latency to 30-140 ms and stretched
connects to Healthchecks to 2-5 s, which made the host monitors miss pings. The
same script sets these limits. Raise them only after watching latency.

Seeding stops at ratio 1 or 72 hours, whichever comes first. The action is
stop, not remove, so imported files and the Arr history are untouched. Imports
are hardlinks, so a stopped torrent uses no extra disk. Before this limit,
42 torrents seeded forever and uploaded 328 GiB in four days.

Sonarr and Radarr require at least 3 seeders on every indexer. Public trackers
over-report seeds, and a minimum of 1 let dead releases through. The same script
sets this and verifies it. Sonarr also ranks LimeTorrents (priority 40) below
The Pirate Bay (25); all 14 blocklisted dead releases came from LimeTorrents.
Sonarr, Radarr and Prowlarr log at Info. Debug filled the logs and database
with search traffic.

A grab that stays `stalledDL` or `metaDL` with no seeds is a dead release.
In Sonarr or Radarr, remove that queue item with **Remove from download
client** and **Blocklist and search**. Do not remove a `queuedDL` item that
has not been given a slot yet; qBittorrent reports no seeds until it starts.

### Proton VPN

`gluetun` runs a Proton WireGuard tunnel with a kill switch: if the tunnel drops,
qBittorrent has no route and nothing leaks. Only qBittorrent uses it. Sonarr,
Radarr, Bazarr, Tailscale and the monitors use the normal connection. Sonarr and
Radarr reach the client at host `gluetun`, port 8080.

The WireGuard file is root-only at `/var/lib/media-arr/proton/wg0.conf`. Install
a new one with [install-proton-wireguard.sh](install-proton-wireguard.sh), which
validates it and never prints the keys. Generate it at account.protonvpn.com with
NAT-PMP on, on a P2P server without the Smart Routing globe (ZA#58 in Johannesburg).
Proton forwards a new port on every reconnect, and `gluetun` writes it into
qBittorrent's `listen_port`. qBittorrent's loopback login bypass is on for that
call. Only `gluetun` shares that loopback.

Check it: `docker exec media-arr-gluetun-1 wget -qO- https://ipinfo.io/ip` must
not be the home WAN address, and the qBittorrent `listen_port` must equal the
forwarded port in `docker logs media-arr-gluetun-1`.

### Indexers, delay and stalled-grab cleanup

Prowlarr runs LimeTorrents, The Pirate Bay, YTS (movies), and EZTV (TV) plus 1337x.
EZTV and 1337x sit behind Cloudflare, so they carry the `flaresolverr` tag and
Prowlarr and the `flaresolverr` container both run inside the `gluetun`
namespace, because Cloudflare ties its clearance cookie to the client address. Nyaa.si is disabled: 257 queries,
no grabs. The altHUB Usenet indexer is disabled in Prowlarr, and RSS and both
searches are off for it in Radarr and Sonarr. There is no Usenet download client,
so its grabs sat in the queue as "download client unavailable" (8 Dec). Prowlarr analytics are off. Prowlarr's app sync is add-only, so after adding
an indexer re-run `connect-qbittorrent.py --apply` to enforce 3 minimum seeders.

Sonarr and Radarr wait 45 minutes before grabbing a torrent, so better-seeded
releases can appear first.

[clean-stalled.py](clean-stalled.py) runs hourly from `media-arr-clean-stalled.timer`.
A torrent that has sat on metadata or stalled for 6 hours is removed from qBittorrent and
blocklisted, and Sonarr or Radarr search for another release. Queued items waiting for
a slot are never touched. Install it with `install -m 0755 clean-stalled.py /opt/media-arr/`
and the two units into `/etc/systemd/system/`.

### Deployment and verification on 10 November 2026

The Lenovo was accessed over Tailscale SSH. Before changing the stack,
the running Compose and mount-gate files matched `baac16d` and
`media-arr_default` contained Radarr, Sonarr, Bazarr and Prowlarr.
The qBittorrent deployment reused that network and systemd mount gate.
The documented tunnel returned HTTP 200 for the login page and HTTP 403
for an unauthenticated API request. The deployed Compose SHA-256 matched
the repository manifest.

Both Arr clients passed their connection tests with their own category.
All three containers created and removed write probes as UID/GID
`1000:1000` in their download paths. Radarr and Sonarr also wrote to their
existing library roots. All tested paths reported filesystem device `2049`.

The Radarr test used [Blender’s Big Buck Bunny](https://studio.blender.org/projects/big-buck-bunny/)
via [Blender Video’s 480p torrent](https://video.blender.org/lazy-static/torrents/77166af9-af41-4a40-8e9b-28eb48418c28-480.torrent).
The test title was added unmonitored and the torrent was submitted directly
to qBittorrent with category `radarr`. A temporary per-torrent speed cap made
the incomplete file observable before completion. The download moved to
`complete/movies` and Radarr recorded a completed-download import for the
same torrent hash. Both files reported device `2049`, inode `75629196`, and
link count `2`. qBittorrent retained the completed source in upload mode
(`stalledUP`, waiting for peers), with zero uploaded bytes at verification.
Jellyfin was healthy. Its container decoded a 10-second sample of the
imported H.264 video and AAC audio without errors, and the owner confirmed
playback in Jellyfin.

A follow-up Sonarr test grabbed *The Rings of Power* S01E06, “Udûn,”
from Interactive Search. qBittorrent downloaded it under category
`sonarr`, and Sonarr imported it into the existing series library. The
completed file under `complete/tv` and the library file both reported device
`2049`, inode `75629200`, and link count `2`. Bazarr found embedded English
subtitles for the imported episode. The subsequent monitored search
imported the full Season 2 pack. S01E07 was still fetching torrent metadata
at the last check, and all eight Season 3 episodes were monitored.

### Roll back qBittorrent

The deployment backup is `/var/backups/media-arr-qbittorrent.thtm88fq`.
It contains the previous manifests and an app-consistent private archive
of Radarr and Sonarr state. Remove the qBittorrent client from each Arr app
before stopping the project. Restore the previous manifests on the Lenovo.

```sh
set -eu
backup=/var/backups/media-arr-qbittorrent.thtm88fq
sudo -n systemctl stop media-arr.service
sudo -n docker compose -f /opt/media-arr/compose.yaml rm -f qbittorrent
sudo -n install -m 0644 "$backup/compose.yaml" /opt/media-arr/compose.yaml
sudo -n install -m 0644 "$backup/media-arr.conf" /etc/tmpfiles.d/media-arr.conf
sudo -n install -m 0644 "$backup/media-arr.service" /etc/systemd/system/media-arr.service
sudo -n systemctl daemon-reload
sudo -n systemctl start media-arr.service
sudo -n docker compose -f /opt/media-arr/compose.yaml ps
```

Keep the downloads and application state for recovery. Restore the full Arr
archive only if needed, with the stack stopped. It predates the deployment
and restoring it would also rewind later Arr changes.
