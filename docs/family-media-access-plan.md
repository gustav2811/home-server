# Family access to Jellyfin and Seerr: spec and rollout plan

Status: draft, revised 8 December 2026. Nothing in this plan has been applied.
The security design and the live network diagnostic are in the
[security model](family-media-security-model.md).

**Decided:** `klingbiel.org` moves to Cloudflare.

**Revised 8 Dec: one app, one hostname.** Family see a single app at a single
hostname, **`tv.klingbiel.org`** (chosen 8 Dec). Jellyfin is the app. Requests happen *inside*
it through a server-side Seerr proxy plugin, Jellyfin Enhanced, on the web and
in the webview-based phone apps. **The TV client is Wholphin** (owner's choice,
8 Dec). At launch, TVs are for watching and requests are made from the phone.
See Clients. **Sign-in is SSO through Cloudflare Access as the OIDC provider**
(Google login plus an email allowlist). The edge also blocks password login for
internet clients. See the [SSO design](family-media-sso-design.md).
Seerr itself stays **private** (tailnet only) and is never published. That
drops the Cloudflare Tunnel and Access part of the design, so where this doc and
the security model mention `requests.*`, `watch.*`, Cloudflare Access or
`cloudflared`, treat it as superseded. The home
has a real public IPv4 address with no carrier-grade NAT, so Jellyfin goes out
through a **router port forward** and no VPS is needed. Upload is about
250–300 Mbit/s.

