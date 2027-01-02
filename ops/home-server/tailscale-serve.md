# Tailscale Serve routing

This records the Lenovo's Serve and host-firewall status from a read-only
inspection on 2026-11-09. The Mac was at the office and connected through
`home-server.tail26188d.ts.net` (`100.65.165.88`); the remote SSH banner
identified Tailscale. Serve state is managed by the Tailscale node and stored
in `/var/lib/tailscale/tailscaled.state`; the daemon also reads
`/etc/default/tailscaled`. Neither file is repository configuration. Treat
these routes as replacement-host instructions; do not reapply them to the
running Lenovo during baseline capture.

## Observed routes

Jellyfin and Seerr were verified on 2026-11-10.

| Tailnet listener | Backend | Purpose |
| --- | --- | --- |
| HTTPS 443 at home-server.tail26188d.ts.net, path / | http://127.0.0.1:8123 | Home Assistant |
| HTTPS 8443 at home-server.tail26188d.ts.net, path / | http://127.0.0.1:8090 | Beszel Hub |
| HTTPS 8444 at home-server.tail26188d.ts.net, path / | http://127.0.0.1:8096 | Jellyfin |
| HTTPS 8445 at home-server.tail26188d.ts.net, path / | http://127.0.0.1:5055 | Seerr |
| TCP 8766 at home-server.tail26188d.ts.net | tcp://127.0.0.1:8765 | Read-only collector diagnostics |

The observed Serve status showed all five routes as tailnet-only. The
collector container publishes no host ports. Home Assistant uses host
networking, so its local port is separately restricted by UFW and the captured
nftables service/rule. The active Serve proxy does not prove Home Assistant's
HTTP reverse-proxy trust is configured; see `ops/homeassistant/README.md` for
the application-level status and owner setup. A no-credential request to the
443 route from the office returned HTTP 200 on 2026-11-09, including after the
Home Assistant log-rotation recreation at 14:09 SAST, the host reboot, and the
verified backup at 14:57 SAST; an authenticated application workflow was not
checked.

## Host firewall boundary

> Changed after the 9 Dec 2026 pentest: Home Assistant (8123) and go2rtc
> (18555) now accept only loopback and `tailscale0`, and the tailnet policy is
> being narrowed so only owner devices reach the admin Serve ports. See
> [the remediation record](../../docs/home-server-pentest-remediation-2026-12-09.md).
> The text below is the 2026-11-09 snapshot.

The host firewall state observed on 2026-11-09 was:

- UFW active, default inbound deny, outbound allow and routed traffic deny.
- Inbound LAN traffic is allowed on the Wi-Fi interface from the home IPv4
  subnet, IPv6 unique-local and link-local ranges.
- Inbound traffic arriving on tailscale0 is allowed by UFW; the tailnet access
  policy remains the peer-level boundary for those connections.
- The captured Home Assistant nftables rule permits TCP 8123 on loopback, the
  home LAN IPv4 subnet and tailscale0, then drops other TCP 8123 ingress.

The current compiled Tailscale netmap permits TCP/UDP on ports 1–8765 and
8767–65535, and ICMP/ICMPv6, from its matched source ranges; direct port 8766
is excluded. This means direct Home Assistant access on 8123 is allowed for
peers matched by those ranges, in addition to the tailnet-only Serve route.

## Router exposure snapshot

The owner supplied screenshots from the WR1300 console on 2026-11-09 after
returning home; no browser session or router tunnel was used. The static IPv4
port-forward table was empty, IPv6 was disabled, and remote management was off.
The SPI firewall was enabled. UPnP was enabled and showed four dynamic UDP
mappings from household Tailscale peers to their local Tailscale UDP listener;
the mappings were not application forwards. The console showed DoS protection
off and WAN ping response on. No router settings were changed.

Local router administration was allowed from all LAN devices, with `HTTPS
Only` off. This describes local administration; remote management remains
disabled. Treat the HTTP management path as a LAN-only hardening opportunity.

From the office, earlier TCP handshakes to the router-reported WAN IPv4
address on selected Home Assistant and go2rtc ports were refused; no
application request or login was sent. The screenshots now establish that
static port forwarding is empty and IPv6 is disabled. They do not establish
that future UPnP/NAT-PMP mappings cannot be created. The current observed
UPnP mappings were for Tailscale UDP only. The owner confirmed five intended
tailnet devices and explicitly accepted the compiled filter's broad access to
nearly all TCP/UDP ports for its matched sources, including future matching
peers. A newly running Jellyfin container publishes TCP 8096 on the
LAN interface only and has read-only media mounts; no WAN forward was present.

Do not infer the absence of other public exposure from these checks alone.

## Replacement-host setup

Enroll and authorize the replacement as a new Tailscale node first. Do not copy
the old node's Tailscale state or credentials. Confirm the local services are
listening, preserve the tailnet access policy, and then configure these routes. Complete the Seerr owner setup before enabling its listener.

    tailscale serve --bg --https=443 http://127.0.0.1:8123
    tailscale serve --bg --https=8443 http://127.0.0.1:8090
    tailscale serve --bg --https=8444 http://127.0.0.1:8096
    tailscale serve --bg --https=8445 http://127.0.0.1:5055
    tailscale serve --bg --tcp=8766 tcp://127.0.0.1:8765

While the tv.klingbiel.org relay is in use, also add its entrance (see
[jellyfin.md](jellyfin.md#relay-getting-past-carrier-grade-nat)):

    tailscale serve --bg --tcp=8921 tcp://127.0.0.1:8921

Review the result with tailscale serve status and verify access from an
authorized tailnet client before opening any application to household users.
Serve requires HTTPS to be enabled for the tailnet and continues to obey the
tailnet access policy. See the official
[Tailscale Serve CLI reference](https://tailscale.com/docs/reference/tailscale-cli/serve).
