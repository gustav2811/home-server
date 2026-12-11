# Family TV client: VIDAA install now, our own TV interface next

Status: 11 December 2026. **The VIDAA install failed: the Hisense's firmware
refuses third-party apps** (see the outcome below). The family watches upstairs
on a Mi Box running Wholphin. Part 2 (the `/tv/` launcher) is deployed but unused
for now. Part 3 (the new home) is live for everyone. Part 4 is on hold until a
browser-based TV actually needs it.
Related fix the same evening: the SSO plugin now carries upstream PR #80, so
"Sign in with Google" completes in the Jellyfin Android app (see
[jellyfin.md](../ops/home-server/jellyfin.md)).
Builds on the [family media access plan](family-media-access-plan.md) and the
[SSO design](family-media-sso-design.md). Curator output it relies on is in
[the curator doc](home-server-curator.md).

## Outcome on site (11 December 2026)

| TV | Result |
| --- | --- |
| **Downstairs Hisense** (VIDAA 9.6, software V0002.09.61C.Q0827) | **No install possible.** vidaa-edge reached the TV fine (laptop DNS for `vidaahub.com`), but the TV refused the app-list write: "client request permission check error, please check appconfig" with the new (filesystem) method, and the legacy `Hisense_installApp` is absent on VIDAA 9. This is a firmware block, not a setup problem. |
| **Upstairs Sansui + Xiaomi Mi Box** (Android TV) | **Working.** Wholphin from the Play Store, server `tv.klingbiel.org`, Quick Connect approved from a phone. H.264 and HEVC titles both direct-play. |

What else we learned:
- **Their internet to our server is about 13 Mbit/s** (measured on their Wi-Fi). Most films (under 10 Mbit/s) direct-play. High-bitrate titles (the Bond classics at 17–22 Mbit/s) need Wholphin's max streaming bitrate set to about 8 Mbit/s, so the server converts them down.
- **The Mi Box can't decode AV1** (13 films), so those start a little slower while the server converts them.
- **"Sign in with Google" in the Jellyfin Android app works** for a family member after the SSO plugin patch (k0lin/jellyfin-plugin-sso#80), confirmed on the server.
- **The install kit's laptop needs admin rights.** On a non-admin work Mac, nothing could serve DNS on port 53 (sudo refused; Docker needs its privileged helper; macOS's mDNSResponder holds the port). The kit also started `sudo dnsmasq` in the background, where its password prompt can't be answered; run it in the foreground.
- **The Jellyfin iOS app can't cast** ("Google Cast unsupported"). Cast from an Android phone with the Play Store app, or Chrome on a computer.

**Next for the downstairs TV:** an Android or Google TV stick (Wholphin, same setup as upstairs), or move the Mi Box down. Don't retry VIDAA hacks on this firmware.

## Why this exists

The family TV turned out to be a **Hisense on VIDAA**, not Android TV. Wholphin
(native Android) can't run on it, there's no official Jellyfin app for VIDAA,
and no streaming stick is possible before Christmas. VIDAA can, however, run a
web app installed by a community tool. So the plan is:

1. **Tomorrow:** install a VIDAA web app on the family TV, on site, with this
   laptop. It points at a URL we own.
2. **Straight away:** that URL opens Jellyfin's own web client in TV mode, so
   the family can watch from day one.
3. **Over the next weeks:** replace what's behind that URL with our own TV
   client: a Wholphin-style remote-first interface with a Netflix-like home
   built from the curator's shelves. Because the TV only knows the URL, the
   switch needs **no second visit**.
4. **In parallel:** make the existing clients (web, Android app, Wholphin)
   better at home with the same curator data.

## Decisions

| Topic | Decision |
| --- | --- |
| Install target | The VIDAA app's URL is `https://tv.klingbiel.org/tv/`, never the bare Jellyfin URL. We control what it serves. |
| Laptop | Needed **only during the install**. Afterwards the TV loads `tv.klingbiel.org` directly over the internet. It's needed again only if a firmware update or power cycle removes the app (reported on some firmware). |
| DNS during install | Our own `dnsmasq` on the laptop; the TV's DNS is pointed at it by hand and set back to automatic afterwards. No router change, no third-party DNS server. |
| Sign-in on the TV | Quick Connect (code on screen, approved on a phone). Password login stays blocked at the edge. |
| Client tech | Static web app (TypeScript), served by the edge Caddy from `/tv/`, same origin as Jellyfin. No new backend, no CORS. |
| Recommendations | Come from the curator as Jellyfin data (collections, per-user playlists). Every client shows them; the TV client just shows them best. |
| Wholphin | Stays the choice for Android TV and Google TV. Ideas are borrowed, not code (Wholphin is GPL-2.0; copying code would make our client GPL too). |

