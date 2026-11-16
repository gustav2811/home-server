# AdGuard Home and private LAN HTTPS

This runbook defines the Section F deployment for the Lenovo. It is a single
AdGuard Home instance, tested on one client before router DHCP changes, plus
Caddy for Home Assistant and Beszel on the LAN. The Lenovo remains the only
DNS host. If it is unavailable, the owner restores the router's saved DNS
setting and renews client leases. Existing Tailscale Serve routes remain the
remote access path.

## Current state and deployment gate

The stack is deployed and running on the Lenovo as of 2026-11-10. The network
package came from merged commit `5cfc56f` (PR #98), the firewall hardening from
`36f64f6` (PR #99), and the encrypted-backup unit fix from `1b56b81` (PR #100).
Running images are pinned to AdGuard Home
`docker.io/adguard/adguardhome@sha256:e2e1b48c832f7705be915873f95de0d5114de573736441d7f2923a8a6293027c`
and Caddy
`docker.io/library/caddy@sha256:0bbb055bda6793c999bde78b1b5ce3e89f829fb031af2cf50056ea1246559fee`.

The owner completed AdGuard first-run setup. Its listeners are DNS TCP/UDP
`192.168.10.78:53` and admin UI `127.0.0.1:13000`; Cloudflare DoH is the sole
upstream with bootstrap resolvers `1.1.1.1` and `1.0.0.1`. DHCP and private
reverse DNS are disabled. The stock AdGuard DNS filter is enabled, query-log
retention is 24 hours, IPv4 blocking mode is `null_ip`, and the probe rule and
both `home.arpa` rewrites are configured. Direct Lenovo probes for public DNS
over UDP and TCP, the blocked probe name, and both rewrites succeeded.

The `home-server-network` Healthchecks monitor is configured for a 300-second
period and grace with the existing ntfy channel. Its five-minute systemd timer
is enabled and the probe is reporting Up. The initial encrypted recovery point
was created on 2026-11-10; its root-only copy and exported copy have matching
SHA-256 checksums. A fresh recovery point created on 11 November was copied to the Mac,
decrypted and validated in isolation. The public Caddy root certificate was
exported to the Mac and its SHA-256 fingerprint matched; Mac trust enrollment
and home-LAN HTTPS acceptance remain pending.

The seven-day Mac DNS pilot has not started. The router's DHCP DNS remains
`192.168.10.1`; household DNS cutover has not occurred. Keep the router
unchanged until the owner completes the pilot, rollback, reboot, and restore
checks below.

On 2026-11-09, the authenticated Cudy WR1300 V4.0 router (firmware
`2.5.41-20261014-101624`) showed DHCP enabled for `192.168.10.10` through
`192.168.10.250`, with Preferred DNS `192.168.10.1` and a 120-minute lease.
An existing IP/MAC binding maps the Lenovo Wi-Fi MAC `a0:51:0b:80:19:57` to
`192.168.10.78`; it was already present and was not changed. A DHCP renewal
kept the Lenovo at `192.168.10.78` on `wlp107s0`. IPv6 is disabled, there are
no port-forward entries, and both guest Wi-Fi bands are disabled. The router
admin page is reachable by IP at `http://192.168.10.1`. No router DNS or other
settings were changed.

A read-only SSH check on 2026-11-09 confirmed `/usr/bin/dig`, `/usr/bin/age`,
`/usr/sbin/nft`, Docker Compose 5.7.0, and `/usr/bin/openssl` are available on
the Lenovo. systemd-networkd is active, and the host resolver is still
`192.168.10.1`.

See the [11 November maintenance record](../../../docs/home-server-maintenance-audit-2026-11-11.md#deployment-record) for current health checks and rollback paths.

## Wired LAN (2026-11-16)

The Lenovo uses a USB gigabit adapter (`enx00e04c295520`, MAC
`00:e0:4c:29:55:20`) as its primary link. It owns `192.168.10.78` statically
([netplan/50-home-ethernet.yaml](netplan/50-home-ethernet.yaml), default route
metric 100). Wi-Fi `wlp107s0` stays up as a backup at `192.168.10.79` with
metric 600; see [netplan/wifi-backup-override.md](netplan/wifi-backup-override.md).
The AdGuard, Caddy and Home Assistant rules, the preflight script and UFW accept
LAN traffic on the wired interface. [sysctl-home-lan-arp.conf](sysctl-home-lan-arp.conf)
stops the Wi-Fi link from answering ARP for `.78`.

Router reservation to set: `.78` -> `00:e0:4c:29:55:20`, `.79` -> Wi-Fi MAC
`a0:51:0b:80:19:57`. Anywhere this README says the Lenovo's Wi-Fi MAC owns
`.78` or that rules match `wlp107s0`, read it as the wired adapter.

## Network and service design

| Listener | Bind | Use |
| --- | --- | --- |
| AdGuard DNS TCP/UDP 53 | `192.168.10.78` | LAN DNS filtering and local A rewrites; loopback is allowed for the Lenovo's direct health probe |
| AdGuard setup UI TCP 3000 | AdGuard first-run default | Loopback SSH tunnel only; nftables drops remote TCP 3000 |
| AdGuard UI TCP 13000 | `127.0.0.1` | Ongoing administration over SSH forwarding |
| Caddy HTTPS TCP 443 | `192.168.10.78` | `ha.home.arpa` and `beszel.home.arpa` |
| systemd-resolved DNS TCP/UDP 53 | Existing loopback stubs | Lenovo's independent host resolver |
| Tailscale Serve HTTPS 443 and 8443 | Existing Tailscale address | Existing remote Home Assistant and Beszel access |

AdGuard's upstream is `https://cloudflare-dns.com/dns-query`, bootstrapped with
`1.1.1.1` and `1.0.0.1`. Keep AdGuard DHCP, private reverse lookups, encrypted
DNS listeners, and tailnet DNS integration disabled. Start with the default
AdGuard DNS filter and one custom probe rule,
`||home-server-network-probe.invalid^`. Set the query-log retention to 24
hours during the seven-day pilot, then disable per-query logging and retain
aggregate statistics. Set IPv4 blocking mode to `Null IP (0.0.0.0)` so the
health probe can distinguish this filter rule from an ordinary NXDOMAIN
response. Document each narrow allow rule with the affected app and reason.

Add these AdGuard rewrites:

| Name | Type | Value |
| --- | --- | --- |
| `ha.home.arpa` | A | `192.168.10.78` |
| `beszel.home.arpa` | A | `192.168.10.78` |

Caddy uses its internal CA and stores the complete CA state below
`/var/lib/home-server-network/caddy/data`. It listens on the LAN IPv4 address
only, serves HTTP/1.1 and HTTP/2 over TCP, and does not open HTTP redirects or
HTTP/3 listeners. Keep the Caddy admin API disabled. Preserve Home Assistant's
native login and Beszel's password login. Leave `BESZEL_APP_URL` pointing at
the existing Tailscale URL so notification links continue to work remotely.

## Install and first-run setup

Run from the reviewed repository commit. Authenticate sudo in the same
persistent SSH session that will run all privileged commands, then use only
`sudo -n`. Stop if the source PR is not reviewed, the address reservation is
not in place, or `sudo -n` fails. Do not change the collector, Docker daemon,
Tailscale Serve, or WD mounts for this deployment.

1. Record the router model, existing DHCP/DNS values, IPv6 RDNSS/DHCPv6 DNS,
   WAN forwards, guest LAN boundaries, and router-admin IP. Save the existing
   DHCP configuration. Reserve `192.168.10.78` for the Lenovo's Wi-Fi MAC and
   renew its lease. Confirm the address before continuing.
2. Install the reviewed files with these destinations and modes:

   | Source | Destination | Mode |
   | --- | --- | --- |
   | `compose.yaml` | `/opt/home-server-network/compose.yaml` | root:root 0644 |
   | `Caddyfile` | `/etc/home-server-network/Caddyfile` | root:root 0644 |
   | `nftables/home-server-network.nft` | `/etc/nftables.d/home-server-network.nft` | root:root 0644 |
   | `scripts/preflight.sh` | `/usr/local/libexec/home-server-network-preflight` | root:root 0755 |
   | `scripts/backup.sh` | `/usr/local/sbin/home-server-network-backup` | root:root 0750 |
   | `../monitoring/network_health.py` | `/opt/home-server-monitoring/network_health.py` | root:root 0644 |
   | `systemd/*.service` | `/etc/systemd/system/` | root:root 0644 |
   | `systemd/*.timer` | `/etc/systemd/system/` | root:root 0644 |
3. Provision `/etc/home-server-network/backup-recipient` as root:root 0644
   containing the owner's public `age` recipient. It is an encryption
   recipient, not a decryption key. Never place the private identity on the
   Lenovo. Create `/var/lib/home-server-network/adguard/{conf,work}` as
   root:root 0700. Create `/var/lib/home-server-network/caddy/{data,config}`
   owned by UID/GID 1000, mode 0700. Create
   `/var/backups/home-server-network` as root:root 0700 and
   `/var/lib/home-server-network/exports` as root:root 0755. The canonical
   encrypted recovery points stay root-only. The only backup data readable by
   other local users is a second age-encrypted export copy and its hash. The
   public Caddy root certificate is also readable after it is generated.
4. Run `nft --check -f /etc/nftables.d/home-server-network.nft` to validate the
   dedicated table. Confirm the existing `inet homeassistant` table remains
   present after loading the new firewall service. Confirm the new table drops
   TCP 3000 from non-loopback interfaces and permits only source
   `192.168.10.0/24` on `wlp107s0` to the DNS and HTTPS listeners. The only
   other exception is DNS to that same address on loopback, for the local
   Healthchecks probe; no remote interface is opened by this exception.
5. Run `systemctl daemon-reload`, enable and start
   `home-server-network-firewall.service`. Pull both pinned images by digest,
   then validate the Caddyfile with the pinned Caddy image. Enable and start
   `home-server-network.service`. The preflight waits up to two minutes for
   the reserved address, confirms the firewall table and Docker, and blocks
   startup if any prerequisite is missing. systemd retries every ten seconds
   without a start limit when the LAN address or Docker check is unavailable.
   The firewall unit must load successfully before this service starts. Both
   images are pinned by multi-architecture digest. Record the source commit
   and running image digests in this runbook after rollout.
6. Open the first-run UI with
   `ssh -N -L 13000:127.0.0.1:3000 home-server` and browse to
   `http://127.0.0.1:13000`. In the wizard set the admin listener to
   `127.0.0.1:13000`, DNS listener to `192.168.10.78:53`, and create a unique
   administrator password in the owner's password manager. Add the upstream
   and bootstrap addresses above, disable DHCP and private reverse lookups,
   and enable the default AdGuard DNS filter. After setup, stop using the
   wizard port. Reach the ongoing UI with
   `ssh -N -L 13000:127.0.0.1:13000 home-server`.
7. Add the two A rewrites and the custom blocked probe rule. Set IPv4 blocking
   mode to Null IP and query-log retention to 24 hours for the pilot. Confirm
   the probe rule returns `0.0.0.0`, LAN DNS succeeds over UDP and TCP, and a
   remote scan cannot reach port 53, 3000, or the LAN-bound 443 listener. After
   first-run setup, inspect `ss -lntup`: TCP and UDP 53 must listen only on
   `192.168.10.78`; port 53 must not listen on wildcard, tailnet, or IPv6
   addresses. The nftables input rules also drop TCP/UDP 53 on every
   non-loopback interface unless the packet arrived from the LAN through
   `wlp107s0` to `192.168.10.78`.
8. Verify `ha.home.arpa` and `beszel.home.arpa` over HTTPS. Confirm the
   internal CA root fingerprint on the Lenovo with
   `openssl x509 -in /var/lib/home-server-network/caddy/data/caddy/pki/authorities/local/root.crt -noout -fingerprint -sha256`.
   Copy only the public root to the existing readable exports directory with
   `sudo -n docker compose -f /opt/home-server-network/compose.yaml cp caddy:/data/caddy/pki/authorities/local/root.crt /var/lib/home-server-network/exports/caddy-root.crt`,
   then run `sudo -n chown root:root /var/lib/home-server-network/exports/caddy-root.crt`
   and `sudo -n chmod 0644 /var/lib/home-server-network/exports/caddy-root.crt`.
   Fetch it on the Mac with
   `scp home-server:/var/lib/home-server-network/exports/caddy-root.crt .` and
   compare the SHA-256 fingerprint before trusting it in the device's system
   certificate store. Keep the CA private key on the Lenovo and in encrypted
   recovery archives.
9. Create or verify the Healthchecks check with the command in Monitoring.
   Enable and start `home-server-network-health.timer`. Add the Beszel DNS
   monitor specified under Monitoring and confirm response-time samples.

If Caddy routes produce Home Assistant 400 responses, inspect its existing
HTTP settings and back up the current configuration. Enable
`use_x_forwarded_for` if needed and merge `127.0.0.1` into the existing
`trusted_proxies` list. Validate Home Assistant's configuration before
restarting only that service. Test login and live
dashboard WebSocket updates through Caddy and the existing Tailscale route.
Verify Beszel login, its connected agent, notification links, and fresh data
through both access paths.

## Seven-day pilot and DHCP cutover

1. Record the Mac's current Wi-Fi DNS setting, then set its DNS server manually
   to `192.168.10.78`. Do not alter router DHCP yet. Check normal A and AAAA
   lookups, UDP and TCP DNS, the blocked probe name, both rewrites, Caddy
   certificate trust, Home Assistant, Beszel, banking, streaming, VPN, and
   household apps. Confirm AdGuard query visibility for the Mac and verify a
   second automatic-DHCP device still uses the router's original resolver.
2. During the pilot stop AdGuard, confirm the Mac loses DNS, restore the Mac's
   recorded original setting (automatic if that was the original setting),
   and confirm internet DNS recovers from the router. Confirm the Lenovo still
   resolves external names through its
   independent resolver and the router is reachable by IP. Start the stack,
   reboot the Lenovo in an attended window, and repeat DNS, HTTPS, Tailscale,
   Home Assistant, Beszel, collector freshness/acknowledgements, and existing
   backup checks.
3. Create and run an encrypted recovery point, then pull it to the owner's Mac
   with `pull-recovery.sh home-server /path/to/age-identity`. Verify SHA-256
   and test-decrypt all retained recovery points. Run
   `verify-recovery.sh /path/to/age-identity "$HOME/Library/Application Support/Home Server Network Backups/<archive>"`
   to extract the newest point into a private temporary directory, validate
   AdGuard and Caddy configuration with pinned images on a networkless Docker
   network, and verify both saved Caddy certificate chains. The verifier
   deletes its temporary plaintext on exit. Do not run a second live AdGuard
   or Caddy instance on the LAN. Check the Healthchecks signal and confirm one
   Down and Up ntfy notification during the pilot.
4. After seven successful days and the failure/restore checks, update the
   router LAN DHCP DNS to advertise only `192.168.10.78`. Keep WAN DNS
   independent. Inspect IPv4 and IPv6 DNS advertisements and actual queries on
   desktop, mobile, and a representative IoT or guest device. If the router
   injects a competing resolver on the target LAN, restore the saved setting
   and keep the pilot client-only.
5. For unreliable DNS or critical app breakage, open the router by IP, restore
   the prior DNS advertisement, renew leases or reconnect clients, and verify
   public resolution on desktop and mobile. Review the first 48 hours after
   cutover before recording completion.

The single-Lenovo design intentionally has no second resolver. A prolonged
Lenovo outage requires the documented router rollback. Do not add router
forwards, Tailscale Funnel, AdGuard DHCP, or Tailnet DNS settings.

## Monitoring, backups, and updates

Caddy's Docker health check uses a loopback-only HTTP listener at
`127.0.0.1:8181/healthz`. The LAN client check exercises the two TLS virtual
hosts and their backends with the trusted internal CA. AdGuard's Docker
probe resolves the local Home Assistant name. Its external DNS check covers
upstream resolution, filtering and local rewrites.

The dedicated `home-server-network-health.timer` runs every five minutes. Its
check queries AdGuard directly at `192.168.10.78` for public A records over
UDP and TCP, the deterministic blocked test name, and both local rewrites.
Only sanitized failure codes are sent to Healthchecks.io. The check uses the
existing root-only Healthchecks ping key and gets an independent slug,
`home-server-network`, configured for a 300-second period, 300-second grace,
and the existing ntfy notification route. The HTTPS heartbeat uses the
Lenovo's independent system resolver. The existing host heartbeat remains a
separate signal. Create or verify this Healthchecks check before enabling the
timer with the existing root-only Management API key:

After AdGuard is live, add one Beszel Network Monitor for the `home-server`
system. Use target `example.com`, protocol `DNS`, DNS server `192.168.10.78`,
and a 300-second interval. The Beszel 0.21.1 agent supports a per-monitor DNS
server, so this check queries AdGuard directly even though the Lenovo's normal
resolver remains independent. Confirm response time and loss samples appear
before enabling any Beszel loss alert. This monitor measures basic resolver
availability; the Healthchecks probe also verifies the blocked name and both
local rewrites. Beszel's HTTP monitor cannot reach `ha.home.arpa` through the
Lenovo's normal resolver under this design, so keep Caddy checks in the
owner-attended HTTPS acceptance steps.

Create or verify the Healthchecks monitor on the Lenovo with the existing
root-only Management API key:

```sh
sudo -n /usr/bin/python3 /opt/home-server-monitoring/healthchecks_manage.py \
  ensure home-server-network --period 300 --grace 300 --notify ntfy
```

The Healthchecks key and ntfy notification configuration are supplied by the
existing C2 setup. Review the sanitized command output and confirm one Down
and Up notification during the pilot. Do not print or copy either key or ping
URL.

After initial setup and every approved config or image change, run
`systemctl start home-server-network-backup.service` during an owner-attended
window. It briefly stops DNS and HTTPS while the network stack is stopped to
take a consistent archive containing the live AdGuard
configuration, Compose release pins, Caddyfile, complete local PKI directory,
and local leaf certificates. It age encrypts to the owner's public recipient,
keeps the canonical archive root-only under `/var/backups/home-server-network`,
and publishes a read-only encrypted copy under `/var/lib/home-server-network/exports`
for the owner's Mac pull. It retains three host recovery points and restarts
the stack on success or failure. It excludes query logs, stats, and downloaded
filter lists. The Mac pull script verifies the hash and age decryption,
validates the compressed tar stream without extracting secrets, and retains
the newest three verified recovery points. Keep the identity on the Mac and
separately retrievable from the owner's password manager.

Update AdGuard and Caddy one at a time. Review release notes, pin the next
digest, take and verify a recovery point, then replace only the service being
updated. Repeat the DNS/HTTPS tests and confirm existing remote paths, fresh
collector observations and acknowledgements, and the existing backup timers.
Keep the previous digest and its recovery point together for rollback.

## Upstream references

- [AdGuard Home Docker deployment](https://github.com/AdguardTeam/AdGuardHome/wiki/Docker)
- [AdGuard Home configuration](https://github.com/AdguardTeam/AdGuardHome/wiki/Configuration)
- [Docker firewall behavior](https://docs.docker.com/engine/network/packet-filtering-firewalls/)
- [Caddy automatic HTTPS](https://caddyserver.com/docs/automatic-https) and [Caddyfile options](https://caddyserver.com/docs/caddyfile/options)
- [Home Assistant HTTP proxy settings](https://www.home-assistant.io/integrations/http/)
- [Beszel reverse proxy](https://beszel.dev/guide/reverse-proxy) and [network monitors](https://beszel.dev/guide/network-monitors)
- [RFC 8375: home.arpa](https://www.rfc-editor.org/rfc/rfc8375.html)
