# Section B — Security and host baseline plan

**Status (2026-11-09):** Bounded Docker logs were deployed to Home Assistant
over Tailscale at 14:09 SAST after refreshing the media and backup gates. The
running container reports `json-file` rotation at 10 MiB × 3, retains the same
image digest, and returned HTTP 200 locally and through Tailscale Serve. The
prior host Compose file is preserved at
`/opt/homeassistant/compose.yaml.pre-section-b-20261109T140927`. Ubuntu updates
were installed and the server rebooted at 14:30 SAST. The collector and Home
Assistant recovered; a new encrypted Home Assistant backup passed its R2
round-trip check at 14:57 SAST, clearing the backup health failure. The owner
reviewed and approved reconciling the NVMe error-log baseline from 13,565 to
13,566 for one stable `Invalid Field in Command` entry. The previous root-owned
baseline is preserved on the host. The probe, maintenance completion, and full
C2 health run passed at 15:39 SAST; the aborted maintenance state was cleared
and all monitor pings were accepted. No firewall, Tailscale policy, or router
setting changed. The collector remained running with zero restarts.

## Outcome

Document and reduce unintended network exposure, establish the actual
requirements for Home Assistant's exceptional container privileges, bound its
Docker logs, and complete host maintenance without interrupting recovery work.

## Live baseline refreshed on 2026-11-09

The Mac connected to `home-server.tail26188d.ts.net`, which resolved to
`100.65.165.88`; the remote SSH banner identified Tailscale. `tailscale serve
status` reported three tailnet-only routes:

| Listener | Backend | Role |
| --- | --- | --- |
| HTTPS 443 | `127.0.0.1:8123` | Home Assistant |
| HTTPS 8443 | `127.0.0.1:8090` | Beszel Hub |
| TCP 8766 | `127.0.0.1:8765` | Read-only collector diagnostics |

UFW is active with deny-inbound and deny-routed defaults. It allows inbound
traffic from `192.168.10.0/24`, IPv6 ULA/link-local traffic on the Wi-Fi
interface, and inbound traffic on `tailscale0`. The compiled Tailscale
netmap allows TCP/UDP on ports 1–8765 and 8767–65535, and ICMP/ICMPv6, from
its matched source ranges; direct port 8766 is excluded. Direct access to Home
Assistant port 8123 is therefore permitted to the source peers matched by the
current policy. A read-only IGD mapping enumeration found one entry whose
description labels it `NAT-PMP 41644 udp`: external UDP 41644 to the server's
`tailscaled` UDP 41641 listener; no other IGD entries were returned. No
separate NAT-PMP query was run. TCP handshakes from the office to WAN IPv4
ports 443, 8123, 8443, 8766, 40487 and 18555 were refused. The Lenovo has no
globally routable IPv6 address or default IPv6 route. Static router forwards,
separate NAT-PMP state, and the router's IPv6 inbound policy still require
console review; see the [Tailscale and router record](tailscale-serve.md).

A no-credential HTTPS request over the 443 Serve route returned HTTP 200 from
the office. This is response evidence only; no authenticated workflow was
checked.

The current Home Assistant listener snapshot was:

- `8123/tcp` on IPv4 and IPv6, owned by the Home Assistant Python process.
- `40487/tcp` on `192.168.10.78`, plus `37230/udp` and `58794/udp` on all
  interfaces, also owned by that process. These ports can vary across
  snapshots; their exact integration purposes are not established.
- SSDP `1900/udp` and mDNS `5353/udp` owned by Home Assistant.
- go2rtc `18554/tcp` on loopback and `18555/tcp` on all interfaces.
- No Docker-published ports were added for Home Assistant; it uses host
  networking. The collector remains outside this change.

Docker reports Home Assistant running with `privileged: true`, host
networking, a writable root filesystem, no health check or resource limits,
and `/config` read-write plus `/run/dbus` read-only. Its live `json-file` log
configuration has no limits. Do not reduce privilege or disable host
networking until a compatibility test explains which integrations require
them.

## Concurrent media and storage state checked before work

At 13:18 SAST on 2026-11-09, the WD was mounted as ext4 at
`/srv/home-storage` with 3.6 TiB total, 992 GiB used and 2.6 TiB available.
The photo-library notes say the still-image `Fotos` copy is paused at the
owner's request. Its hidden partial staging set is unverified and must remain
untouched. Three smaller Mac batches and the Lightroom source bundle are
reported verified. The live check found no system or user systemd jobs,
matching common copy/hash processes, tmux/screen sessions, or user copy/hash
processes. Treat that as a point-in-time observation, not proof that an
unidentified job cannot resume. Before maintenance, inspect the media
operation record and identify any resumed transfer by its actual PID/cgroup,
lock, or manifest; if its state cannot be determined, stop before restarting
Home Assistant or rebooting and ask the owner.

