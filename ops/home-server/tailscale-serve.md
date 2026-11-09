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

| Tailnet listener | Backend | Purpose |
| --- | --- | --- |
| HTTPS 443 at home-server.tail26188d.ts.net, path / | http://127.0.0.1:8123 | Home Assistant |
| HTTPS 8443 at home-server.tail26188d.ts.net, path / | http://127.0.0.1:8090 | Beszel Hub |
| TCP 8766 at home-server.tail26188d.ts.net | tcp://127.0.0.1:8765 | Read-only collector diagnostics |

The observed Serve status showed all three routes as tailnet-only. The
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

From the server's LAN, a read-only IGD mapping enumeration returned one entry
whose description is `NAT-PMP 41644 udp`: external UDP 41644 to
`192.168.10.78:41641`, whose listener is `tailscaled`. No other IGD mappings
were returned. This was an IGD query; no separate NAT-PMP query was run, so
other NAT-PMP state remains unverified. From the office, TCP handshakes to the
router-reported WAN IPv4 address on ports 443, 8123, 8443, 8766, 40487 and
18555 were all refused; no application request or login was sent. This is
point-in-time evidence from one external network and does not replace review
of the router's static forwarding table. The Lenovo had no globally routable
IPv6 address or default IPv6 route. Router IPv6 inbound policy remains
unverified.

Do not infer the absence of other public exposure from these checks alone.

## Replacement-host setup

Enroll and authorize the replacement as a new Tailscale node first. Do not copy
the old node's Tailscale state or credentials. Confirm the local services are
listening, preserve the tailnet access policy, and then configure the three routes:

    tailscale serve --bg --https=443 http://127.0.0.1:8123
    tailscale serve --bg --https=8443 http://127.0.0.1:8090
    tailscale serve --bg --tcp=8766 tcp://127.0.0.1:8765

Review the result with tailscale serve status and verify access from an
authorized tailnet client before opening any application to household users.
Serve requires HTTPS to be enabled for the tailnet and continues to obey the
tailnet access policy. See the official
[Tailscale Serve CLI reference](https://tailscale.com/docs/reference/tailscale-cli/serve).