## Part 1: tomorrow's install

### Tonight (prep on this laptop)

- [ ] **vidaa-edge:** clone [weinzii/vidaa-edge](https://github.com/weinzii/vidaa-edge)
      into `~/Downloads`, read the code (it runs JavaScript on the TV and
      writes files there), `npm install`, start it, check its UI on `:443`.
      It has two install methods: the legacy `Hisense_installApp` and a newer
      one that writes the app manifest directly. The newer one is the hope
      for VIDAA 9 firmware, where the legacy function is missing.
- [ ] **dnsmasq:** config that answers `vidaahub.com` with the laptop's LAN IP
      and forwards everything else to `1.1.1.1`. Kept outside the repo.
- [ ] **Launcher and probe page** (Part 2) deployed to the edge, so `/tv/`
      exists before the install.
- [ ] **Server checks:** Quick Connect on in Jellyfin; her Gmail in the Access
      `Family` policy; her Jellyfin user created and linked; Seerr import run.
- [ ] **Chromecast fallback:** cast one HEVC title from the Jellyfin Android
      app over mobile data, through `tv.klingbiel.org`. Pack the Chromecast.
- [ ] Charger, USB-C to Ethernet adapter (in case the Wi-Fi refuses the
      laptop), and her Wi-Fi password.

### On site (about 30–60 minutes)

1. Note the firmware: **Settings → System → About**. VIDAA 9 or a P-series
   build means the install may "succeed" with no icon; go straight to the newer
   install method.
2. Laptop on her Wi-Fi. Start `dnsmasq` and vidaa-edge.
3. TV: set DNS manually to the laptop's IP, open `https://vidaahub.com`,
   accept the certificate warning.
4. Install: App ID `com_jellyfin`, name `Jellyfin` (or `Klingbiel TV`), URL
   `https://tv.klingbiel.org/tv/`, plus an icon.
5. TV DNS back to **automatic**. Power the TV fully off and on. Check the icon
   is still there.
6. Open the app. The probe runs once (Part 2), then Jellyfin opens in TV mode.
   Quick Connect, approve on her phone, tick remember me.
7. Play one H.264 title and one HEVC title. Check the remote's Back, OK,
   arrows and play/pause.
8. If anything fails: Chromecast on HDMI, show her the cast button.

## Part 2: the `/tv/` launcher and device probe

A small static page at `https://tv.klingbiel.org/tv/`, served by the edge
Caddy from `/srv/www/tv` (same pattern as `/privacy`). Version 1 does two
things:

- **Probe, once per device.** Records what this TV can actually do and sends it
  as a single GET to `/tv/probe?d=<base64 JSON>`. Caddy answers 204 and the
  request lands in the edge's JSON log, so there's no backend to run. The probe
  contains device facts only, nothing personal:
  - user agent and browser engine version
  - `video.canPlayType` and `MediaSource.isTypeSupported` for H.264, HEVC
    (`hvc1`, `hev1`), AV1, VP9, AAC, AC-3, E-AC-3, DTS, and HLS natively
  - screen size, `devicePixelRatio`, and whether `localStorage` persists
  - the key codes the remote sends (shown on screen as "press each button")
- **Redirect into Jellyfin's TV mode.** Set the layout preference in
  `localStorage` (same origin, so this works; check the exact key in
  jellyfin-web's layout manager) and `location.replace('/web/')`.

The probe results decide the TV client's playback profile (Part 4) and tell us
whether HEVC can direct-play. Later versions of `/tv/` are the TV client itself.

**Edge change:** one `handle /tv/*` block before the Jellyfin proxy, a
`Content-Security-Policy` for that path (self only, plus `img-src` and
`media-src` self and `blob:`), and a 204 for `/tv/probe` with rate limiting.
The password block is unchanged.

## Part 3: better home for every client now

The curator already writes a lot of Netflix-like material into Jellyfin:
**Picked for You** (a private playlist per viewer), **Popular Now**, editorial
shelves ("Heists With Heart"), franchise shelves, plus posters, backdrops and
logos from Mediux. Today most of it is buried under Collections. Surface it:

- **Web and the Android app** (these use the web client, so changes apply to
  both):
  - A theme through Branding → Custom CSS: start from a community theme such
    as ElegantFin, then our own tokens (dark, backdrop-led, larger cards).
  - Home rows for Picked for You, Popular Now and this week's shelves.
    Option A is a community home-sections plugin plus a featured banner plugin.
    **Check Jellyfin 12 support first**; many were written for 10.10.
    Option B is our own script through the JavaScript Injector we already run
    (like `delete-button.js`), calling Jellyfin's API for the curator
    collections and playlist. B is less work to trust and keeps it in this repo.
- **Wholphin** (Android TV and Google TV): pin the curator collections as home
  rows per profile; Wholphin supports this natively.
- **Curator additions** (small): a weekly "Featured" collection of 5 titles
  with strong backdrops and logos to drive a hero banner, and a stable naming
  scheme so clients can find shelves reliably (a tag such as `curator:shelf`).

## Part 4: our own TV client ("Klingbiel TV")

### Goal

Remote-first, fast, and good-looking on a mid-range TV browser. The home
screen feels like a streaming service. Interface quality comes first;
playback uses whatever the TV supports and the server converts the rest.

### What to borrow from Wholphin (interface only)

- Customizable home rows, with Continue Watching and Next Up merged
- Back jumps to the top of a grid; long-press Back returns to where you were
- Long-press OK on a card for a context menu (mark watched, add to list,
  request delete)
- Left and right seek with trickplay thumbnails and a subtle position bar
- Auto-play the next episode, with a "still watching?" check
- Audio and subtitle choices remembered per series
- Profiles on one TV, with an optional PIN
- Seerr browse and request on the TV

Not possible in a browser: MPV, audio passthrough, Dolby Vision conversion,
refresh-rate switching.

### Netflix-style home

- **Billboard:** a full-width backdrop with the Mediux logo, a one-line
  hook, and Play / More info, rotating through the curator's Featured titles.
  Plays a muted trailer only if the TV handles it smoothly.
- **Rows:** Continue Watching, Picked for You, Popular Now, this week's
  editorial shelves, New on the server, then per-genre rows. Row order is
  configurable per profile.
- **Themes:** colour and typography tokens, switchable per profile (default
  dark, plus a high-contrast option for older eyes). Seasonal themes
  (Christmas) follow the curator's seasonal shelves.
- **Details page:** backdrop-led, logo instead of plain title text, seasons as
  tabs, "More like this" from Jellyfin's similar-items API.

### Architecture

- `apps/tv-client/`: Vite, TypeScript, a small UI framework (Preact or Solid,
  chosen for speed on a TV CPU), the official Jellyfin TypeScript SDK, and a
  spatial-navigation library for focus.
- **Auth:** the Quick Connect API flow, then an access token per profile in
  `localStorage`. Profile switch = switch token. No password ever typed.
- **Images:** request sizes that fit the card from Jellyfin's image API,
  include the image tag so caching is safe, lazy-load off-screen rows,
  prefetch the next row's images.
- **Playback:** a device profile built from the probe results is sent with
  `PlaybackInfo`, so Jellyfin decides direct play or transcode. HLS through the
  TV's native player if it supports it, otherwise `hls.js`. Respect the 20
  Mbit/s family cap.
- **Requests:** through Jellyfin Enhanced's Seerr proxy, the same path the web
  client uses (check its endpoints), so Seerr stays private.
- **Delivery:** `npm run build` → static files → `/srv/www/tv` in the edge
  container. Deploy through the existing deploy flow; the TV picks it up on
  the next launch. A version stamp in the page makes rollback a redeploy.
- **Testing:** desktop Chrome with arrow keys (key codes from the probe),
  Playwright for navigation flows, then the real TV. Add a hidden
  `/tv/?debug` overlay showing focus, FPS and network errors.

### Milestones

| | Scope | Size |
| --- | --- | --- |
| M0 | `/tv/` launcher and probe live, TV installed, family watching via Jellyfin TV mode | Tonight and tomorrow |
| M1 | Part 3: theme and curator rows on web and the Android app; Featured collection in the curator | A weekend |
| M2 | TV client skeleton: Quick Connect, home rows, details, library grid, focus handling, themes | 1–2 weeks of evenings |
| M3 | Player: device profile, HLS, seek with trickplay, subtitles, next-episode autoplay, resume | 1–2 weeks |
| M4 | Billboard, profiles and PIN, Seerr requests, search, long-press menus | 1–2 weeks |
| M5 | Switch `/tv/` from the Jellyfin redirect to the client (keep a `/tv/?classic` escape hatch) | A deploy |

Until M5 the family is on Jellyfin's TV mode, which works. M5 can slip past
Christmas without hurting anyone.

## Risks and open questions

- **Firmware lottery.** On VIDAA 9 the installer may report success with no
  icon. Fallback: the Chromecast and the Jellyfin phone app's cast button.
- **App removed later.** A firmware update or power cycle can remove the app.
  Reinstalling needs someone on site with a laptop again.
- **TV browser limits.** Unknown until the probe runs: HEVC direct play,
  engine age, memory. An old engine pushes the client toward a lighter
  framework and smaller images.
- **Home-row plugins on Jellyfin 12.** Not verified; Option B in Part 3 avoids
  the dependency.
- **Public repo.** The client and edge config are fine to publish. Family
  names, emails and the TV's firmware stay out of it.