At 13:20 SAST, the Home Assistant R2 backup, collector R2 backup, WD local
backup, and WD backup monitor services were all inactive with successful last
results. Their last exits were 06:17, 06:05, 07:03, and 11:23 SAST
respectively. The two R2 jobs verify their round trips; the WD monitor's 11:23
UP notification was confirmed by the owner. Recheck service state and latest
verified success immediately before a maintenance action.

At 13:54 SAST, an unprivileged refresh over Tailscale again found no systemd
jobs. The process-name/cgroup inventory showed no visible copy or hash process;
the WD remained mounted `rw,noatime` with 992 GiB used and 2.6 TiB available.
The HA R2, collector R2, WD backup, and WD backup monitor services were still
inactive with `Result=success`; their last exits remained 06:17, 06:05, 07:03,
and 11:23 SAST. Tailscale Serve still showed the three tailnet-only routes on
443, 8443, and 8766. These are point-in-time checks and do not establish that
an unidentified transfer cannot resume. `sudo -n true` reported that a
password is required; no privileged command or production change followed in
that attempt. The owner later unlocked sudo, and the next media and backup
checks passed before the 14:09 deployment. Future privileged maintenance still
requires a live `sudo -n` check and fresh media/backup gates.

At 14:07 SAST, immediately before the Home Assistant log rollout, the refreshed
systemd and process checks again found no jobs or common copy/hash process. The
WD was still mounted `rw,noatime` with 992 GiB used and 2.6 TiB available. Its
hidden `Fotos` partial directory remained present with its recorded 13:09
modification time. The owner-only operation marker read `COMPLETE verified`
with a 2026-11-07 timestamp, predating the 2026-11-09 note that the `Fotos`
copy was paused; it was not treated as verification of that partial set. The
four backup services were inactive with successful runs at 06:17, 06:05, 07:03,
and 11:23 SAST. The local `stable` tag matched the running Home Assistant image
digest `sha256:23f4dfbb69ce76315dbc4de7915504f1c2dcecd7ca2648113a493a385972e133`.

At 14:09 SAST, the tracked Compose file was installed after backing up the
previous host file to the path above. Compose config validation passed. Only
the `homeassistant` service was recreated, with image pulls disabled. Docker
then reported `max-size=10m`, `max-file=3`, the same image digest, and a running
container. Home Assistant returned HTTP 200 locally and from the office over
the tailnet Serve route. The collector remained running with zero restarts;
the `Fotos` partial directory timestamp and WD capacity were unchanged, and no
systemd jobs were left active. The sudo lease had expired during the earlier
13:54 attempt; after the owner unlocked it, the 14:07 gates passed and the
rollout completed. The deployed Compose SHA-256 is
`220c6297c5421bb0b364ffcc2be56f9928a4f867e99d93293aa39879c8069696`; the
preserved prior Compose SHA-256 is
`c032feac480735c31b89bd089d0b6ab629c675a638ef7fbfcda1563d05cabac9`.

At 14:25:41 SAST, the reviewed `apt-get full-upgrade` transaction completed
successfully: 31 packages upgraded, 8 newly installed, and none removed. It
included kernel `7.0.0-43`, Docker 29.9.3, Compose 5.7.0, systemd 259.9, and
Tailscale 1.104.5. No package upgrades remained and `dpkg --audit` was empty.
The pre-maintenance gates passed, including inactive successful backup services,
no active systemd jobs or visible media copy/hash process, ample root/WD
capacity, AC power, and unchanged `Fotos` partial metadata. The documented
maintenance-start service was started before the package transaction. The
server rebooted and returned to Tailscale at 14:30:44 SAST on kernel
`7.0.0-43-generic`.

The post-reboot host checks at 14:44 SAST found no active systemd jobs. The WD
remained mounted `rw,noatime` at 992 GiB used / 2.6 TiB available, and the
unverified `Fotos` partial directory remained unchanged at 13:09:45 SAST. The
collector diagnostics endpoint reported current data, a durable observation
and cloud acknowledgement at 12:42:30Z and 12:42:32Z, zero pending or
quarantined batches, and a verified off-device backup. Home Assistant returned
HTTP 200 and the Tailscale SSH route remained available. The first post-reboot
health runs reported both backup and storage failures; `home-server-health`
and `home-server-nvme@nvme0` failed while the kernel-health probe succeeded.

At 14:55 SAST, the sanitized NVMe probe state reported
`nvme_error_log_entries_increased`. A read-only SMART query passed overall:
critical warning 0, spare 100% (10% threshold), 3% used, media errors 0, and
unsafe shutdowns 62. The error-log counter was 13,566 versus the recorded
13,565 baseline; the newest entry reports `Invalid Field in Command`. Its
source and timing are not established, and no matching NVMe error appeared in
the current-boot kernel journal. The counter remained stable at 13,566 across
subsequent probes. After reviewing this evidence, the owner approved
reconciling the baseline to 13,566. The previous live file was preserved at
`/etc/home-server-monitoring/nvme-baseline.json.pre-section-b-20261109T153800`
(SHA-256 `2b0e4a682eab28c210ee6ad4309c6e064e0f2049e005330f9cdf801795f6967b`).
The deployed baseline matches the tracked example (SHA-256
`5eeab965c327470cbb6c26903a7d49bcd9269cbc0d34ab039a9dc195739ed288`). Future
counter increases still require review; this one-time reconciliation does not
disable the probe.

