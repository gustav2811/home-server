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

The container runs as the dedicated `jellyfin` user (UID/GID 1500, see Hardening below) and is started by `jellyfin.service`.
Jellyfin uses local user accounts. Tailscale controls access to the private
HTTPS endpoint. Each viewer can have a separate non-admin account with access
to Movies and Shows and independent watch history and subtitle preferences.

## Hardening (2026-12-08)

Prerequisites for later public exposure; nothing is public, no router forward.
Rollback directory on the Lenovo: `/var/backups/jellyfin-hardening.V8pFhj1J`
(`compose.yaml`, `jellyfin.service`, `network.xml` and a stopped-service
`config.tar`).

1. **Network config** (`/var/lib/jellyfin/config/config/network.xml`).
   `LocalNetworkSubnets` = `192.168.10.0/24`, `100.64.0.0/10`, `172.21.0.0/16`
   (media-arr, where Seerr lives) and `172.20.0.1/32`. `KnownProxies` =
   `127.0.0.1`, `172.20.0.1`. Docker NATs everything that comes in through the
   loopback binding or through the host's own address (Tailscale Serve, Seerr)
   to the bridge gateway `172.20.0.1`, so that address must be trusted as a
   proxy (Jellyfin then uses `X-Forwarded-For`, e.g. the tailnet client address)
   and counts as local when no header is present. Before this, an empty list made
   every private range look local. `EnableRemoteAccess` stays `false`; it flips at
   go-live. **Go-live caveat:** a public reverse proxy on the host must set
   `X-Forwarded-For`, otherwise its traffic looks local. The admin account's
   per-user "allow remote access" must be off (done in the dashboard, see PR).
2. **Dedicated user.** [sysusers file](jellyfin/home-server-jellyfin.sysusers.conf)
   installed as `/etc/sysusers.d/home-server-jellyfin.conf` creates `jellyfin`
   (1500:1500). `config` and `cache` were `chown -R` to it; compose uses
   `user: "1500:1500"` with `group_add: ["991"]` for the render node. Media
   stays `gustav:gustav 755`, mounted read-only and readable.
3. **Lockdown.** `cap_drop: [ALL]` and `no-new-privileges:true`
   (verified: `CapEff` 0, `NoNewPrivs` 1; a VA-API `h264_vaapi` transcode inside
   the container still succeeds).
4. **Egress block.** `jellyfin_default` is pinned to `172.20.0.0/16`.
   [jellyfin-egress.nft](nftables/jellyfin-egress.nft), loaded by
   [jellyfin-egress-firewall.service](systemd/jellyfin-egress-firewall.service)
   (installed to `/etc/nftables.d/` and `/etc/systemd/system/`, enabled; ordered
   before Docker) hooks `forward` at priority -10, ahead of Docker's rules, so it
   survives Docker restarts and reboots. It accepts established/related and the
   container's own subnet, then drops new connections to `192.168.10.0/24`,
   `10.0.0.0/8`, `172.16.0.0/12`, `100.64.0.0/10` and `169.254.0.0/16`. Internet
   egress is open. Verified from inside the container: router `192.168.10.1`
   times out, TMDB responds, Docker DNS resolves, media reads work. Container
   to host-own-address traffic is INPUT and is not covered by this table.

Verified live: LAN, loopback and tailnet `/health` return 200; Seerr's server-side
request to `http://192.168.10.78:8096` succeeds; Jellyfin log shows no
`RejectDueToRemoteAccessDisabled` for it.

Rollback: stop `jellyfin.service`; `systemctl disable --now
jellyfin-egress-firewall.service` and remove its unit and nft file; restore
`compose.yaml` and `network.xml` from the rollback directory (or untar
`config.tar` over `/var/lib/jellyfin` for a full state restore, then
`chown -R 1000:1000` if also reverting the user); reload systemd and start
the service. The `jellyfin` user can stay.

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

