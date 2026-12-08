# Jellyfin on home-server

Jellyfin 12.4.0 was deployed on the Lenovo on 9 November 2026 as a
separate Docker Compose project. The owner verified Safari playback at home,
including subtitles, and verified Tailscale access from a mobile hotspot.
The HTTPS health endpoint responded on 10 November 2026.

On 13 November 2026, a service restart hit a transient failure to bind the
configured LAN address. Docker left the running container without a network
endpoint or published ports. The container was recreated through
`jellyfin.service` with the existing pinned image; the config, cache, and media
mounts were preserved. Loopback, LAN, and Tailscale health checks returned
HTTP 200, and the application monitor returned Up. The systemd unit now waits
up to 60 seconds for the LAN address before starting Compose.

| Component | Deployment |
| --- | --- |
| Compose file | `/opt/jellyfin/compose.yaml` |
| LAN address startup guard | `/opt/jellyfin/wait-for-address.sh`; waits up to 60 seconds for `192.168.10.78` before Compose starts |
| Image | `ghcr.io/jellyfin/jellyfin@sha256:fea863d0cd9ec445985d9c75fc6ed64e38a1d2766cf0c250a33d553f4fc1b771` |
| Persistent state | `/var/lib/jellyfin/config` mounted at `/config` on the internal SSD |
| Cache | `/var/lib/jellyfin/cache` mounted at `/cache` on the internal SSD |
| Home access | [Jellyfin on the LAN](http://192.168.10.78:8096/), Docker bound to `192.168.10.78:8096` |
| Away access | [Jellyfin over Tailscale](https://home-server.tail26188d.ts.net:8444/), private HTTPS Serve on TCP 8444 forwarding to the second Docker binding, `127.0.0.1:8096` |
| Movies mount | `/srv/home-storage/household/movies` → `/media/movies`, read-only |
| Shows mount | `/srv/home-storage/household/series` → `/media/series`, read-only |
| Transcoding | Intel VA-API on `/dev/dri/renderD128`, with host render group 991 passed to the container; a forced Safari transcode produced frames with the hardware encoder |

The container runs as UID/GID 1000 and uses `restart: unless-stopped`.
Jellyfin uses local user accounts. Tailscale controls access to the private
HTTPS endpoint. Each viewer can have a separate non-admin account with access
to Movies and Shows and independent watch history and subtitle preferences.

## Libraries and artwork

The existing movie files are under `/media/movies/Library`. Configure the
Shows library root as `/media/series/Library` so each show directory sits
directly below the root. Scanning its parent misidentified the intermediate
`Library` directory as a single series.

MediUX artwork is stored alongside the videos as `poster.jpg` or
`poster.png` for movies, shows and seasons, and `<episode filename
stem>-thumb.<extension>` for episodes. The installed batches cover four
Harry Potter films, three Hobbit films, three Star Wars prequels, all four
Avengers films, and the Tintin and Last Ship series and seasons on disk.
Tintin also has 21 episode thumbnails, with the first episode's artwork
used when one file spans two episodes. Its Specials poster was skipped
because there is no Specials folder.

Scan the affected library after adding artwork. If the old image persists,
refresh metadata with **Replace existing images** for the affected item.
Artwork file installation was verified and the owner confirmed the new
artwork displays in Jellyfin.

The Rings of Power (TVDB 367506) uses [willtong93's MediUX set 22457](https://mediux.pro/sets/22457).
The batch added a series poster and backdrop, Season 1 and 2 posters
(including both existing Season 1 folder spellings), and thumbnails for
the 15 episodes present at the time. The S01E07 thumbnail and Specials
poster can be applied when their matching video and folder exist.

Since December 2026 the [curator](../../docs/home-server-curator.md) also adds MediUX covers to titles that have none, using the same file names. It never replaces covers you installed.

## Operations

From the Mac, use the repo's existing SSH and non-interactive sudo procedure.
Confirm the WD filesystem is mounted before recreating Jellyfin. The
Compose media bind mounts have `create_host_path: false`. Systemd also waits
for the fixed LAN address used by the Docker port bindings before starting the
container.

```bash
ssh home-server 'findmnt --mountpoint /srv/home-storage'
ssh home-server 'sudo -n docker compose -f /opt/jellyfin/compose.yaml ps'
ssh home-server 'tailscale serve status'
curl -fsS http://192.168.10.78:8096/health
curl -fsS https://home-server.tail26188d.ts.net:8444/health
```

If restoring just the Jellyfin Serve route, use
`sudo -n tailscale serve --bg --https=8444 http://127.0.0.1:8096`.
Other ports on the node serve other applications.

## Mount-aware startup migration

The [staged Compose manifest](jellyfin/compose.yaml) keeps the deployed image,
bindings and state paths. The [systemd unit](jellyfin/jellyfin.service) owns
startup and stops Jellyfin when the mount unit stops. It checks that exactly
one filesystem is mounted at `/srv/home-storage` and that its UUID and type
match the WD. After reconnecting the drive, verify the mount and start
Jellyfin through systemd.

In a maintenance window, verify the Jellyfin configuration backup and an
isolated restore first. Run these commands on the Lenovo from the staged
`jellyfin/` directory. Record the printed rollback directory.

```bash
set -eu
sudo -n systemctl start home-server-maintenance-preflight.service
sudo -n docker compose -f compose.yaml config --quiet
sh -n wait-for-address.sh
SYSTEMD_UNIT_PATH=/run/systemd/generator: systemd-analyze verify ./jellyfin.service
findmnt --mountpoint /srv/home-storage
rollback=$(sudo -n mktemp -d /var/backups/jellyfin-compose.XXXXXXXX)
printf 'Rollback directory %s\n' "$rollback"
sudo -n install -m 0600 /opt/jellyfin/compose.yaml "$rollback/compose.yaml"
sudo -n install -m 0600 /etc/systemd/system/jellyfin.service "$rollback/jellyfin.service"
if sudo -n test -f /opt/jellyfin/wait-for-address.sh; then
  sudo -n install -m 0600 /opt/jellyfin/wait-for-address.sh "$rollback/wait-for-address.sh"
fi
sudo -n docker compose -f /opt/jellyfin/compose.yaml stop
sudo -n install -m 0644 compose.yaml /opt/jellyfin/compose.yaml
sudo -n install -m 0755 wait-for-address.sh /opt/jellyfin/wait-for-address.sh
sudo -n install -m 0644 jellyfin.service /etc/systemd/system/jellyfin.service
sudo -n systemctl daemon-reload
sudo -n systemctl enable --now jellyfin.service
```

Confirm the systemd unit is active and Compose reports Jellyfin healthy.
Verify the LAN and Tailscale paths, direct playback and a hardware transcode.
During a supervised missing-drive test, verify Jellyfin stays stopped when the
WD is absent, then verify startup and playback after restoring the mount.

To roll back the initial systemd migration, disable and stop `jellyfin.service`,
remove the installed unit, and reload systemd. Restore
`/opt/jellyfin/compose.yaml` from the recorded rollback directory. With the WD
verified and mounted, run
`sudo -n docker compose -f /opt/jellyfin/compose.yaml up -d --pull never`.
Repeat the health and playback checks.

To roll back a later update to the systemd-managed deployment, stop
`jellyfin.service`, restore its unit and any startup guard from the recorded
rollback directory, restore Compose only if it changed, reload systemd, and
start the service. Preserve the existing config, cache, and media bind mounts.

## Hardware decoding

Hardware decoding is enabled for `h264`, `vc1`, `hevc`, `vp9` and `mpeg2video`
in `/var/lib/jellyfin/config/config/encoding.xml` (backup:
`encoding.xml.bak-20261117`). OpenCL tone mapping (`bt2390`) is on for HDR to SDR; the VPP variant is off because the UHD 620 predates it (backup: `encoding.xml.bak-20261117-tonemap`). On 2026-11-17 a 10-bit HEVC HDR
1080p source transcoded to 720p H.264 at about 8.5x real time with 2% CPU for one
stream, and about 17x in total for two to six streams (CPU 32 to 61%, 62 to 69 C).
The same transcode with software decoding reached 6.4x with one stream at 84% CPU
and 96 C. That is roughly 6 streams at 2.8x each, against 2 at 3x each before. With tone mapping and AAC audio, one stream ran at about 10x and three at about 3.8x each. Not tested: 4K sources (none in the library) and burned-in text subtitles, which use a software overlay and will cost more CPU.

## Deferred work
- Confirm whether Jellyfin's persistent configuration and database are
  covered by backups, then test restore coverage. Protect the WD media
  separately from the service state.
- Verify startup ordering and recovery with the WD media mount after a reboot.
- Live TV is deferred. Torrent imports are documented in the [media stack runbook](media-arr/README.md).