The daily Home Assistant backup had already succeeded at 06:17 SAST before the
reboot, but systemd had no current-boot exit timestamp, which made the C2 backup
check fail. After confirming no active jobs, backup services, or visible common
copy/hash process, unchanged media metadata, and adequate root/WD capacity, the
encrypted backup service was run at 14:57. It uploaded and read back
`homeassistant-20261109T125735Z.tar.gz.age`; the service exited successfully
and recorded its current-boot timestamp. The next health run at 14:58:30
reported only the storage failure, and the backup failure state cleared. The
WD mount and `Fotos` partial metadata remained unchanged. The maintenance
window had been marked aborted at 15:05 SAST. After the approved baseline
reconciliation, the NVMe probe succeeded at 15:39:18,
`home-server-maintenance-complete.service` succeeded at 15:39:28, and the full
health run succeeded at 15:39:41. The maintenance state and all C2 failure
markers were removed; heartbeat also succeeded at 15:39:33. The WD mount and
`Fotos` partial metadata remained unchanged.

`wd-household-expand.service` had a failed run on 2026-11-07, when `resize2fs`
requested a filesystem check. After the 2026-11-09 reboot, its current systemd
state is inactive/success; the historical failure remains in the journal. Do
not rerun that unit; reconcile it before any future WD maintenance. See the
[storage record](../../docs/home-server-storage.md) for the failure and later
post-expansion verification evidence.

## Work sequence

1. **Network boundary (partly complete).** The host firewall, effective
   compiled Tailscale filter, Serve routes, IGD mapping enumeration, and
   selected office-side TCP probes are refreshed above. Review the router
   control plane for static IPv4 forwards, separate NAT-PMP state, and IPv6
   inbound exposure. Review the Tailscale
   policy and intended owner/household peer
   access. Before narrowing direct port access, confirm the HA proxy-trust
   setting and test the 443 route from an authorized client. Preserve owner
   SSH and the three required Serve routes. Do not change either control plane
   until the identities and recovery path are clear.
2. **Listener and container requirements (open).** Attribute the current
   Home Assistant auxiliary listeners to integrations and record which
   interfaces each needs. Test host networking and privilege changes against
   an isolated copy of a verified Home Assistant backup, without mounting the
   live config read-write or touching the collector. Only remove permissions
   shown to be unnecessary; preserve discovery and DBus behavior that the
   household uses.
3. **Bounded logs (deployed and verified).** The tracked
   `homeassistant/compose.yaml` configures Docker's `json-file` driver with
   `max-size: 10m` and `max-file: 3`, matching the collector's existing bound.
   This was deployed on 2026-11-09 after checking the media operation state,
   current container/image, all four backup services, and systemd jobs. The
   prior Compose file is preserved at
   `/opt/homeassistant/compose.yaml.pre-section-b-20261109T140927`. Docker
   reports the limits; the application and tailnet Serve route returned HTTP
   200. Do not truncate existing logs manually.
4. **Patching and reboot (executed and verified).** The reviewed package
   transaction and reboot completed on 2026-11-09 after the documented media,
   backup, storage, and power gates passed. A new verified Home Assistant R2
   backup restored the backup check. After owner-approved reconciliation of the
   one stable NVMe error-log entry, the probe and C2 health checks passed and the
   maintenance window completed. Future counter increases require review. Do
   not restart the historical failed WD expansion unit. Preserve the collector's
   identity and spool.

## Acceptance

- Router static forwards, IGD mapping results, a separate NAT-PMP review, and
  IPv6 exposure are documented; no unintended public Home Assistant endpoint
  remains.
- The current Tailscale policy is documented against the intended peer set;
  direct access is limited to the services each peer needs, with recovery SSH
  retained.
- Every listener has a purpose, binding and access boundary, including the
  dynamic Home Assistant ports.
- Home Assistant's privilege, host-network, DBus and writable-config
  requirements are backed by an isolated compatibility check.
- The deployed Home Assistant Docker log configuration is bounded and the
  application recovers after recreation.
- The required host maintenance reboot completes and all post-reboot service,
  telemetry and backup checks pass.

## Boundaries

- Keep the ingest Worker, queue consumer and classifier unchanged. Do not
  change Tapo collection authority or its read-only behavior.
- Do not alter the collector identity, SQLite spool, source assignments,
  receiver configuration or its deployment.
- Do not inspect, modify or interrupt WD archive data as part of this plan.
- Never use direct LAN SSH when working from the office; connect to the Lenovo
  through its Tailscale MagicDNS name and verify the resolved tailnet address.

See the [product map Section B](../../docs/home-server-product-map.md) and the
[Tailscale/host firewall record](tailscale-serve.md) for the current acceptance
status and access baseline.