## Public access: tv.klingbiel.org (2026-12-08)

Family members (no Tailscale) use `https://tv.klingbiel.org`. Design, threat
model and decisions: [docs/family-media-security-model.md](../../docs/family-media-security-model.md),
[docs/family-media-sso-design.md](../../docs/family-media-sso-design.md).

> **Since 1 January 2027 the path below is dead from outside.** The home line
> moved to an ISP that puts it behind carrier-grade NAT (one public address
> shared by many customers), so nothing from the internet reaches the router.
> Visitors now come in through the [relay](#relay-getting-past-carrier-grade-nat).
> The direct path still works on the LAN and is the way back if the home ever
> gets its own public address.

```
Internet (South Africa only) → router TCP 443 → 192.168.10.78:8920
  → nftables inet jellyfin_edge (geo filter, prerouting, before Docker DNAT)
  → edge Caddy container 172.20.0.10:8443 (jellyfin_default)
  → jellyfin:8096
```

| Piece | Where |
| --- | --- |
| Edge Caddy (Caddy 2.11.9 + caddy-dns/cloudflare + caddy-dynamicdns) | [edge/](jellyfin/edge/): `Dockerfile`, `Caddyfile`, `compose.yaml`, `privacy.html`; deployed to `/opt/jellyfin-edge`, `/etc/jellyfin-edge` |
| Edge service | `jellyfin-edge.service`, user `jellyfin-edge` (1501), read-only, `cap_drop: ALL`, no-new-privileges. Covered by the Jellyfin egress block, so it cannot reach the LAN. |
| TLS | Let's Encrypt via ACME DNS-01 (Cloudflare). No port 80; the geo filter never blocks validation. |
| DNS | `tv` A record, DNS only, TTL 5 min, kept current by the edge's dynamic DNS: the home IP, or the relay's address when `/etc/jellyfin-edge/relay.env` exists. |
| Cloudflare token | `/etc/jellyfin-edge/cloudflare.env` (root 0600), zone-scoped to klingbiel.org: DNS Edit, Zone Read. Never in git. |
| Geo filter | [nftables/jellyfin-edge.nft](nftables/jellyfin-edge.nft), `jellyfin-edge-firewall.service`; ZA list from ipdeny, refreshed weekly by `jellyfin-edge-geo-update.timer`, cached in `/var/lib/jellyfin-edge/`. Fails closed (empty set drops everything except the LAN). Manual extras: `nft add element inet jellyfin_edge allow_v4 { a.b.c.d }` (not persistent). |
| Router (TP-Link EX511) | NAT Forwarding → Virtual Servers: `jellyfin-edge` TCP 443 → 192.168.10.78:8920. UPnP **off**. |

**Edge rules.** Only `tv.klingbiel.org` is served (scans by IP get no
certificate). Returns 403 for password login (`/Users/AuthenticateByName`,
`/Users/{id}/Authenticate`), forgot-password and `/Startup`, case-insensitive and
under any prefix such as `/emby/`, and for any path containing whitespace or a
control character. Each refusal is tagged `edge_block` in the access log;
fail2ban (jail `jellyfin-edge`, [edge/fail2ban/](jellyfin/edge/fail2ban/))
bans an IP after 5 in 10 minutes, for an hour and longer for repeat offenders,
by adding it to the `f2b_v4` set in the edge's nft table and putting a file named
after it in `/var/lib/jellyfin-edge/bans`, which the edge checks on every request
(the firewall can't see a visitor who comes through the relay). Serves `/privacy` for the Google OAuth consent
screen. Jellyfin does **not** trust forwarded headers from the edge (it is not
in `KnownProxies`), so every request through the edge is remote, even with a
forged `X-Forwarded-For`. Real client IPs are in the edge log
(`docker logs jellyfin-edge-edge-1`, or `journalctl CONTAINER_TAG=jellyfin-edge`).

**Jellyfin settings.** `EnableRemoteAccess` true. Only `gustav-admin` is an
administrator, and it has per-user remote access off: admin works from the LAN
(`http://192.168.10.78:8096`) or tailnet (`:8444`) only. Everyday and family
accounts are non-admin, hidden from the login page, libraries Movies, Shows and
Collections, 20 Mbit/s internet bitrate limit, downloads on. Metadata is not
saved into the (read-only) media folders.

**SSO.** Cloudflare Access SaaS OIDC app "Klingbiel TV" (Google + one-time PIN,
policy `Family` = email allowlist). Jellyfin plugin SSO-Auth **K0lin 5.1.1**,
pinned (auto-update off in its `meta.json`). Since 10 Dec the installed
`SSO-Auth.dll` is v5.1.1 **plus upstream PR #80** (k0lin/jellyfin-plugin-sso,
"use NativeShell device ID on the SSO callback page"), built locally with the
.NET 10 SDK: without it the Jellyfin Android app hangs on "Logging in..."
after Google sign-in, because the callback page waits for `_deviceId2`, which
only browsers write. The original DLL is in
`/var/backups/sso-android-fix-2026-12-10/`. When upgrading the plugin, check
that PR #80 (or an equivalent fix) is in the release, or reapply it.
Provider `cloudflare`: username
claim `email`, `DoNotLoadProfile` on (Cloudflare's userinfo has no `sub`),
`SchemeOverride` https, no admin roles, so an SSO login always removes admin.
`CanonicalLinks` map each allowlisted email to its pre-created account, so
usernames are first names. The client secret lives only in the plugin config
(rotate it in Cloudflare and re-post the provider if it leaks). Login button:
Branding → login disclaimer, a form to `/sso/OID/start/cloudflare`.

**Requests.** Jellyfin Enhanced 12.19 calls Seerr server-side at
`http://seerr:5055` over `jellyfin_seerr` (internal Docker network, no gateway,
172.29.0.0/24; only Jellyfin and Seerr are on it). Seerr stays tailnet-only.
Seerr defaults: request + auto-approve + issues, quota 10 movies and 6 seasons
per 7 days. Jellyfin Enhanced auto-imports new Jellyfin users into Seerr. Its "view in Seerr"
link is off (Seerr is tailnet-only, so it would be a dead link for family).
Seerr sends Radarr and Sonarr the `1080p Starter` profile. Every household
request shows up as a card in the curator's Telegram chat. The card is edited
as the request moves on, and requests that need approval carry Approve and
Decline buttons. Seerr's webhook agent posts to a local doorbell, which triggers
the curator, and nothing in the payload is trusted (see
[the curator doc](../../docs/home-server-curator.md)). Seerr's other
notification agents stay off, and ntfy is for critical alerts only.

**Home.** Netflix-style rows from Home Screen Sections 3.0.4 + Collection Sections
2.3.11, on for everyone: Continue Watching / Next Up, Picked for You (each viewer's
curator playlist), Top 10 Series / Films (curator collections, rebuilt nightly by
rule, `curator.py top-ten`), Because You Watched, new films and series, staff picks,
Hidden Gems, Collections, My Media. The editorial theme, billboard and the Harry
Potter event (countdown, house colours, Sorting Hat, Snitch, snow, Lumos; 24 Dec
to 7 Feb) are [home/klingbiel-home.js](jellyfin/home/klingbiel-home.js), injected
by the JavaScript Injector; who gets them is baked in by
[install-home.py](jellyfin/install-home.py) (`--rollout <user ids>` or `all`,
`--rows-everyone`, `--event-early <ids>`, `--remove`; released with `--rollout all` on
10 Dec). It also installs [home/klingbiel-signin.js](jellyfin/home/klingbiel-signin.js)
for signed-out visitors: on `tv.klingbiel.org` only, the sign-in page hides the
username/password form (the edge refuses it anyway) and leads with Sign in with
Google and Quick Connect. The event's HBO art is fetched onto the edge by
[edge/fetch-event-art.sh](jellyfin/edge/fetch-event-art.sh) and is not in the repo.
Gotchas: new Collection Sections rows and changed admin-locked rows need a Jellyfin
restart; HSS's per-user on/off switch is ignored on Jellyfin 12 (it calls
`userSettings.getData()`), so only the global switch counts; HSS's own Top Ten row
is not registered in 3.0.4; for repeatable rows (Because You Watched, Genre)
"lower/upper limit" is how many copies of the row to show, not items. Preview
another moment in a browser with `localStorage['kt-now'] = '2026-12-24T20:00+02:00'`.

**Delete requests.** Film and series pages in the web client (and the Android
app) have a **Delete** button: one tap, then a confirm. It is
[delete-button.js](jellyfin/delete-button.js), injected for signed-in users by the
JavaScript Injector plugin (4.2.0.0, n00bcodr repository) and installed with
`sudo python3 install-delete-button.py` (run it, restart Jellyfin, run it again;
`--remove` takes the script out). The button files the same Seerr issue as
Jellyfin Enhanced's Report issue (type Other, with "delete" in the message),
which also still works. Native apps (Swiftfin, Wholphin) don't run injected
scripts, so they only have Report issue where it exists. The curator turns it
into a Telegram card and has Seerr delete the title 24 hours later unless the
owner taps Keep. A typed report that says more than "delete", such as "please
remove the swearing", has no timer and waits for the owner (see [the curator doc](../../docs/home-server-curator.md)).
Jellyfin itself still cannot delete: the media folders are read-only to it.

### Runbook

- **Admin API access:** create a temporary key in Dashboard → API Keys, keep
  it in a root-only file on the server while working, revoke it afterwards
  (the 8 Dec deploy key was revoked).
- **Add a person:** add the email to the Access policy `Family`; create the
  Jellyfin user (random password nobody knows) with the family policy; add a
  `CanonicalLinks` entry email → user id via `POST /sso/OID/Add/cloudflare`
  (fetch with `GET /sso/OID/Get` first, change, post back). Without a link, the
  first SSO login creates a user named after the email.
- **Clients:** web and the official Jellyfin Android app show "Sign in with
  Google". Native apps (Wholphin, Swiftfin) use Quick Connect: the new device
  shows the code, a signed-in phone enters it under Settings → Quick Connect.
- **Offboard:** remove the email from `Family`, disable the Jellyfin user (this
  revokes its devices), delete the Seerr user.
- **Incident switch:** `sudo systemctl stop jellyfin-edge.service`. It closes the
  relay and the direct path together; Jellyfin is then LAN/tailnet only.
- **Unban someone:** `sudo fail2ban-client set jellyfin-edge unbanip <ip>`. Through
  the relay, devices at home arrive with the ISP's shared address, so they can be
  banned too.
- **Checks:** from outside, `POST /Users/AuthenticateByName` must return 403;
  a non-allowlisted Google account must be refused by Cloudflare;
  `sudo nft list chain inet jellyfin_edge edge` shows accepts and drops.

## Relay: getting past carrier-grade NAT

Status: **live since the evening of 1 January 2027.** `tv` points at the relay, and the
owner played video on a phone over mobile data. Checked from outside the same
evening: nine of nine South African home and business providers could connect,
and Germany and the US could not. Not done yet: step 4 of
[the checks](#switch-over-and-verify), and a real run of
[the way back](#roll-back).

```
family device → relay (Johannesburg) :443, South Africa only
  → Tailscale → home-server:8921 (Tailscale Serve, TCP)
  → 127.0.0.1:8921 → edge Caddy :8444 → jellyfin:8096
```

The address, port, certificate and sign-in stay the same, so family devices need
no change. The relay only passes encrypted traffic on. HTTPS still ends at home.

| Piece | Where |
| --- | --- |
| Relay config and setup | [jellyfin/relay/](jellyfin/relay/): `setup.sh`, `haproxy.cfg`, firewall `jellyfin-edge.nft` and its unit. The South Africa list script and timer are the home ones. |
| Home side | [deploy/jellyfin-relay-home.sh](deploy/jellyfin-relay-home.sh): `prepare`, `switch <ip>`, `back`, `remove` |
| Tailnet policy | `tag:media-edge` may open `home-server:8921` and nothing else (private repo `tailnet-policy`) |
| Server | Vultr, Johannesburg, Cloud Compute 1 vCPU / 1 GB, Ubuntu 26.04 LTS. $5 a month plus 15% VAT, billed by the hour until it is **destroyed** (stopping it does not stop the bill). |
| Relay's address | Only in `/etc/jellyfin-edge/relay.env` on home-server, never in this repo |

**Why a plain pass-through.** The [first idea](../../docs/family-media-security-model.md#variant-a-vps-relay-instead-of-a-port-forward)
was to run the edge on the rented server and let it reach Jellyfin over
Tailscale. That puts the certificate, every family session and a Cloudflare token
that can edit the whole domain's DNS on a rented machine. It would also make
visitors look local to Jellyfin, which counts tailnet addresses as the home
network. That switches off Jellyfin's own rule that the admin account can't sign
in remotely, leaving only the edge's password block.

**What moves where.**

- The South Africa filter runs on the relay, because only the relay sees the real
  packets. The home copy still guards the direct path.
- The relay sends each visitor's real address ahead of the encrypted stream (the
  PROXY protocol). The edge believes it only on `:8444` and only from Docker's
  gateway, so its log and fail2ban keep seeing real addresses.
- Certificate renewal doesn't change: it uses DNS, not the public port.

**If the relay is broken into**, the attacker sees who connects, when and how much,
can cut the service, and can send the edge requests with made-up visitor
addresses. They get what any South African visitor gets: the sign-in page, with
password login refused. They can't read traffic, reach anything else at home, or
change DNS. One gap is closed by a DNS record: whoever controls the address `tv`
points at could ask Let's Encrypt for their own certificate. This `CAA` record on
`tv`, added in Cloudflare on 1 January 2027, limits that to people who can edit
our DNS: `0 issue "letsencrypt.org;validationmethods=dns-01"`.

Cloudflare says it may add `CAA` answers of its own, which its dashboard doesn't
show. A plain `letsencrypt.org` among them would undo the limit. This should print
that one line and nothing else:
`dig +short CAA tv.klingbiel.org @anderson.ns.cloudflare.com`.

### Set up

The tailnet policy change must be merged first, or the tag doesn't exist. The
relay accepts the same SSH key as home-server, added when the server was ordered;
`KEY` below is `~/.ssh/id_ed25519_home_server`.

Do steps 1 and 2 in one sitting. Until step 2, SSH stays open for setup, with keys
only: to South Africa once the country list has loaded, to every country if it
hasn't (the script warns). A reboot closes it.

**Locked out?** Use the provider's web console (Vultr: open the server, View
Console) and sign in as root with the password shown on the server's page. That
works whatever the firewall does. Run `setup.sh` again there; it reopens SSH.

```bash
# 1. Relay (from the repo root on the Mac). Prints a Tailscale link; the owner opens it and approves.
git archive HEAD ops/home-server | ssh -i $KEY root@<relay ip> 'mkdir -p /root/home-server && tar x -C /root/home-server'
ssh -t -i $KEY root@<relay ip> /root/home-server/ops/home-server/jellyfin/relay/setup.sh

# 2. Close SSH to the internet. Must run over Tailscale; home-server is the way in.
ssh -i $KEY -J home-server root@<relay 100.x address> /root/home-server/ops/home-server/jellyfin/relay/setup.sh --lock-ssh

# 3. Home side. Nothing public changes yet.
git archive HEAD ops/home-server | ssh home-server 'mkdir -p ~/relay-src && tar x -C ~/relay-src'
git archive --prefix=base/ 0a69728:ops/home-server/jellyfin edge | ssh home-server 'tar x -C ~/relay-src'
ssh home-server 'sudo -n ~/relay-src/ops/home-server/deploy/jellyfin-relay-home.sh prepare ~/relay-src'

# 4. Relay check: everything "ok", and the last line says "via <ip>:<port>", not "via DERP".
ssh -i $KEY -J home-server root@<relay 100.x address> /root/home-server/ops/home-server/jellyfin/relay/setup.sh --check
```

### Switch over and verify

```bash
ssh home-server 'sudo -n ~/relay-src/ops/home-server/deploy/jellyfin-relay-home.sh switch <relay ip>'
```

`switch` first makes real requests through the relay, and leaves DNS alone if
Jellyfin doesn't answer or password login isn't refused. Then it points `tv` at
the relay. Devices follow within about 5 minutes. Then check:

1. On a phone with Wi-Fi off, `https://tv.klingbiel.org` opens, sign-in works and
   a film plays.
2. The edge log shows the phone's own address, not `172.20.0.1`:
   `sudo journalctl CONTAINER_TAG=jellyfin-edge --since -5min -o cat | grep -o '"client_ip":"[^"]*"' | sort | uniq -c`
3. From outside, `POST /Users/AuthenticateByName` returns 403 (the loop in the
   [security checklist](../../docs/family-media-security-model.md#verification-checklist-run-before-go-live-and-after-any-network-change)).
4. Once it has worked for a day, disable the router's `jellyfin-edge` virtual
   server. Keep the entry for the way back. The home nftables rules stay as they
   are: they cost nothing and close that port if the forward returns.

### Roll back

`jellyfin-relay-home.sh back` points `tv` at the home address again, within about
5 minutes. That only helps if the home has its own public address. While it
doesn't, a broken relay is fixed or replaced, not rolled back. To undo the home
changes as well, restore the files from `/var/backups/jellyfin-relay/<time>/`.

### Remove the relay (the home has a public address again)

1. Enable the router's `jellyfin-edge` virtual server.
2. Run `jellyfin-relay-home.sh remove`, then test from a phone on mobile data.
3. **Destroy** the server at the provider, delete `media-relay` in the Tailscale
   console, and revert the policy change.

### Keep it running

It updates itself and restarts at 04:30 when an update needs it.

**Traffic.** Vultr counts outgoing traffic only. The plan includes 1 TB a month and
the account another 2 TB; beyond that it costs $0.01 per GB. Measured on 1 January
2027:

| | |
| --- | --- |
| Through `tv.klingbiel.org`, 9 December to 1 January | 31 GB, everyone together |
| 1080p files in the library | 2.8 GB an hour typical, 10 GB an hour the largest |
| 4K files in the library | none; expect roughly 10 to 30 GB an hour if that changes |

**Devices at home that use this name** go out to the relay and back, so the home
line carries the film twice, once in each direction. They do use it: 4 GB of the
31 GB came from the home's own address, nearly all of it the Jellyfin app on an
Apple device on one day. The largest file needs about 22 Mbit/s each way on a
150/150 line, so this is fine today. 4K would make it worth avoiding: use the
server's LAN address in the app at home.

*Optional later, not built:* a home-only DNS answer that sends
`tv.klingbiel.org` straight to the home server. DNS alone is not enough, because
the edge listens on LAN port 8920 and another service already has LAN port 443.

**Who gets refused.** The country list goes by where an address is registered, not
where the computer is. Servers in South Africa run by foreign companies (Amazon,
Oracle) are turned away, so someone on a VPN may be too. To let in one address,
for example someone abroad, add it on the relay:
`nft add element inet jellyfin_edge allow_v4 { a.b.c.d }` (gone after a reboot).
