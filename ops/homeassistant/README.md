# Home Assistant operations

This folder holds the host backup job for the Home Assistant Container running on the Lenovo. It is separate from `home-collector` and does not change the collector image, SQLite spool, or backup timer.

## Network boundary and remote access

- The `homeassistant` container uses host networking and listens on port `8123` on all host addresses.
- **Tailnet only since the 9 Dec 2026 pentest** ([remediation](../../docs/home-server-pentest-remediation-2026-12-09.md)): `nftables/homeassistant.nft` accepts `8123` and go2rtc's WebRTC port `18555` (TCP/UDP) only on loopback and `tailscale0`, and drops them from the LAN, including IoT devices. Single LAN devices that truly need HA go in its `lan_allow_v4` set. Use the Serve URL at home too. HA locks out an address after 5 failed logins (since 10 Dec; set in `.storage/http`, with the Serve proxy `127.0.0.1` trusted so bans hit the real client). The container healthcheck probes `/manifest.json`; never point a local check at `/api/` without a token, or HA bans `127.0.0.1`. Notes below about LAN access describe the earlier state.
- UFW is enabled with inbound deny and outbound allow. It permits the home LAN IPv4 subnet (`192.168.10.0/24`), home LAN IPv6 ULA/link-local traffic, and traffic arriving through `tailscale0`. Other inbound sources are denied.
- The chosen Home Assistant name is `jarvis.household.klingbiel.org`; the deployed dashboard remains at `household.klingbiel.org`. The public DNS zone is hosted by Google Cloud DNS, but the current `gcloud` login needs reauthentication. A public record for `jarvis.household.klingbiel.org` does not exist.
- Preferred internal URL: `http://jarvis.household.klingbiel.org:8123`, backed by a router local-DNS override and a DHCP reservation for the Lenovo. Neither router setting has been applied yet. Until then, `http://192.168.10.78:8123` works on the LAN.
- Preferred remote URL: `https://home-server.tail26188d.ts.net`, using Tailscale Serve to proxy to `http://127.0.0.1:8123`. The owner enabled HTTPS and the HA route was added on 2026-11-03; the existing diagnostics mapping on port `8766` remains intact. A no-credential request over Tailscale returned HTTP 200 before and after the 2026-11-09 14:09 Home Assistant recreation and after the 14:30 reboot; this confirms an HTTP response, not an authenticated user workflow. Keep access tailnet-only; do not create a public port forward.
- Tailscale's HTTPS certificate is issued for the `home-server.tail26188d.ts.net` name. Enabling it publishes that name in public certificate-transparency logs. The custom `jarvis.household.klingbiel.org` name needs its own certificate and local DNS plan before it can safely replace the Tailscale URL remotely; a plain CNAME would leave the browser certificate name mismatched.
- A read of the Lenovo's compiled Tailscale netmap on 2026-11-09 showed TCP/UDP allowed from its matched source ranges to ports `1-8765` and `8767-65535`, plus ICMP/ICMPv6; direct port `8766` is excluded. Direct access to HA's HTTP port `8123` is therefore allowed for peers matched by those ranges, in addition to the tailnet-only HTTPS Serve route. The owner confirmed five intended household devices and explicitly accepted this broad scope. Host UFW allows inbound traffic on `tailscale0`, so the compiled Tailscale policy is the peer-level boundary. Preserve owner SSH and the existing diagnostics route if the policy changes later. The current Serve routes are recorded in [the home-server Tailscale baseline](../home-server/tailscale-serve.md).
- Home Assistant Core 2026.10.4 manages reverse-proxy trust under Settings > System > Network > HTTP server. The 2026-11-09 HTTP 200 response through Serve confirms the route responds, but the configured trusted-proxy value was not read. Before narrowing direct access, confirm the trust remains limited to Tailscale Serve's observed loopback source (`127.0.0.1`); the Home Assistant UI applies this setting and restarts the container.
- The owner supplied WR1300 console screenshots on 2026-11-09. The static IPv4 port-forward table is empty, IPv6 is disabled, and remote router management is off. UPnP is enabled and shows four dynamic UDP mappings for Tailscale peers; these map to Tailscale's UDP listener, not Home Assistant. The SPI firewall is on, DoS protection is off, and WAN ping response is on. Local Managers is set to All Devices and HTTPS Only is off, so local router management remains available over HTTP to LAN devices. No router settings were changed. This supersedes the earlier incomplete IGD-only observation; DHCP reservation and local-DNS support still need separate review if used.

## Home Assistant container access

- The deployed Compose definition uses host networking, `privileged: false`, drops all Linux capabilities and adds only `NET_ADMIN` and `NET_RAW`. `/run/dbus` remains read-only and `/config` remains writable. Docker's `json-file` logs are bounded at 10 MiB × 3. The root filesystem remains writable.
- This capability set preserves the configured Bluetooth integration's documented D-Bus and network capability prerequisites ([Home Assistant Bluetooth integration](https://www.home-assistant.io/integrations/bluetooth)). The restored Core 2026.10.4 configuration started in an isolated container with the reduced capability set; that startup check had no network or D-Bus socket, so it does not prove device integrations work.
- Current source attribution found the dynamic UDP sockets are used by configured TP-Link Kasa discovery and the dynamic TCP callback by configured UPnP event subscriptions. Home Assistant also listens for SSDP and mDNS. Host networking is retained to preserve those local discovery and callback paths. The ports are ephemeral. The configured Bluetooth integration remains unverified against a live controller; the host currently reports no active BlueZ controller.
- Production recreation and health checks are recorded in the [Section B plan](../home-server/section-b-plan.md). After the capability reduction, verify integrations used by the household before treating this part of Section B as accepted.

