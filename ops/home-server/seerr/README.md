# Seerr on the Lenovo

Seerr is the household request portal. It checks Jellyfin for media already
available and sends approved requests to Radarr or Sonarr. The Arr apps retain
their existing downloader, import, and subtitle workflows.

| Component | Location |
| --- | --- |
| Compose manifest | `/opt/seerr/compose.yaml` |
| Private state and SQLite database | `/var/lib/seerr` mounted at `/app/config` |
| Local Web UI | `127.0.0.1:5055` |
| Household Web UI after initialization | `https://home-server.tail26188d.ts.net:8445/` |
| Docker network | `media-arr_default` |
| Jellyfin internal URL | `http://192.168.10.78:8096` |
| Jellyfin playback links | `https://home-server.tail26188d.ts.net:8444/` |

## Install or recreate

Stage the manifest on the Lenovo. Confirm the existing Docker network and
port availability, and use the private tailnet SSH connection.

```sh
sudo -n docker network inspect media-arr_default --format '{{.Name}}'
sudo -n install -d -m 0755 /opt/seerr
sudo -n install -d -m 0700 -o 1000 -g 1000 /var/lib/seerr
sudo -n install -m 0644 compose.yaml /opt/seerr/compose.yaml
sudo -n docker compose -f /opt/seerr/compose.yaml config --quiet
sudo -n docker compose -f /opt/seerr/compose.yaml pull
sudo -n docker compose -f /opt/seerr/compose.yaml up -d --wait --pull never
```

Use the tunnel for first setup from the Mac.

```sh
ssh -N -o ExitOnForwardFailure=yes \
  -o HostName=home-server.tail26188d.ts.net -o HostKeyAlias=192.168.10.78 \
  -L 127.0.0.1:5055:127.0.0.1:5055 home-server
```

Open [Seerr setup](http://127.0.0.1:5055/setup). The owner chooses Jellyfin,
enters the internal URL and signs in with the existing Jellyfin admin account.
Select Movies and Shows, skip the Arr integrations in the wizard, and finish.
Set the Jellyfin external URL in **Settings → Media Server** to the HTTPS
playback URL above. Run a full Jellyfin library scan in Seerr.

On the Lenovo, run the staged integration script to test and configure the
two Arr connections and the default household request permission. The script
reads keys locally and prints only status summaries.

```sh
sudo -n python3 connect-arr.py --apply
sudo -n python3 connect-arr.py
```

Both servers use the existing **1080p Starter** profiles. Radarr uses
`/media/movies/Library` and Sonarr uses `/media/series/Library`. Household
users can request movies and shows. An admin approves each request, which
triggers an automatic search. Review individual permission overrides for
any users added before the defaults were applied.

After initialization, publish the private HTTPS route.

```sh
sudo -n tailscale serve --bg --https=8445 http://127.0.0.1:5055
tailscale serve status
```

Verify the route shows **tailnet only**, then check Jellyfin sign-in,
availability for an existing library title, and a regular user's request
pending approval. Approve one controlled request for shareable media and
check that it reaches the intended Arr app.

## Backup and rollback

Stop Seerr before copying `/var/lib/seerr` to private backup storage. Preserve
the ownership and modes when restoring the state, then start the pinned
Compose service. Keep its configuration and backups on the host or in
encrypted backup storage because they contain service credentials.

Remove only the Seerr route and stop its Compose project to roll back. The
state directory and any requests already passed to the Arr apps persist.

```sh
sudo -n tailscale serve --https=8445 off
sudo -n docker compose -f /opt/seerr/compose.yaml down
```

## Deployment record

On 10 November 2026, Seerr v3.5.1 started healthy on Lenovo loopback.
HTTP probes from inside the container reached Jellyfin, Radarr, and Sonarr.
The owner finished Jellyfin setup and the Movies and Shows scan completed.
Seerr marked Big Buck Bunny available. Radarr and Sonarr passed authenticated
connection tests with their existing 1080p Starter profiles and library roots.
The private 8445 route returned HTTP 200 and Seerr confirmed initialization.
The owner's request for Elephants Dream (2006) was automatically approved.
Seerr added it to Radarr as a monitored movie with the 1080p Starter
profile and correct library root. Radarr completed its automatic search
without grabbing a release. The regular household user's manual approval
flow and a TV request through Seerr into Sonarr remain untested. After the
test, Radarr's Elephants Dream entry was unmonitored to take it off Wanted.

The movie details endpoint returned HTTP 500 for The Two Towers (TMDB
121). The Fellowship of the Ring and Big Buck Bunny returned HTTP 200.
The underlying cause was unconfirmed at closeout. See the
[similar upstream report](https://github.com/seerr-team/seerr/issues/3183).

## Jellyfin link (2026-12-08)

Seerr also joins `jellyfin_seerr`, an internal Docker network created by the
Jellyfin project (no gateway). Jellyfin Enhanced reaches Seerr there at
`http://seerr:5055` so family can request from inside Jellyfin. Seerr is still
published on `127.0.0.1:5055` only and stays tailnet-only. Defaults for new
users: request, auto-approve, view and create issues; quota 10 movies and
6 seasons per 7 days. See [../jellyfin.md](../jellyfin.md#public-access-tvklingbielorg-2026-12-08).