**Revised 1 January 2027: a relay after all.** A new ISP put the home behind
carrier-grade NAT, so the port forward is unreachable from outside. The fallback
in this plan, a small South African server, took its place the same day:
[runbook](../ops/home-server/jellyfin.md#relay-getting-past-carrier-grade-nat).

## Goal

Before and over Christmas 2026, give about six family members (plus the owner
and Cara, eight people in total) access to:

- **Seerr**, to request movies and shows, from a phone or tablet.
- **Jellyfin**, to watch on their smart TV (a Hisense, believed to run Android
  TV) and optionally on a phone or tablet.

The owner preloads each person's email address. Signing in only has to prove
who they are. TV setup must not involve typing a password with a remote: the
person scans a QR code or types a short code shown on screen.

## Hard constraints

- **No Tailscale on family devices and no family tailnet users.** They don't
  share the owner's `klingbiel.org` Tailscale login and don't want a VPN app.
  Tailscale stays as the owner's admin path only.
- The owner can use family routers' public IPs and device IPs where useful.
- Jellyfin (`:8444`) and Seerr (`:8445`) are currently reachable **only** through
  tailnet-only Tailscale Serve. Nothing is public. The router has no port
  forwards. See [tailscale-serve.md](../ops/home-server/tailscale-serve.md).
- The same host also serves Home Assistant, Beszel and collector diagnostics.
  Whatever goes public must expose **Jellyfin and Seerr only**.
- `klingbiel.org` DNS is on Google Cloud DNS (`ns-cloud-c*.googledomains.com`),
  not Cloudflare. The apex points at a hosted website.
- Transcoding was measured at about 6 concurrent 1080p streams with hardware
  acceleration. Home **upload** bandwidth hasn't been measured and is probably
  the real limit for remote streams.

## Networking decision

So both apps need to be reachable from the internet. They need different
treatment:

- **Seerr** is used only in a browser. It can sit behind a login gate that
  checks a Google account against your list of preloaded emails.
- **Jellyfin** is used by native TV and phone apps. Those apps can't get through
  a browser login gate, so Jellyfin has to be reachable directly and rely on its
  own sign-in, with extra protection around it.

### Options considered

| Option | Works for | Verdict |
| --- | --- | --- |
| **Cloudflare Tunnel + Cloudflare Access** (Google login, email allowlist) | Seerr | **Use for Seerr.** No port forward, works behind carrier-grade NAT, free up to 50 users. It's exactly "preload emails, Google proves identity". |
| Cloudflare Tunnel for Jellyfin | Jellyfin | **Avoid.** Access can't sit in front of native apps, and streaming video through Cloudflare's network is against their terms. A ban would also hit the Cloudflare account that holds your R2 backups. |
| **Router port forward → dedicated Caddy → Jellyfin**, hardened | Jellyfin | **Use if the home connection has a real public IPv4.** Best streaming path (direct, no relay), no monthly cost. |
| **Small South African VPS as a relay** (Caddy + Tailscale as a *tagged* server node → home over the tailnet) | Jellyfin (and Seerr) | **Use if home is behind carrier-grade NAT**, or if you don't want your home IP published. A tagged server node isn't a user. Costs roughly R100–250/month. Every stream crosses the VPS twice, so pick a local VPS host with generous bandwidth. |
| Gateway box at each family home (a Pi with Tailscale as a tagged node, plus a LAN proxy) | Jellyfin at home only | Fallback only. Zero public exposure, but you'd maintain hardware in every household, and phones outside the home don't work. |
| Tailscale Funnel | — | No. Ports 443 and 8443 are already taken, its bandwidth is limited, and it isn't meant for video. |
| Allowlist family IPs as the *only* control | Jellyfin | Not on its own. South African fibre IPs are usually dynamic, and phones on mobile data have random IPs. Use it as an optional extra layer for TVs (see below). |

### Recommended design

```
Family phone (browser) ──► requests.klingbiel.org ──► Cloudflare Access (Google + email allowlist)
                                                    └─► cloudflared on home-server ──► Seerr 127.0.0.1:5055

Family TV / phone app ──► tv.klingbiel.org:443 ──► router port forward (or SA VPS relay)
                                                    └─► dedicated Caddy (Jellyfin only) ──► Jellyfin
```

**Seerr:** `requests.klingbiel.org` through Cloudflare Tunnel with an Access policy:
the allowed users are the preloaded emails, identity comes from a Google login,
and the session lasts about 30 days. The `cloudflared` connector runs as its own
container and can only reach `127.0.0.1:5055`. Seerr keeps its Jellyfin
sign-in behind that gate.

**Jellyfin:** `tv.klingbiel.org` served by a **separate** Caddy instance, not the
existing LAN Caddy. That keeps Home Assistant and Beszel out of anything public.
Hardening:

- The router forwards WAN 443 to one dedicated port on the Lenovo (for
  example `192.168.10.78:8920`), and only that Caddy listens on it. The Caddy
  config proxies only `tv.klingbiel.org` and drops everything else.
- Let's Encrypt certificate. Plain DNS record with no Cloudflare proxy.
- Jellyfin networking:
  - Add `127.0.0.1` as a Known Proxy so Jellyfin sees each visitor's real address.
  - Set the LAN networks to `192.168.10.0/24` and `100.64.0.0/10`, so tailnet
    and home devices count as local and internet visitors count as remote.
- **The admin account gets "allow remote connections" turned off.** Admin login
  then works only from the LAN or tailnet. Family accounts are non-admin, with a
  remote bitrate cap.
- **fail2ban** (or Caddy rate limiting) on failed Jellyfin logins, and a
  **South Africa-only geo filter** at Caddy. Both cut down internet-wide scanning.
- Optional extra: restrict a TV-only hostname to the family routers' public IPs,
  kept current by a small job that resolves their routers' dynamic-DNS names.
  Phones keep using the geo-filtered hostname.
- Keep the Jellyfin image updates and the existing image review timer current. A
  public Jellyfin makes security patches matter.

**Domain:** Cloudflare Tunnel needs the domain's DNS on Cloudflare. Either:

1. Use a separate cheap domain added to Cloudflare for media (recommended;
   `klingbiel.org`, its website and its email stay untouched), or
2. Move `klingbiel.org`'s nameservers to Cloudflare. This is fine, but first
   copy every existing record across, including the website, email and anything
   else, and check them.

The Jellyfin hostname can live on either domain, because it's just an A record.

### Checks that decide between port forward and VPS

1. **Carrier-grade NAT:** compare the router's WAN IPv4 with the public IP the
   Lenovo sees. If they differ, or the WAN address is in `100.64.0.0/10`, a port
   forward won't work → use the VPS relay.
2. **Upload speed:** measure it at a busy time. Budget about 8 Mbps per 1080p
   stream and set the per-user bitrate cap so that the expected number of
   concurrent family streams fits.
3. Do you mind your home IP being in public DNS? If you do → VPS relay.

## App identity (unchanged from the first draft)

| Layer | Choice |
| --- | --- |
| Seerr gate | Cloudflare Access: Google login, preloaded emails |
| App accounts | **Jellyfin local accounts**, preloaded by the owner, one per person, 3-word passphrase |
| TV sign-in | **Jellyfin Quick Connect**: a 6-digit code on the TV, approved from the Jellyfin app on their phone |
| Seerr sign-in | Jellyfin username and passphrase, after the Access gate |

Supabase or Neon would still only be a middle layer in front of Google. Jellyfin
TV apps can't use Google sign-in (OIDC), and Seerr's OIDC support is still a
preview build. Cloudflare Access gives Seerr the Google login without either.
**Phase 2 (January):** consider Pocket ID or the Jellyfin SSO plugin for "Sign
in with Google" on phones, and Seerr OIDC once it's stable.

## Clients

### TV (Hisense)

**Confirm the OS** (Settings → About):

- **Android TV / Google TV: Wholphin** (decided). It's an open-source Android
  TV client, made for the remote, with a Plex-like home screen.
  - **Install:** from Google Play (`com.github.damontecres.wholphin`, certified
    Android TV and Google TV only). Otherwise the GitHub APK through the
    Downloader app (code `8668671`). Requires Android 6 or later.
  - **Sign-in:** **Quick Connect is supported.** Wholphin also has profiles
    with optional PIN protection, so one household TV can hold everyone's
    profile.
  - **Playback:** ExoPlayer by default, with audio passthrough plus
    "Device supports AC3" and "Always downmix to stereo" switches. MPV is
    optional and has better ASS subtitles, but no HDR and stereo-only audio
    on TVs without eARC. Keep ExoPlayer as the default.
  - **Parental controls:** Wholphin's own "max age rating" only filters
    screensaver images. Enforce ratings **server-side** in each Jellyfin
    user's policy, which works in every client.
  - **Server version:** stable v1.1.2 is built on the Jellyfin 10.10 SDK. Our
    server is **12.4.0**. The maintainer says an older client against a newer
    server works, but **test it on a real TV first**. v1.2.0, the Jellyfin 12
    SDK build, has slipped to January 2027 and drops Android 6. Play
    auto-updates will bring it in.
  - **Requests on the TV: not at launch.** Wholphin's Seerr integration
    is configured with a Seerr *URL*, plus either a shared API key, a shared
    local account, or a per-user login typed on the TV. It appears to call
    Seerr **directly from the TV**. That would mean publishing Seerr, and a
    shared key would make every request look like the admin's, which loses
    per-person quotas. So for Christmas, TVs are for watching and requests are
    made on the phone, inside the Jellyfin app.
  - **Later option:** publish Seerr on a second hostname reachable **only from
    family home IPs**. TVs sit at home, so a router-IP allowlist kept current
    with dynamic DNS fits well. Then turn on Wholphin's Seerr integration with
    per-user login. The optional `jellyfin-plugin-wholphin` (work in progress,
    needs Jellyfin 12.1+) can push the Seerr URL to every TV.
- **VIDAA:** there's no proper Jellyfin app, only a fragile debug-browser
  workaround. Give them a **Google TV stick** (about R1,000–1,500) set up in
  advance.

Test one HEVC title and one surround-audio title on the actual TV. Hisense
Android TVs often have weak chips and limited audio passthrough.

### Phone and tablet

- **Jellyfin** app (Android and iOS) or **Swiftfin** (iOS), with server
  `https://tv.klingbiel.org`.
- **Requests:** inside the Jellyfin app, through the Jellyfin Enhanced plugin.
  There's no separate Seerr link.

## Onboarding UX (per person)

**Before Christmas (owner):**

1. Private roster (not in this repo): name, email, household, devices, TV OS,
   and optionally the household's router dynamic-DNS name.
2. Script Jellyfin user creation: non-admin, Movies and Shows only, remote
   bitrate cap, passphrase.
3. Import the user into Seerr and apply the family permission and quota.
4. Add the email to the Cloudflare Access policy.

**On the day (person):**

1. **Phone:** tap the Seerr shortcut → "Sign in with Google" → Seerr sign-in
   with the passphrase → request something as a test.
2. **TV:** open Jellyfin → server `tv.klingbiel.org` (short to type, and you
   do it) → **Quick Connect** → a 6-digit code appears.
3. **Phone:** Jellyfin app → sign in → Settings → Quick Connect → enter the
   code. The TV is now signed in as that person. Add the other people in the
   household to the same TV the same way.

There's no VPN anywhere on family devices.

## Roster and policies (decided 8 Dec)

The repo is public, so names and email addresses are **not** recorded here.
The email allowlist lives only in the Cloudflare Access policy.

**Roster at launch:** one household (Johannesburg), 4 people, all on Samsung
(Android) phones, one Android TV, set up in person by the owner on Thursday.
Plus the owner and Cara. A second household (Cape Town, 3 people) is out of
scope for now.

| Topic | Decision |
| --- | --- |
| Accounts | One Jellyfin account **per person**, username = **first name**. SSO checks the email; the username is cosmetic. Pre-create and link, or map a name claim, whichever the pinned plugin fork handles cleanly; fallback is the full name from Google. |
| Identity | Family: personal Gmail via the "Google" login method (household addresses are provisional until each person confirms). Owner and Cara: their `@klingbiel.org` Workspace accounts. One-time PIN login method on as a fallback. |
| Owner admin | Today the owner's everyday `Gustav` account is admin. Create a separate `gustav-admin` (random password, LAN/tailnet only, never on apps or TVs), verify it, **then** demote `Gustav` to non-admin and link it to SSO. Cara has no admin and stays that way. |
| TV | One Android TV, Wholphin from the Play Store, four profiles each added by Quick Connect from that person's phone. Phones first, then the TV. |
| Request approval | **Auto-approve movies and series**, with Seerr quotas of 10 movies and 6 seasons per 7 days per person. 2.0 TB free on 8 Dec (library: 327 GB movies, 302 GB series). |
| Streaming | **20 Mbit/s** per-user internet bitrate limit. Measured library: 80 of 89 films under about 10 Mbit/s, one above 20; episodes about 4–5 Mbit/s. Nearly everything direct-plays. |
| Downloads | **On** (offline viewing allowed). |
| Kids | None, so no parental ratings. |
| Offboarding | Remove the email from Access, disable the Jellyfin user, delete the Seerr user |
| Incident switch | One command removes the router forward (or stops the edge Caddy) and Jellyfin goes back to tailnet-only. Document it in the runbook. |

## Work plan (compressed, decided 8 Dec)

The owner moves the domain on **Tuesday 8 Dec**, deploys on **Wednesday 9 Dec**,
and ships to the family on **Thursday 10 Dec**. Family onboard **remotely**,
not in person. That makes the family guide and a remote-friendly TV setup
part of Wednesday's work.

Already done: no carrier-grade NAT (true until 1 January 2027), upload about 250–300 Mbit/s, domain
decided, Jellyfin container hardening (PR #12: UID 1500, `cap_drop`,
egress block, local subnets and known proxies).

### Tuesday 8 Dec, evening (owner)

- [x] Move `klingbiel.org` to Cloudflare by following the
      [domain-move checklist](https://claude.ai/artifact/HQyeUZTCRcvo73EFhR1CfA),
      phases 1–4. Leave DNSSEC (phase 5) until after Thursday. *Done 8 Dec:
      zone active, all records verified, mail auth PASS, SendGrid verified,
      household dashboard OK. Still waiting on a natural Bank Zero alert.*
- [x] Zero Trust: pick a team name, then add **Google** as a login method.
      That means creating an OAuth client in Google Cloud. Use the plain
      "Google" method, not "Google Workspace", so personal Gmail accounts work.
      *Done 8 Dec: External OAuth app "Klingbiel TV" (basic scopes, no logo),
      identity provider test passed with a personal Gmail account. Branding
      points at `https://tv.klingbiel.org` and `https://tv.klingbiel.org/privacy`.*
- [ ] Collect the family roster: name, Gmail address, household, TV make and
      OS (Android or Google TV vs VIDAA).
- [ ] Merge PR #12 once you've reviewed it. Turn off the admin user's own
      remote access in the Jellyfin dashboard.

### Wednesday 9 Dec: deploy, in order, each step gated by its check

**Done early, 8 Dec evening.** Edge, DNS/DDNS, geo filter, router forward and
UPnP off, go-live settings, SSO (Cloudflare Access + SSO-Auth 5.1.1), family
accounts and policy, Jellyfin Enhanced → Seerr, all tested from outside on the
owner's phone (SSO, Quick Connect via Swiftfin). Runbook:
[ops/home-server/jellyfin.md](../ops/home-server/jellyfin.md#public-access-tvklingbielorg-2026-12-08).
Deviations from the plan below: the edge does **not** pass client IPs to
Jellyfin (everything through it counts as remote); Seerr is reached over an
internal Docker network instead of an nftables pinhole; TLS uses DNS-01.
Left for Thursday: Wholphin on the family TV.

1. **Edge:** add the `tv.klingbiel.org` A record (DNS only) and a DDNS updater
   with a zone-scoped token. Run the edge Caddy on `jellyfin_default`. Set the
   router forward WAN 443 → `.78:8920` and turn **UPnP off**. Add the nftables
   South Africa filter. The edge Caddy also serves a small static
   `/privacy` page (who runs it, only name and email are stored, nothing else
   is done with them, how to ask for removal). The Google OAuth consent screen
   links to it.
   *Check:* from mobile data the Jellyfin login page loads, `/privacy` loads,
   and from outside no
   other port answers.
2. **Jellyfin go-live settings:** set global `EnableRemoteAccess` to true.
   *Check:* the admin login from outside, including with a forged
   `X-Forwarded-For`, is refused.
3. **SSO:** create the Access SaaS OIDC app with an email policy. Install the
   Jellyfin 12 SSO plugin fork (pinned) with no admin mapping and auto-create
   on. Add the "Sign in with Google" login button. Add the edge 403 on password
   login.
   *Check:* an unlisted Google account is refused, a listed one gets a non-admin
   user, and password login from outside returns 403.
4. **Requests:** install Jellyfin Enhanced. Add the narrow Jellyfin → Seerr
   `:5055` opening. Import users into Seerr. Set quotas and auto-approve
   movies.
   *Check:* a test family user requests a movie from the phone and it reaches
   Radarr.
5. **Family policy:** Movies and Shows only, a remote bitrate cap (about
   10 Mbit/s), parental ratings where needed.
6. **TV:** Wholphin on a real Android TV: Quick Connect, one HEVC title, one
   surround title, against Jellyfin 12.4.
7. **Family guide:** a one-page remote setup guide covering the phone app plus
   Sign in with Google, Wholphin from Play, server `tv.klingbiel.org`, and the
   Quick Connect code.

**Go / no-go for Thursday:** steps 1–3 and 6 must pass. If SSO (step 3) fails,
ship with passphrases and keep the edge password block off until SSO works. If
requests (step 4) slip, ship watching only and add requests over the weekend.

### Thursday 10 Dec: ship

- [ ] Send each household the guide. Add the emails to the Access policy as
      people start.
- [ ] Run the Seerr user import after each person's first sign-in.
- [ ] Watch logins (Access logs), transcodes and upload in the evening.

### Afterwards

- [ ] DNSSEC and CAA (checklist phase 5). fail2ban is optional now that
      password login is blocked at the edge.
- [ ] Record the deployment in `jellyfin.md`, `seerr/README.md`,
      `tailscale-serve.md` and the network README, including the public
      exposure.
- [ ] January: review usage and quotas. Consider TV requests (Seerr on a
      family-IP-only hostname).

## Open questions

1. Is the home public IP static or dynamic? Ask the ISP, or run a DDNS updater either way.
2. Where does the Vercel dashboard live, and should the apex stay on Squarespace?
3. Is the Hisense VIDAA or Google TV? How many TVs, in how many households?
4. For requests: auto-approve with a quota, or approve everything yourself?
5. Any child viewers?

## Sources

- [Cloudflare Access with Google as the identity provider](https://developers.cloudflare.com/cloudflare-one/identity/idp-integration/google/) and [Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/)
- [Cloudflare service-specific terms (video on the CDN)](https://www.cloudflare.com/service-specific-terms-application-services/)
- [Jellyfin networking: known proxies and LAN networks](https://jellyfin.org/docs/general/post-install/networking/)
- [Jellyfin Quick Connect](https://jellyfin.org/docs/general/server/quick-connect)
- [Seerr OIDC preview discussion](https://worker-github.zxx930427.workers.dev/seerr-team/seerr/discussions/2721)
- [Jellyfin for Android TV on F-Droid](https://f-droid.org/en/packages/org.jellyfin.androidtv), [Android TV client comparison](https://computingforgeeks.com/?p=194595)
- [Jellyfin on VIDAA workaround thread](https://forum.jellyfin.org/t-install-jellyfin-on-vidaaos-based-tv-hisense-sharp-toshiba-etc?page=4)