The separate household HA account, the wife's Tailscale membership, and both iOS Companion app setups still need owner setup.

## Automatic updates

`homeassistant-update.timer` runs `auto_update.py` daily at 06:30 SAST, after the 06:15 backup (since 30 Dec 2026).

- It installs the newest stable release, except a month's first release (`x.y.0`), which waits for its first patch.
- It needs a verified off-site backup less than 26 hours old and 10 GB free, and shares the backup's lock.
- It stops Home Assistant, copies `config` to `/opt/homeassistant/rollback/config`, pins the new digest in `/opt/homeassistant/.env` and starts it. If the release is unhealthy, in recovery mode or restarting after 7 minutes, it restores both the config copy and the old image, and does not try that release again (`/var/lib/homeassistant-update/state.json`).
- Failures go to the owner's phone through ntfy. Successful updates are only in the journal.
- A missed day is not caught up later, so a power cut cannot cause an evening restart.
- Custom integrations (Fluvy, Sonoff) are not updated: HACS was never set up, so they need a manual update. A broken custom integration does not trigger a rollback.
- Home Assistant is no longer in the weekly image review.

Check: `sudo journalctl -u homeassistant-update -n 20` or `sudo python3 /opt/homeassistant/auto_update.py --check` (this downloads the image but installs nothing). Pause: `sudo systemctl disable --now homeassistant-update.timer`. Tests: `python3 -m unittest test_auto_update` in this folder.

A manual rollback must restore `rollback/config` together with the old digest: an older release cannot open a database that a newer one has migrated.

## Phone app works away from home but not on home Wi-Fi

The Companion app switches to its **internal URL** on the home Wi-Fi. If that is still `http://192.168.10.78:8123`, it has been blocked since the 10 Dec firewall change, even with Tailscale on. Set the internal URL to the Serve URL, or clear it.

## Encrypted backups

- Source: `/opt/homeassistant/config`, including `.storage` and the Recorder database.
- A clean container stop is used briefly so the SQLite database and configuration files form one consistent snapshot.
- The archive is age-encrypted to the public recipient already configured at `/etc/home-collector/backup.env`.
- The encrypted archive is kept root-only under `/var/backups/homeassistant/` and uploaded to the separate `homeassistant/` prefix in the existing private `home-collector-backups` R2 bucket.
- Uploads are read back and compared byte-for-byte. The private age identity stays on the owner's Mac.
- `homeassistant-backup.timer` runs daily at 06:15 SAST, after the collector's 06:00 backup window. Cloudflare lifecycle deletes objects under `homeassistant/` after 30 days; local archives in `/var/backups/homeassistant/` are not pruned.
- The backup script calls the shared R2 budget guard before upload, and that guard is installed on the Lenovo. Its root-only, read-only `r2ingest` alias successfully listed the separate `investments-ingest` bucket. The guard warns at 5 GB and refuses a new upload if projected current object size reaches 7 GB or total usage cannot be verified. The guard permitted a round-trip-verified backup on 2026-11-09.
- First verified archive: `homeassistant-20261103T075511Z.tar.gz.age`.
- The verified 2026-11-04 R2 object `homeassistant-20261104T041559Z.tar.gz.age` (28,564,336 bytes) passed age decryption, Recorder integrity, Core 2026.10.4 `check_config`, and isolated startup checks.
- After the 2026-11-09 host update and reboot, a new encrypted archive `homeassistant-20261109T125735Z.tar.gz.age` was uploaded and read back byte-for-byte at 14:57 SAST. The backup service recorded a successful current-boot exit, and the C2 backup health failure cleared on the next check.

Install the script at `/opt/homeassistant/backup-r2.sh` with mode `0750`, and install the systemd service and timer under `/etc/systemd/system/`. Enable the timer with `systemctl enable --now homeassistant-backup.timer`.

Check the last run with:

```sh
sudo systemctl status homeassistant-backup.service --no-pager
sudo journalctl -u homeassistant-backup.service -n 30 --no-pager
sudo rclone size r2backup:home-collector-backups/homeassistant
```

## Restore check

Copy an encrypted archive to a private temporary directory on the Mac, decrypt it there with `~/.config/home-collector/identity.txt`, and extract only into a mode-0700 scratch directory. Check `config/home-assistant_v2.db` with SQLite `PRAGMA integrity_check` and run Home Assistant's `check_config` against the restored directory using the matching Core version. Never decrypt the archive on the Lenovo or replace the live `/opt/homeassistant/config` during a restore exercise.

The restore exercise was repeated on 2026-11-04 using the latest R2 object. The archive was decrypted on the Mac into a private scratch directory; the Recorder database passed `PRAGMA integrity_check`, and `check_config` passed with Core 2026.10.4. A disposable instance reached its loopback API in a `--network none` container with no published ports. The container and scratch files were removed afterward. No live Home Assistant service or config was changed.

The host replacement procedure, including collector generation reconciliation,
is in the [home server backup and recovery baseline](../../docs/home-server-recovery.md).
