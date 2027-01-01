# Family media access: security model

Status: design, 8 December 2026. Nothing in this design has been applied.
Companion to the [rollout plan](family-media-access-plan.md).

> **Revision, 1 January 2027:** the home line moved to another ISP and is now
> behind carrier-grade NAT, so the router port forward below no longer works from
> outside. The way in is now a small relay server, live since that evening. See
> [the variant](#variant-a-vps-relay-instead-of-a-port-forward) and the
> [runbook](../ops/home-server/jellyfin.md#relay-getting-past-carrier-grade-nat).

> **Revision, 8 December:** the design moved to *one app, one hostname*.
> Only Jellyfin is published. Seerr stays tailnet-only, and Jellyfin reaches it
> server-side through a Seerr proxy plugin (Jellyfin Enhanced or the Moonfin
> plugin). This removes the gated zone below: Cloudflare Access, `cloudflared`
> and the `seerr-edge` network. The plugin's Seerr API key becomes a Jellyfin
> secret, which is one more reason the Jellyfin container hardening matters. The
> exposed-zone and private-zone analysis is unchanged.

## What we're protecting, and from whom

This is a household media server, not an enterprise system. The data that goes
public is low-sensitivity: films, watch history, and a list of requests. What
actually matters is **the home server itself and the home network**: Home
Assistant (door, cameras, power), the Arr stack and its downloader credentials,
backup credentials (R2, age keys), and the owner's admin access.

| Asset | Sensitivity | Goes public? |
| --- | --- | --- |
| Media files, watch history, request list | Low | Through Jellyfin and Seerr, authenticated |
| Jellyfin and Seerr accounts | Low–medium (a passphrase per person) | Yes, the login surfaces |
| Home Assistant, Beszel, diagnostics, SSH | **High** | **Never.** Tailnet only |
| Radarr, Sonarr, Prowlarr, qBittorrent, Proton WireGuard key | **High** | **Never.** Loopback or Docker network only |
| R2, age, Healthchecks and Sentry credentials | **High** | **Never** |
| Cloudflare account (DNS for `klingbiel.org`, Access, Tunnel) | **High.** It now controls email routing and the login gate | Protect with strong MFA |
| Owner's Google Workspace (`@klingbiel.org`) | **High.** Tailscale login and email | Unchanged |

**Threats in scope:**
- Internet-wide scanners and bots: credential stuffing, known Jellyfin bugs.
- A weak or reused family password.
- A family member's Google account being compromised.
- Owner misconfiguration ("being dumb").

**Out of scope:**
- A targeted, well-funded attacker.
- A compromised family device or ISP.
- Denial of service against the home IP. This is accepted: the server simply
  becomes unavailable.

**Design rule:** anything public is either behind Google login (Cloudflare
Access) or is Jellyfin alone. If Jellyfin is fully compromised, the attacker
should be stuck in a container that can't see the rest of the house.

## Architecture

```
                         INTERNET
   ┌─────────────────────────┴──────────────────────────┐
   │                                                    │
requests.klingbiel.org                         tv.klingbiel.org
(Cloudflare proxied)                           (DNS only → home public IP)
   │                                                    │
Cloudflare Access                               Router: WAN 443 → 192.168.10.78:8920
 Google login + email allowlist                 (the only port forward; UPnP off)
   │                                                    │
Cloudflare Tunnel (outbound-only)               nftables: allow South Africa only,
   │                                             fail2ban bans, rate limit
   ▼                                                    ▼
┌──────────────────────────── home-server (Lenovo) ─────────────────────────────┐
│                                                                               │
│  [net: seerr-edge]                        [net: jellyfin-edge]                │
│  cloudflared ──► seerr:5055               caddy-edge ──► jellyfin:8096        │
│                    │                                       │                  │
│  [net: media-arr]  │  Arr API keys                         │ read-only media  │
│  seerr ──► radarr/sonarr                    jellyfin: no LAN egress           │
│                                                                               │
│  Tailnet only (unchanged): SSH, Home Assistant, Beszel, diagnostics,          │
│  Jellyfin and Seerr admin via Serve :8444 / :8445                             │
└───────────────────────────────────────────────────────────────────────────────┘
```

There are three zones:

1. **Gated zone (Seerr).** Reachable only after Cloudflare Access has checked a
   Google identity against the allowlist. There's no inbound port. The tunnel is
   an outbound connection from the Lenovo to Cloudflare.
2. **Exposed zone (Jellyfin).** Reachable by anyone in South Africa who knows
   the hostname, up to Jellyfin's own login screen. This is the one real attack
   surface.
3. **Private zone (everything else).** Unchanged: tailnet and LAN only, no
   public route.

## Login and auth flows

### Identities

| Who | Identity provider | Used for |
| --- | --- | --- |
| Family (6) | Their own Google (Gmail) account | Getting past Cloudflare Access to Seerr |
| Family (6) | Jellyfin local account, owner-created, passphrase | Jellyfin apps, Seerr sign-in |
| Family TVs | Jellyfin device token, issued via Quick Connect | Watching on the TV |
| Owner and Cara (daily use) | Google + **non-admin** Jellyfin accounts | Same as family |
| Owner (admin) | Jellyfin admin account, **remote login disabled** | Admin work over the tailnet only |
| Owner (infrastructure) | `@klingbiel.org` Google with a passkey or security key | Cloudflare, Tailscale, Google Workspace |

### Seerr (phone browser)

1. The person opens `https://requests.klingbiel.org`.
2. Cloudflare Access redirects to Google. Google proves the identity, and Access
   checks the email against the **Family** list. Not on the list → blocked at
   Cloudflare, and the request never reaches the house.
3. Access sets a session cookie for that hostname, valid for 30 days.
4. Cloudflare sends the request down the tunnel with a signed Access token.
   `cloudflared` is set to **verify that token** (the `access.required` and
   `audTag` settings), so even a misrouted request without one is rejected.
5. Seerr shows its own sign-in. The person enters their Jellyfin username and
   passphrase. Seerr checks them against Jellyfin over the internal network and
   creates its own session.

That's two factors of a sort: Google, then the passphrase. Seerr permissions:
**Request** only, plus quotas. Only the owner is a Seerr admin.

### Jellyfin (TV and phone app)

1. The app connects to `https://tv.klingbiel.org` with a Let's Encrypt
   certificate.
2. On a **phone**, the person signs in with username and passphrase. The app
   stores a device token from then on.
3. On a **TV**, the person chooses Quick Connect and the TV shows a 6-digit code.
   They approve it on their already signed-in phone, and Jellyfin issues the TV
   its own device token.
4. Device tokens last until revoked (Dashboard → Devices). Revoking a TV or
   disabling a user cuts access immediately.

There's no MFA on Jellyfin. That's the accepted weak point, offset by fail2ban,
the geo filter, per-user lockout, long passphrases, and the fact that a stolen
family account can only watch films.

### Admin

- The Jellyfin admin account has **"Allow remote connections" turned off**.
  Jellyfin decides what's local using the LAN networks list: `192.168.10.0/24`,
  `100.64.0.0/10` (tailnet), and the `media-arr` Docker subnet so Seerr's
  server-side login check still works. The edge Caddy's subnet is **not** on the
  list.
- The edge Caddy **replaces** any `X-Forwarded-For` header a client sends.
  Caddy's default, with no trusted proxies set, ignores the client-supplied
  value. Jellyfin trusts only the edge Caddy and `127.0.0.1` (Tailscale Serve)
  as known proxies.
- **This is not fail-safe by default.** Today `LocalNetworkSubnets` is empty,
  so Jellyfin treats *every* private range as local, including the
  `172.16.0.0/12` Docker bridges. If the edge Caddy is added before the subnets
  are set explicitly, every internet visitor arrives from a `172.x` address and
  looks local, and the admin login would be reachable from the internet. So set
  `LocalNetworkSubnets` and `KnownProxies` **before** the router forward goes
  live, and keep the edge Caddy's subnet off the local list.
- The global `EnableRemoteAccess` is currently `false`. That's why Jellyfin
  works only from the LAN and through Serve today. It has to become `true` for
  family access, and the admin user's own remote-access setting stays off.
- The owner uses Jellyfin and Seerr admin over `:8444` and `:8445` on the
  tailnet, exactly as today.

## Controls, layer by layer

| Layer | Control | Stops |
| --- | --- | --- |
| Cloudflare account | Passkey or security-key MFA. API tokens scoped per zone. Tunnel token stored root-only on the host (gitignored, never in the repo). | DNS hijack or the login gate being removed |
| DNS | `requests` proxied (orange cloud), `watch` DNS-only. CAA record allowing only Let's Encrypt and Cloudflare's CAs. DNSSEC on. | Certificate misissue, spoofed DNS |
| Router | **One** forward: WAN 443 → `.78:8920`. **UPnP off.** Remote management off (already). | Accidental exposure of anything else |
| Host firewall | Docker-published ports bypass UFW, so rules go in the `DOCKER-USER` chain. Port 8920 from the internet is allowed only from a South African IP set (refreshed weekly) and not from the fail2ban ban set. | Most of the world's scanners; brute force |
| Edge proxy | A separate Caddy, with only `tv.klingbiel.org` defined and every other host or SNI dropped. Request size and time limits. Access log in JSON for fail2ban. | Host-header tricks, reaching other services |
| Jellyfin app | Non-admin family users, admin remote login off, per-user lockout after failed attempts, remote bitrate cap, Quick Connect on, DLNA and auto-discovery off. | Account takeover leading to admin; LAN noise |
| Jellyfin container | **Move from UID 1000 to a dedicated unprivileged UID.** UID 1000 is `gustav`, who is in the `sudo` and `lxd` groups, and `lxd` membership is root-equivalent. Media stays **read-only** (it's world-readable `755`, so no permission changes are needed). Give the new UID ownership of `/var/lib/jellyfin`. No Docker socket. Add `no-new-privileges` and `cap_drop: ALL` (neither is set today). **Egress block in `DOCKER-USER`** from `jellyfin_default` (`172.20.0.0/16`) to `192.168.10.0/24` and other private ranges; internet stays allowed for metadata. | An RCE pivoting to the router, LAN devices, or the owner's account |
| Seerr path | `cloudflared` on its own `seerr-edge` network, which only Seerr shares. It can't reach the Arr apps or qBittorrent. Seerr keeps `cap_drop: ALL`. | A tunnel compromise reaching the Arr stack |
| Updates | The existing image review timer covers Jellyfin, Seerr, Caddy and `cloudflared`. Apply Jellyfin security releases within days, not months. | Known bugs |
| Monitoring | Healthchecks on `tv` from outside, and Marvin or ntfy alerts on fail2ban spikes and new Jellyfin devices. | Silent compromise; silent outage |
| Kill switch | One documented command stops `caddy-edge` and `cloudflared`. That returns the server to tailnet-only in seconds. | A bad day |

## What an attacker can do in each scenario

| Scenario | Likelihood | What they get | Blast radius |
| --- | --- | --- | --- |
| Bot scans `tv.klingbiel.org` | Certain (from inside South Africa) | Jellyfin's login page and public endpoints (server name, version, branding) | None beyond that information |
| Brute force on a family account | Low; fail2ban and lockout make it slow | Can watch films as that person | Revoke the device, reset the passphrase |
| Brute force on the admin account | Blocked: admin can't log in remotely | — | — |
| Family member's Google account phished | Low | Can reach Seerr's sign-in, still needs the passphrase | At worst, junk requests within the quota |
| **Unpatched Jellyfin RCE** (the main residual risk) | Low but real; Jellyfin has a history of path-traversal and authorization bugs | A shell as the dedicated Jellyfin UID inside the container. Can read the media (read-only) and Jellyfin's config, including user password hashes and its API keys. Has internet egress. | **Can't** reach LAN devices, Home Assistant, the Arr apps, the Docker socket or host secrets. Recovery: rebuild the container from its pinned image, restore the config backup, rotate passphrases. |
| Container escape after an RCE | Very low (needs a kernel or runtime bug too) | Host as the Jellyfin UID: no sudo, no `lxd`, no access to home directories | Contained, **provided the UID change is done**. Under today's UID 1000 the attacker would hold `gustav`'s `lxd` membership, which is effectively root. |
| Cloudflare account takeover | Very low with a passkey | DNS, email routing, the Access gate | Serious for email; low for the server, because the tunnel only reaches Seerr |
| Owner mistake (wrong forward, UPnP left on, a new service bound to the wrong IP) | **The most likely one** | Whatever got exposed | Caught by the external port scan in the checklist below, run after every network change |

## How secure is this, honestly

- **Better than the typical homelab Jellyfin setup.** Most people forward port
  8096 to a container with admin login open, LAN access and no rate limiting.
- **Seerr** sits behind Google identity at Cloudflare's edge. Nothing in the
  house is reachable until Google has said yes and the email is on your list.
  That's effectively the same model companies use for internal tools.
- **Jellyfin** is the one honest exposure. Its realistic worst case is that
  someone watches your films or reads watch history. The admin account isn't
  reachable from the internet, and the container can't reach the rest of the
  house. The thing that would make this dangerous is **falling behind on Jellyfin
  updates**, so keep the update loop tight.
- **The private zone doesn't change.** Home Assistant, the Arr stack, SSH and
  backups gain no new path from the internet.

The biggest risk is a future configuration change, not an attacker. That's why
the external scan below is part of every change, not a one-off.

## Moving `klingbiel.org` to Cloudflare

Current records, read from public DNS on 8 December:

| Record | Value | Note |
| --- | --- | --- |
| `MX @` | `1 smtp.google.com` | Google Workspace mail. **Must be copied exactly.** |
| `TXT @` | `v=spf1 include:_spf.google.com ~all` | SPF |
| `TXT google._domainkey` | DKIM key (long) | Cloudflare's import scan can miss it. Copy it by hand. |
| `TXT _dmarc` | `v=DMARC1; p=none;` | Consider `p=quarantine` later |
| `A @`, `www` | Squarespace (`198.185.159.x`, `198.49.23.x`, `ext-sq.squarespace.com`) | **Not Vercel.** Confirm whether the apex should point at the Vercel dashboard or stay on Squarespace. |
| Vercel dashboard | Not found under `dashboard`, `app` or `home` | Find its hostname in the Vercel project settings |

Steps:

1. Add the zone to Cloudflare (Free plan) and review the imported records
   against the table above and the Google Cloud DNS console, which has the full
   list, including any Google site-verification TXT records.
2. Set **Vercel records to DNS-only** (grey cloud), as Vercel recommends, and
   Workspace records are always DNS-only.
3. Lower TTLs at the old provider a day ahead. Switch the nameservers at the
   registrar.
4. Verify: send email in and out (check DKIM passes in the headers), load the
   Vercel dashboard, then turn on DNSSEC at Cloudflare and add the DS record at
   the registrar.
5. Only then add `requests` and `watch`.

## Verification checklist (run before go-live and after any network change)

From **outside** the house (phone hotspot, plus a non-South-African vantage
point such as a VPN on the Mac or an online port scanner):

- [ ] `nmap -Pn -p- <home public IP>` from a South African vantage point shows
      **only 443**. From abroad, it shows nothing.
- [ ] `https://tv.klingbiel.org` → Jellyfin login. Any other `Host` or SNI
      sent to the IP → the connection is dropped.
- [ ] The admin account login at `watch` is **refused**. The same login with a
      forged header (`X-Forwarded-For: 192.168.10.5`) is also refused.
- [ ] The edge password block can't be bypassed with a trailing character.
      Each of these must return **403** (a 401 means the request reached
      Jellyfin's login handler; see the 9 Dec 2026 pentest):
      ```bash
      for s in '' %20 %09 %2e; do curl -s -o /dev/null -w "%{http_code} $s\n" \
        -XPOST -H 'Content-Type: application/json' -d '{}' \
        "https://tv.klingbiel.org/Users/AuthenticateByName$s"; done
      ```
- [ ] Ten bad passwords → the source IP is banned (check `nft list set`).
- [ ] `https://requests.klingbiel.org` with a Google account **not** on the
      list → Cloudflare denies it. With a listed one → Seerr sign-in.
- [ ] Inside the Jellyfin container:
      `curl -m3 http://192.168.10.1` (router) and
      `curl -m3 http://192.168.10.78:8123` (Home Assistant) **fail**;
      `curl https://api.themoviedb.org` succeeds.
- [ ] Inside the `cloudflared` container: `radarr:7878` and `qbittorrent`
      **don't resolve or don't connect**; `seerr:5055` connects.
- [ ] Router: UPnP off, a single forward listed.
- [ ] The kill switch works and returns the server to tailnet-only.

## Live diagnostic, 8 December 2026

Run remotely over Tailscale SSH with the owner's sudo session. Everything was
read-only, apart from HTTP probes from inside the Jellyfin container and a
throughput test to Cloudflare.

### Addresses and path

| Item | Observed | Consequence |
| --- | --- | --- |
| Public IPv4 | The home public IPv4 (redacted; the repo is public), seen identically by the internet, the router's UPnP gateway (`ExternalIPAddress`) and Tailscale netcheck. | **No carrier-grade NAT** on this date, so a port forward worked. **No longer true since 1 January 2027:** after an ISP change the router's own address is in `100.64.0.0/10` and the public address is shared. The relay variant is needed. |
| IP stability | Unknown. Residential fibre addresses are usually dynamic. | Run a small DDNS updater that updates the `tv` A record through a Cloudflare API token scoped to that one zone's DNS edits |
| Public IPv6 | None. The Lenovo has only `fd00::` (ULA) and link-local addresses. The router has IPv6 disabled. | No IPv6 path that skips the router's NAT |
| LAN | Wired `enx00e04c295520` = `192.168.10.78` (primary). Wi-Fi `wlp107s0` = `192.168.10.79` (backup). Gateway `192.168.10.1`. | The forward goes to `.78` |
| Tailscale | Direct UDP, `MappingVariesByDestIP: false` (easy NAT), nearest DERP relay Johannesburg at 41 ms | Admin plane unaffected |
| Upload throughput | Four parallel uploads to Cloudflare at about 8–14 MB/s each, roughly **250–300 Mbit/s** in total (Tuesday 11:30, single sample) | Bandwidth isn't the limit. The transcoder is, at about 6 concurrent 1080p transcodes. Cap family at about 10 Mbit/s each and limit simultaneous transcodes. |

### Current exposure

| Check | Result |
| --- | --- |
| External TCP probe of the public IP from a mobile network (ports 22, 443, 1900, 5055, 8096, 8123, 8443, 8920, 18555, 32400) | All closed or filtered. **Nothing is exposed today.** |
| Ports 80 and 8080 from the same network | Showed as "open", but **false positives**: the mobile carrier transparently proxies 80 and 8080, and unroutable test addresses `192.0.2.10` and `203.0.113.77` also showed "open". For future external scans, use a non-mobile vantage point or include a control address. |
| UPnP on the router | Enabled. The only mapping is `UDP 30289 → .78:41641 tailscale-portmap`. Turn UPnP off when the deliberate forward is added. Tailscale still connects directly without it, because the NAT is the easy kind. |
| Router port forwards | None (2026-11-09 screenshot). The UPnP table agrees. |
| Tailscale Serve | 13 routes, all **tailnet only**. Funnel isn't in use. |
| SSH | Key-only, root login off. Listens on all addresses, but it isn't forwarded. |
| UFW | Default deny inbound. Allows the LAN `/24` on both interfaces and everything on `tailscale0`. |
| `DOCKER-USER` chain | **Empty**: no container egress controls |
| Published Docker ports | All `127.0.0.1` except Jellyfin `192.168.10.78:8096`. Host-network containers: Caddy (LAN), AdGuard, Home Assistant, the Beszel agent. `go2rtc` (Home Assistant) listens on `*:18555`, LAN only via UFW. |

### Container isolation, tested from inside Jellyfin

| Target | Result |
| --- | --- |
| Router admin `http://192.168.10.1/` | **Reachable (HTTP 200).** Also implies other LAN devices are reachable. Fix with the `DOCKER-USER` egress block. |
| Home Assistant `:8123` on the LAN IP and the bridge gateway | Blocked |
| Docker API proxy `:2375`, Seerr `:5055`, AdGuard via the host | Blocked: host services aren't reachable from the bridge |
| Internet (TMDB) | Reachable (needed) |
| Process identity | UID 1000 (`gustav`: groups `sudo`, `lxd`, `adm`) plus render group 991 |
| Hardening flags | `cap_drop` empty, no `no-new-privileges`, writable root filesystem |

### Network neighbours

- Jellyfin is alone on `jellyfin_default` (`172.20.0.0/16`). Good.
- Seerr shares `media-arr_default` (`172.21.0.0/16`) with Radarr, Sonarr,
  Bazarr, SABnzbd, gluetun (which carries the qBittorrent and Prowlarr traffic)
  and **bookkeep-app**. So `cloudflared` must **not** join `media-arr_default`.
  Give it a dedicated `seerr-edge` network that only Seerr also joins. Check
  separately why bookkeep-app is on the media network.

### Must-fix items before any public route goes live

1. Jellyfin: set `LocalNetworkSubnets` to `192.168.10.0/24, 100.64.0.0/10,
   172.21.0.0/16` and `KnownProxies` to `127.0.0.1` plus the edge Caddy
   address. Then turn on the global `EnableRemoteAccess` and turn off the admin
   user's remote access.
2. Jellyfin container: dedicated UID, `cap_drop: ALL`, `no-new-privileges`.
3. A `DOCKER-USER` egress block for `jellyfin_default` → private ranges.
4. `cloudflared` on its own network with Seerr only.
5. Verify the Jellyfin config backup and restore first, because the UID change
   touches ownership of `/var/lib/jellyfin`.

### Hardening applied 8 December (home-server PR #12)

Verified live afterwards:
- Jellyfin runs as UID 1500 with `cap_drop: ALL` and `no-new-privileges`.
- The egress block works: from inside the container, the router is dropped and
  TMDB is still reachable.
- LAN and tailnet health checks return 200.

**Carry these into go-live:**

- Docker translates the address of every connection that comes in through a
  published port to the bridge gateway `172.20.0.1`. So `172.20.0.1` is now
  both a trusted proxy and "local". The router forward must therefore go
  **only** to the edge Caddy, never to `:8096`. A direct forward would make
  every internet visitor look local, admin login included. The edge Caddy
  should join `jellyfin_default` and talk to `jellyfin:8096` directly, and the
  external checks must include a forged `X-Forwarded-For`.
- The egress block drops Jellyfin → `172.16.0.0/12` and the LAN. The Seerr
  request plugin will need **one narrow opening**: Jellyfin → Seerr on
  `:5055` only, for example a shared two-container network plus an nftables
  accept rule placed before the drop.
- Owner to do: turn off the admin user's own remote access in the dashboard.
  Run a reboot or Docker restart test to confirm the nftables table survives.

## Variant: a VPS relay instead of a port forward

*In use since 1 January 2027, in a changed form. The relay only passes encrypted
traffic to the home edge; it does not run the edge itself. The runbook has
[the design and the reasons](../ops/home-server/jellyfin.md#relay-getting-past-carrier-grade-nat).
The text below is the original idea. Don't build it as written: Jellyfin counts
tailnet addresses as local, so for visitors arriving from the relay's tailnet
address the "admin can't sign in remotely" rule would no longer apply.*

Use this if the carrier-grade NAT check fails, or if you'd rather keep the home
IP out of DNS. `watch` then points at a small South African VPS running
`caddy-edge`, fail2ban and the geo filter. It reaches Jellyfin over Tailscale as
a **tagged** server node, with a tailnet policy allowing only
`tag:media-edge → home-server:8096`. The router needs no forward at all, and the
home IP stays private. Everything else in this model stays the same. The cost is
a monthly fee, one more machine to patch, and every stream passing through the
VPS.
