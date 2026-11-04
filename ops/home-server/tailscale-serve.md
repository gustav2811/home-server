# Tailscale Serve routing

This records the Lenovo's Serve status read-only on 2026-11-04. Serve state is
managed by the Tailscale node and stored in /var/lib/tailscale/tailscaled.state;
the daemon also reads /etc/default/tailscaled. Neither file is repository
configuration. Treat these routes as replacement-host instructions; do not
reapply them to the running Lenovo during baseline capture.

## Observed routes

| Tailnet listener | Backend | Purpose |
| --- | --- | --- |
| HTTPS 443 at home-server.tail26188d.ts.net, path / | http://127.0.0.1:8123 | Home Assistant |
| TCP 8766 at home-server.tail26188d.ts.net | tcp://127.0.0.1:8765 | Read-only collector diagnostics |

The observed Serve status showed both routes as tailnet-only. The collector
container publishes no host ports. Home Assistant uses host networking,
so its local port is separately restricted by UFW and the captured nftables
service/rule. The active Serve proxy does not prove Home Assistant's HTTP
reverse-proxy trust is configured; see ops/homeassistant/README.md for the
application-level status and owner setup.

## Host firewall boundary

The host firewall state observed on 2026-11-04 was:

- UFW active, default inbound deny, outbound allow and routed traffic deny.
- Inbound LAN traffic is allowed on the Wi-Fi interface from the home IPv4
  subnet, IPv6 unique-local and link-local ranges.
- Inbound traffic arriving on tailscale0 is allowed by UFW; the tailnet access
  policy remains the peer-level boundary for those connections.
- The captured Home Assistant nftables rule permits TCP 8123 on loopback, the
  home LAN IPv4 subnet and tailscale0, then drops other TCP 8123 ingress.

The router's port-forwarding configuration was not inspected as part of this
baseline. Do not infer public reachability from the host or Serve status alone.

## Replacement-host setup

Enroll and authorize the replacement as a new Tailscale node first. Do not copy
the old node's Tailscale state or credentials. Confirm the local services are
listening, preserve the tailnet access policy, and then configure the two routes:

    tailscale serve --bg --https=443 http://127.0.0.1:8123
    tailscale serve --bg --tcp=8766 tcp://127.0.0.1:8765

Review the result with tailscale serve status and verify access from an
authorized tailnet client before opening any application to household users.
Serve requires HTTPS to be enabled for the tailnet and continues to obey the
tailnet access policy. See the official
[Tailscale Serve CLI reference](https://tailscale.com/docs/reference/tailscale-cli/serve).
