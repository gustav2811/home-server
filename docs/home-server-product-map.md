# Home server product map

This is a product map for improving the Lenovo home server over time. It groups work into sections that can be implemented independently; it is intentionally not an installation spec or a record of every live setting.

The [11 November maintenance record](home-server-maintenance-audit-2026-11-11.md#deployment-record) records the live media, networking, monitoring and image review rollout.

## Product direction

Make the existing Ubuntu server dependable, recoverable, observable, and straightforward to maintain without turning it into a full-time infrastructure project. Preserve working Home Assistant and telemetry services, and add services only when there is a real household use for them.

The server should be able to run routine operations unattended, provide clear and actionable alerts when something needs attention, and have a documented path to recover from host or disk failure.

## Current foundation

- Lenovo laptop running Ubuntu Server, Docker, Home Assistant, the Tapo telemetry collector, and Tailscale.
- Encrypted offsite backups already run to Cloudflare R2 for the collector and Home Assistant. The collector job creates and verifies a consistent SQLite snapshot, then checks its R2 round trip. The Home Assistant job stops cleanly for a consistent config snapshot and checks its R2 round trip. Both restore checks and remaining gaps are recorded in [home server backup and recovery](home-server-recovery.md).
- A collector archive has been decrypted and its SQLite integrity checked. A full replacement-host recovery has not yet been rehearsed.
- A Western Digital WD40NMZW 4 TB USB HDD now provides one ext4 household filesystem at `/srv/home-storage` (about 3.6 TiB). It holds the original archive and space for future household media and local backups. See [home server storage](home-server-storage.md) for the migration, mount and remaining work.
- The laptop has a battery that may provide short power-loss protection. Battery condition and shutdown behavior need review; the router may still lose power.
- Existing services have operational documentation in [Home Collector README](home-collector/README.md) and [Home Collector Architecture](home-collector/ARCHITECTURE.md). Those files remain the authority for the deployed collector, its identity, source assignments, and operations.

## Product areas

### A. Recovery and backup confidence

**Outcome:** Important household services can be restored after data loss, host failure, or a bad update, with clear evidence that backups are usable.

**Work map:**

- Review both existing R2 backup scripts, what data they include, encryption, retention, verification, and restore instructions.
- Perform a controlled restore test for Home Assistant and the collector; distinguish archive/upload verification from application-level recovery.
- Use the WD as shared household storage for the archive, future media libraries and local service backups; the original partitions were inspected and their data copied and checked before consolidation. See [home server storage](home-server-storage.md).
- If suitable, add the WD as an independent local backup destination. Prefer versioned, encrypted backups (for example, Restic) using application-consistent backup inputs; avoid merely mirroring every offsite archive.
- Define local and offsite retention, backup freshness expectations, and behavior when the drive is absent, full, or unhealthy.
- Write a recovery runbook covering a failed disk or replacement host, including Tailscale/SSH, Docker, Home Assistant, telemetry, and recovery-key handling.
- Establish a recurring restore exercise, starting with a small monthly restore check and a broader periodic recovery drill.

**Guardrails:** Never format or repartition the WD until its contents have been reviewed and a deliberate storage layout is chosen. Keep private decryption identities and credentials off the server where they are currently kept. Preserve the collector SQLite spool and follow its documented identity-reconciliation procedure during recovery.

**Acceptance criteria:**

- Home Assistant and collector data have each been restored and checked in an isolated environment.
- The recovery notes identify required data, credentials, dependencies, and any remaining obstacle to restoring on replacement hardware.
- Backup freshness and integrity can be established from the actual recovery points, not just a successful systemd result.

#### A2 — Cloudflare free-tier protection

**Objective:** Keep offsite backups reliable while reducing the chance of unexpected Cloudflare charges. Application-side safeguards reduce risk; they do not provide a provider-enforced spending cap.

**Usage snapshot (4 November 2026, 09:00 UTC):** R2 Analytics reported 1,262,579,672 bytes across 17 objects in `home-collector-backups` and 33,711,923 bytes across 421 objects in `investments-ingest`, 1,296,291,595 bytes total (about 1.30 GB of current object data). The R2 month-to-date totals were 4,942 Class A and 4,974 Class B operations, far below the current 1 million and 10 million free allowances. R2 storage billing uses average GB-month usage, so this current-size snapshot is not the billed monthly storage measurement. See [R2 pricing](https://developers.cloudflare.com/r2/pricing/).

**Current R2 inventory (9 November 2026):** read-only `rclone size` across the two roots configured in the deployed guard returned 2,579,225,731 bytes total. The oldest collector object is timestamped 22 October and the newest 9 November. This is current object size, not billable GB-month usage or a separate review of the excluded ingestion project.

The same 4 November audit observed 82,662 Workers requests across four scripts over 30 days, 159,259 D1 rows read and 645 rows written over 30 days, and a largest D1 database of 233,472 bytes. Those observations were below the then-current Free-plan limits: [Workers](https://developers.cloudflare.com/workers/platform/limits/) and [D1](https://developers.cloudflare.com/d1/platform/pricing/). An account-scoped Billing Read query on that audit returned one monthly `R2 Paid` subscription (`state=Paid`, `intent=PAYGO`, `price=0`) and no others. This confirms R2 Pay-as-you-go billing was enabled then; zero subscription price is not a spending cap. The token was created in the dashboard; its Terraform block is a configuration example, and no Terraform workspace is in use.

A user-supplied Cloudflare screenshot on 9 November shows the default budget alert set to **US$1.00** for December 2026, with one recipient, and US$0.00 of the displayed December budget spent at screenshot time. This confirms the alert configuration, not delivery or a spending cap. The owner reports that Manage Account > Billing > Billable Usage shows $0 usage to date and excludes further billable-usage review from this task. The current Wrangler token has account-read access but no Billing Read scope, so the value remains owner-reported. Budget alerts are informational and do not pause or cap usage.

**Implementation status:** Read-only Wrangler checks on 9 November confirmed the `home-collector-backups` lifecycle policy: delete `home-collector-` objects after 21 days, `homeassistant/` objects after 30 days, and abort incomplete multipart uploads after 7 days. R2 may take up to 24 hours to apply expiry. The owner excludes the separate ingestion project from this work, and it was left unchanged. The in-scope collector backup bucket has no object-lock rule. Local Home Assistant archives are not pruned.

The host pre-upload guard is deployed on the Lenovo. It sums the two configured bucket roots (`home-collector-backups` and `investments-ingest`) plus the new archive, warns at 5,000,000,000 bytes, refuses uploads at or above a projected 7,000,000,000 bytes, and fails closed if usage cannot be read or the destination is not covered. It records a failed collector backup and emits to the local journal and the existing Sentry email route. A scheduled collector backup and Home Assistant R2 backup both succeeded on 9 November. At 10:41 SAST, collector status showed a durable observation at 08:41:46 UTC, cloud acknowledgement at 08:41:50 UTC, zero pending and quarantined batches, synchronized time, and a healthy off-device backup marker. The normal scheduled path has now run; no warning or refusal path was triggered, and actual Sentry email delivery remains unverified. This host-local check does not enumerate other R2 buckets or account writers and is not a Cloudflare-enforced spending cap.

On 9 November, at the owner's direction, the deployed budget helper and two R2 wrappers were synchronized to the current tracked source at `d45e5fc`. Their installed SHA-256 hashes match tracked files, root ownership and mode were preserved, and `bash -n` passed. No backup job was forced. The pre-sync files are preserved under `/var/backups/home-server-r2-sync.snUtuW`; see the [infrastructure baseline](../ops/home-server/README.md).

**Deployment process note:** The lifecycle policy was applied with Wrangler, and the initial Lenovo files/environment were installed directly from this unmerged worktree before review. This bypassed the separate reviewed-operation process recorded after PR #81. At the owner's explicit direction, the three R2 scripts were synchronized on 9 November and backed up for rollback. PR #82 still has no submitted reviews recorded. Future production changes should follow the reviewed-operation process.

**Work map:**

- The owner reports Billable Usage at $0 to date and excludes further billing review from scope. The 4 November subscription query found one R2 Pay-as-you-go subscription.
- The mocked regression check at `bash ops/home-server/tests/test-r2-budget.sh` was previously recorded as passing. The scheduled normal backup path succeeded on 9 November. The warning/refusal paths and an actual Sentry email remain unverified; the owner accepts this level of evidence for now, and no live failure will be forced.
- The owner-provided screenshot confirms a US$1.00 default budget alert for December 2026 and one recipient, and the owner reports Billable Usage at $0 to date. Further billing review is excluded from scope. The screenshot does not establish alert delivery. Pay-as-you-go budget alerts are informational and [do not pause or cap usage](https://developers.cloudflare.com/billing/manage/budget-alerts/).
- `investments-ingest` and further account-level Billable Usage review are excluded from this work at the owner's direction; neither was changed.
- The owner excludes account-wide usage monitoring and review of other Cloudflare products from this work. The Lenovo guard only runs during backup attempts and covers its configured bucket roots.

**Acceptance criteria:**

- The Cloudflare lifecycle rules apply 21-day and 30-day age-based expiration to the collector and Home Assistant prefixes; they do not guarantee 21 or 30 successful daily recovery points if backup jobs fail. The separate ingest bucket is excluded from scope and was not changed.
- The deployed guard is configured to warn, refuse Lenovo uploads when storage cannot be verified or the projected ceiling would be exceeded, and alert without recording success. The mocked regression check covers the normal/warning/blocked upload paths, collector diagnostic update, and Sentry SDK handoff; the normal scheduled path succeeded on 9 November. A real warning/refusal and actual Sentry email delivery remain unverified and are accepted for now by the owner.
- The last subscription query confirmed R2 Pay-as-you-go. Billable Usage is owner-reported at $0 to date; further billing review is out of scope. The screenshot confirms a US$1.00 budget alert configuration, but not delivery. Neither application checks nor provider alerts are a guaranteed charge cap.

### B. Security and host baseline

**Outcome:** Network access and container privileges are understood and limited to what the existing services need.

**Work map:**

- Audit listening ports, Docker published ports, router exposure, and the current Tailscale access model.
- Review firewall rules before enabling or tightening UFW; preserve required LAN, SSH, and Tailscale access.
- Review container users, privileged mode, Linux capabilities, mounts, networks, resource limits, health checks, and Docker socket access.
- Treat Home Assistant host networking as compatibility-sensitive; grant only the capabilities justified by configured integrations, and verify changes against a restored configuration.
- Review Docker log rotation, host patching, SSD health, free space, swap, temperatures, and laptop battery health.
- Keep Tapo collection read-only and retain its existing source authority and access boundaries.

**Acceptance criteria:**

- Every externally reachable host port and Docker-published port is documented with its purpose and access boundary.
- Privileged containers, host networking, and exceptional capabilities are documented with their service requirements and review status.
- Firewall and remote-access behavior are documented without weakening the working SSH or Tailscale paths.

#### B read-only audit status — initial snapshot 2026-11-05

The Lenovo was inspected read-only over SSH at about 12:44 SAST while
`wd-ntfs-archive.service` was active. Neither WD partition, its files, nor the
SSD staging-copy contents were read or changed. No host, container, network,
firewall, mount, update, or service settings were changed. This is a
point-in-time inventory; refresh it before maintenance.

**Network and containers**

- UFW is active with default-deny inbound and routed policies. It permits all
  ports from the home LAN subnet and all traffic on `tailscale0`. A separate
  nftables rule permits Home Assistant port 8123 from loopback, LAN and
  Tailscale, and drops other sources. The current router port-forward/UPnP
  configuration and live Tailscale control-plane ACL were not verified.
- Host listeners observed: SSH `22/tcp` (all interfaces, subject to UFW);
  Home Assistant `8123/tcp` (host network, with the additional nftables rule);
  Home Assistant Python `38403/tcp` (Wi-Fi interface; purpose not identified);
  go2rtc `18555/tcp` (all interfaces); SSDP `1900/udp` and mDNS `5353/udp`
  (Home Assistant); Home Assistant Python `58949/udp` and `60075/udp` (all
  interfaces; exact purpose not identified); and Tailscale transport
  `41641/udp` (all interfaces, explicitly accepted by the Tailscale firewall
  chain). Tailscale-only listeners were `443/tcp` (Serve proxy to Home
  Assistant at `127.0.0.1:8123`), `8766/tcp` (Serve forwarding to
  `127.0.0.1:8765`). Both backends agree with the
  [Serve baseline](../ops/home-server/tailscale-serve.md). The
  `44943/tcp`/`58742/tcp` listeners are tailscaled-managed; their specific
  roles were not identified. Local-only listeners included systemd-resolved
  `53/tcp`/`53/udp`, chronyd `323/udp`, diagnostics `8765/tcp`, and go2rtc
  `18554/tcp`; DHCP client `68/udp` was bound to Wi-Fi. No Tailscale Funnel
  route was reported.
- Neither container has Docker-published ports or a Docker socket mount.
  The collector runs as `10001:10001`, unprivileged, with all capabilities
  dropped, read-only root filesystem, a 512 MiB memory limit, health check, and
  10 MiB × 3 Docker log rotation. It was healthy with current telemetry and no
  pending or quarantined batches.
- In the 5 November snapshot, Home Assistant ran as root with
  `privileged: true`, host networking and a writable root filesystem. Its
  `/config` bind was read-write and `/run/dbus` was read-only. The current
  capability and log settings are recorded in the later 9 November Section B
  refresh below.

**Host health and maintenance**

- The root filesystem is on the internal NVMe SSD: 468 GiB total, 120 GiB used,
  325 GiB available. SMART reported PASSED, zero critical warnings, 100% spare,
  3% wear, and zero media/integrity errors. The cumulative NVMe Error
  Information Log Entries counter was 13,565 and unsafe shutdowns were 62; the
  individual entries were not read during this 2026-11-05 snapshot; see the
  2026-11-06 NVMe error-log follow-up below.
- Memory available was 5.7 GiB. The 4 GiB swap file had about 248 KiB in use.
  CPU package temperature was about 59°C; the highest reported thermal zone was
  60°C, with no critical-temperature time. Battery full-charge capacity was
  39.74 Wh against 48 Wh design capacity (about 83%); charge was 100% at the
  time of inspection.
- Automatic package-list updates and unattended upgrades are enabled. The next
  `apt-daily-upgrade.timer` run was scheduled for 2026-11-06 06:36 SAST. The
  available-update list included Docker, systemd/udev and Tailscale packages.
  A reboot-required marker named `linux-image-7.0.0-42-generic` and
  `linux-base`; no active automatic-reboot setting was found. Do not install
  updates or reboot while the storage copy or checksum comparison is active.
- Docker uses `json-file`; the collector has rotation limits but Home Assistant
  does not. Journald occupied 197.4 MiB, no explicit journal size cap was found
  under `/etc`, and the daily `logrotate.timer` was active.

#### B NVMe error-log follow-up — 2026-11-06

- `smartctl` reported PASSED, zero critical warnings, 100% available spare,
  3% wear, 29°C, and zero media/data-integrity errors. The lifetime error-log
  counter remains 13,565, matching the 2026-11-05 snapshot.
- Reading all 64 error-log slots found one populated record: `Invalid Field in
  Command` on submission queue 0 (the admin queue), command ID `0x001b`. This
  is a rejected command/parameter, not a media error. The NVMe 1.2 log format
  does not include the command opcode, so the originating command or process
  cannot be identified from this record.
- The retained kernel journal showed no NVMe I/O errors, timeouts, or controller
  resets.
- **Status:** NVMe investigation resolved; low priority, monitor only. These
  findings do not justify SSD replacement, firmware intervention, or intensive
  disk testing.

#### B live refresh and implementation start — 2026-11-09

- From the office, the Lenovo was reached over its Tailscale MagicDNS address;
  the connection resolved to `100.65.165.88` and the SSH banner identified
  Tailscale. The live Serve routes are tailnet-only on 443 (Home Assistant),
  8443 (Beszel), and 8766 (read-only collector diagnostics). The compiled
  Tailscale filter still permits broad direct access to ports 1–8765 and
  8767–65535 for its matched source ranges, including direct Home Assistant
  port 8123. A no-credential request to the 443 route returned HTTP 200.
  The router's IGD table showed one UDP mapping entry labeled NAT-PMP for
  tailscaled, with no other IGD entries; no separate NAT-PMP query was run.
  Selected TCP ports returned refused from the office. Static forwards,
  separate NAT-PMP state, and IPv6 WAN policy remain unverified.
- Before the 19:18 SAST capability rollout, Home Assistant was running with
  host networking and `privileged: true`. At 13:18 SAST, its Docker `json-file`
  logs had no limits. The tracked Compose specifies 10 MiB × 3 rotation,
  deployed at 14:09 SAST by recreating only
  Home Assistant. The running container reports both limits and retained the
  previous image digest. The prior live Compose file is preserved at
  `/opt/homeassistant/compose.yaml.pre-section-b-20261109T140927`.
- At this pre-rollout snapshot, Home Assistant owned an auxiliary TCP listener
  on the LAN address and two auxiliary UDP listeners; their ports varied and
  their purposes had not yet been attributed. SSDP/mDNS listeners and go2rtc
  ports were also observed. The later Section B refresh below attributes the
  dynamic listeners and records the current inventory.
- The reboot-required maintenance was executed on 2026-11-09: 31 packages were
  upgraded, 8 installed, none removed, and the host rebooted into kernel
  `7.0.0-43-generic` (Docker 29.9.3, Compose 5.7.0, systemd 259.9, Tailscale
  1.104.5). The post-reboot NVMe entry was reviewed and the baseline reconciled
  with owner approval; the probe, maintenance completion, and C2 health run
  passed at 15:39 SAST. At that point, Section B remained open for router/peer
  review and Home Assistant listener/privilege requirements; see the later
  direct-home follow-up below.
- At 13:18 SAST, the photo-library `Fotos` staging copy was recorded paused;
  its hidden partial set is unverified. It later resumed as a detached job; the
  19:10 status is in the later direct-home refresh below. A 13:18 SAST check
  found no active systemd job or matching common copy/hash process; no user
  tmux/screen session or
  matching copy/hash process was found either. The WD remains mounted at full
  capacity. At 13:20 SAST, the HA R2 backup, collector R2 backup, WD backup,
  and WD backup monitor were inactive with successful latest results at 06:17,
  06:05, 07:03, and 11:23 SAST. Recheck transfer identity and backup state
  before maintenance; preserve the partial staging data.
- A 13:54 SAST unprivileged refresh over Tailscale found no systemd jobs or
  visible copy/hash process in the process-name/cgroup inventory. The WD was
  still mounted read-write with 992 GiB used and 2.6 TiB available. The four
  backup services remained inactive with successful results at 06:17, 06:05,
  07:03, and 11:23 SAST; all three tailnet-only Serve routes were present. The
  noninteractive sudo check required a password, so privileged inspection and
  deployment stopped without changing production in that attempt. The owner
  later unlocked sudo, and the gates passed again at 14:07 before deployment.
- At 14:07 SAST, the media and backup gates passed again. The `Fotos` partial
  directory remained present and unchanged; the owner-only operation marker
  said `COMPLETE verified` with a 7 November timestamp, predating the later
  pause note, so it was not treated as evidence that the partial set is
  verified. At 14:09, the tracked 10 MiB × 3 Compose log limit was deployed.
  Home Assistant returned HTTP 200 locally and through tailnet Serve, reported
  the same image digest and new log limits, and the collector stayed running
  with zero restarts. The WD usage and partial directory timestamp were
  unchanged. The previous live Compose file is saved at
  `/opt/homeassistant/compose.yaml.pre-section-b-20261109T140927`. The
  noninteractive sudo attempt at 13:54 had expired; the owner unlocked sudo
  before the successful 14:09 deployment.
- At 14:44 SAST after package maintenance and reboot, the host remained
  reachable over Tailscale. Home Assistant was responsive and collector
  diagnostics showed current observations and acknowledgements, zero pending
  or quarantined batches, and a verified off-device backup. The WD mount and
  the `Fotos` partial metadata were unchanged. The C2 health and NVMe probe
  services failed while kernel-health succeeded. The current-boot Home Assistant
  backup service initially had no exit timestamp, which the monitor requires.
- At 14:55 SAST the protected probe state identified
  `nvme_error_log_entries_increased`: the counter is 13,566 versus the recorded
  baseline 13,565. SMART passed overall (critical warning 0, spare 100%, 3%
  used, media errors 0, unsafe shutdowns 62); the latest error-log entry says
  `Invalid Field in Command`. The source and timing are unknown, the counter
  remained stable through later probes, and the current-boot kernel journal had
  no matching NVMe error. After reviewing this evidence, the owner approved
  reconciliation from 13,565 to 13,566. The previous live file is preserved on
  the host; subsequent probes still detect future counter increases.
- A new encrypted Home Assistant backup was uploaded and round-trip verified at
  14:57 SAST as `homeassistant-20261109T125735Z.tar.gz.age`. The 14:58:30 health
  run reported only the NVMe/storage failure; the backup failure state cleared.
  The 15:03:45 health run still reported storage only, and the NVMe probe failed
  again at 15:04:21. The maintenance state was marked `aborted` at 15:05 SAST
  per the runbook; the 15:09 health check reported storage and maintenance
  failures while backup remained clear. That aborted state was cleared after
  the approved baseline reconciliation and successful maintenance completion
  recorded below.
- After the owner-approved baseline reconciliation, the NVMe probe passed at
  15:39:18, maintenance completion succeeded at 15:39:28, and the full health
  run succeeded at 15:39:41. The aborted state and all C2 failure markers were
  cleared; the heartbeat also succeeded at 15:39:33.

#### B direct-home refresh and compatibility work — 2026-11-09, 19:10 SAST

The owner supplied screenshots from the WR1300 administration UI; no browser
session or router tunnel was used. The static IPv4 port-forward table is empty,
IPv6 is disabled, router remote management is disabled, and the SPI firewall is
enabled. UPnP is enabled and currently shows four dynamic UDP mappings to
Tailscale's UDP listener on the server and household devices. No static
application port forward was present. Router DoS protection is off and WAN
ping response is on. Local router administration is allowed from all LAN
devices and the `HTTPS Only` setting is off; these are LAN management settings,
not public remote management. No router settings were changed.

The five currently intended tailnet devices were confirmed by the owner. The
server's compiled Tailscale filter still covers nearly all tailnet IPv4
addresses and the tailnet IPv6 range, allowing TCP/UDP on ports 1–8765 and
8767–65535 plus ICMP/ICMPv6. Port 8766 is reserved for the existing Serve
diagnostics route. This is broad access shared by current and future peers,
not a per-device service policy. The owner explicitly accepted this broad
access on 2026-11-09; the policy was not changed.

At 19:10 SAST, direct local SSH (`home-server` resolved to the LAN address)
showed Home Assistant and the collector running, the collector healthy, and
Home Assistant returning HTTP 200 locally. Four backup services were
inactive with successful last results and there were no active systemd jobs.
The photo-library copy remained active as detached PID 49757, with 126.1 GB
read and 49 KiB written; it was in uninterruptible I/O wait at the snapshot.
The WD had 2.5 TiB available. The copy and its partial staging data were left
untouched.

A Jellyfin container had started at 19:08 SAST and was healthy at the 19:10
check. It publishes TCP 8096 only on the LAN interface and mounts the WD's
movies and series directories read-only. It was not changed. The product map
and [infrastructure inventory](../ops/home-server/README.md) now record this
additional listener.

The current Home Assistant listener snapshot attributed its dynamic UDP
discovery sockets to configured TP-Link Kasa discovery and its dynamic TCP
callback socket to configured UPnP event subscriptions. SSDP/mDNS and go2rtc
listeners remain necessary for the current discovery and media integrations.
Ports are ephemeral and may change. Home Assistant Compose now drops all
capabilities by default and adds only `NET_ADMIN` and `NET_RAW`; host
networking, the read-only D-Bus mount, writable `/config`, and bounded Docker
logs are retained. The restored configuration started in an isolated test
with this capability set; production recreation and post-change checks are
recorded in the Section B plan. The Bluetooth integration is configured, but
the host has no active BlueZ controller, so Bluetooth behavior is not claimed
as tested.

The Section B security implementation is complete: the router exposure
inventory and Home Assistant listeners are documented, the owner accepted the
broad Tailscale peer policy, and the Home Assistant capability reduction is
deployed. The service returned HTTP 200 with the existing image and Serve
routes. A post-change integration action was not performed; the host has no
active Bluetooth controller and one Kasa transport logger entry appeared in
the startup summary. Confirm those integrations if the household relies on
them. Router local administration over HTTP remains a LAN-only hardening
opportunity.

At 20:00 SAST, a direct unprivileged check found the photo-copy process still
active (PID 49757, 273.2 GB read and 26.7 GB written), Home Assistant returning
HTTP 200, and no active systemd jobs. The latest health check at 19:55,
heartbeat at 19:58, NVMe probe at 19:56, and kernel probe at 19:57 all
succeeded. The last privileged container snapshot at 19:26 showed the
collector and Jellyfin healthy; sudo had expired before a newer container
snapshot could be taken.

The separate
`home-server-maintenance-preflight.service` failed at 18:36 with
`homeassistant_backup_verification_missing_or_invalid`: the current backup
writer was installed at that time, but no `verified-at` marker exists yet.
The preflight correctly blocks the next maintenance window until a backup
completes under that writer. No backup was forced and the historical failure
was not reset.

### C. Monitoring and actionable alerts

**Outcome:** The owner can tell whether services are working, data is fresh, backups are recent, and the host recovered after maintenance.

Deliver Section C in two stages. **C1 is the first, minimal deployment:** get Beszel's native dashboard working privately, with host and per-container metrics. **C2 adds application checks and Sentry alerting** after C1 has been reviewed and verified. Do not make production changes until the implementation PR and deployment procedure have been reviewed.

#### C1 — Beszel observability

**Objective:** Provide private, lightweight host and container visibility using Beszel's native interface.

**Implementation:**

- Keep Beszel in its own Compose project under `ops/home-server/`; persist Hub and agent data on the internal SSD.
- Show host CPU, memory, temperature, root-filesystem capacity, network activity and history, plus per-container CPU, memory, network and state. Use the Beszel interface's native system, history and alert views at first.
- Bind the Hub to `127.0.0.1:8090`; use the intended private URL `https://home-server.tail26188d.ts.net:8443` only after its Serve route is separately coordinated. Preserve the current Home Assistant HTTPS `443` and diagnostics TCP `8766` routes.
- Prefer an outbound, mutually authenticated agent WebSocket to `http://127.0.0.1:8090`. Beszel's local Unix-socket setup is supported, but it is designed for Hub-to-agent communication; the host-network agent needs no inbound listener when `DISABLE_SSH=true`. The local WebSocket therefore avoids a second shared socket and an agent listener.
- Do not mount `/var/run/docker.sock` into Beszel. A local proxy exposes exact read-only Docker API calls: `GET /version`, sanitized `GET /info` (return only `OperatingSystem` and `KernelVersion`), `GET /containers/json`, and `GET /containers/{id}/stats?stream=0&one-shot=1`. Reject all other paths and all non-GET methods. Automated tests exercise the proxy against a fake Docker Unix socket and a digest-pinned agent and assert denied requests never reach it.
- Keep Docker container details/logs disabled in the Hub. The agent gets no Docker socket, write API, `CAP_SYS_ADMIN`, or privileged mode. Do not enable SMART probing in the agent.
- Pin the Hub and agent to reviewed image digests. Set conservative memory/CPU limits and keep all Beszel history on the internal SSD.

**Dashboard direction:** The supplied references inform a future integration: a compact health summary, a readable service grid, and a few useful trends. Do not build that custom layout in C1. Use Beszel's native interface initially; consider integrating a focused status view only after C2 establishes the application signals and data model.

**C1 guardrails:** No public exposure, no Tailscale Serve edits before coordination, no WD mounts or filesystem monitoring, no SMART access in the general agent, and no changes to Home Assistant or collector configuration. Keep the existing services and routes byte-for-byte unchanged. Add a regression check that compares those protected files with the PR base.

**C1 acceptance criteria:**

- Beszel is available only through the coordinated private path and requires authentication.
- The native dashboard shows current and historical host metrics and per-container resource use.
- The agent connects outbound and has no inbound listener; the Hub and agent do not mount the Docker socket.
- Proxy tests demonstrate the exact permitted API methods and endpoints and reject inspect, logs, archive/export, exec, lifecycle, and all write methods.
- A local integration test runs the actual digest-pinned Beszel agent against a disposable Docker API fixture and fails if it requests an endpoint outside the tested allowlist; do not add routes without reviewing the observed request.
- After deployment, compare Beszel's reported root filesystem total and available capacity with `df -h /`; the agent must report the Lenovo root filesystem rather than its container overlay.
- Regression tests show Home Assistant Compose/systemd, collector Compose/systemd, firewall rules, and the recorded Tailscale routes are unchanged.
- Hub and agent persistent data reside on the internal SSD; no WD partition, mount, or hash job is accessed.

**C1 status:** Deployed and verified on 6 November 2026. A separate SMART bridge
was deployed on 7 November; see the [monitoring deployment record](../ops/home-server/README.md#current-monitoring-deployment-status)
and [SMART bridge notes](../ops/home-server/monitoring/beszel-smart.md).

#### C2 — Application health checks and external alerts

**Objective:** Alert when an application stops working, telemetry becomes stale,
a verified backup ages out, NVMe health worsens, or maintenance recovery fails.
Healthchecks.io detects missed check-ins and routes phone alerts through ntfy;
the independent heartbeat also uses email. Existing Sentry application-error
and collector alerts remain in place.

**Work map:**

- Probe Home Assistant with a bounded read-only local HTTP request. Suppress its expected brief availability gap only while the existing Home Assistant backup service is active.
- Read the collector's documented read-only diagnostics endpoint. Report collector process/tick health separately from latest durable observation freshness and cloud acknowledgement freshness, so a stopped collector and stale data produce distinct alerts.
- Check collector backup verification and Home Assistant backup job success/freshness. A backup is successful only after its existing encrypted R2 round trip is verified; do not run or change either backup job to test the monitor.
- Check disk free space for `/` only. Query SMART only for the explicitly identified internal NVMe device through a separate, narrowly sandboxed systemd check; never grant SMART capabilities to the Beszel agent. Alert on media errors or critical warnings, spare at/below the controller threshold, new error-log entries, and new kernel timeouts/resets/I/O errors. Establish the current error-log and unsafe-shutdown counters as baselines, then alert only on increases.
- Send a host heartbeat from an independent five-minute timer to Healthchecks.io; it must not depend on the collector, Home Assistant, Docker container health, or collector diagnostics. Five separate Healthchecks checks cover applications, data freshness, backups, storage, and maintenance.
- Preserve maintenance start, abort, six-hour limit, and completion semantics. A successful completion clears maintenance only after its post-run or post-reboot checks pass; failed or overdue maintenance is reported by the scheduled health check.
- Keep a shared project ping key root-owned and inject it into the two monitoring services with systemd credentials. Keep the broader read-write Management API key separate and root-only. Agents use the sanitized management tool with an active sudo session; full ping URLs, keys, and ntfy topics stay out of Git and logs.
- Use configurable initial thresholds: collector tick 3 minutes, observation age 10 minutes, cloud acknowledgement age 15 minutes, backup age 30 hours, and root free space below 15% or 20 GiB. Confirm against normal host cadence before enabling alerts; use a two-failure threshold for transient checks.

**C2 acceptance criteria:**

- Collector availability, observation freshness, cloud acknowledgement, and backup freshness are independently visible and actionable.
- Host-wide outage detection remains live when the collector is stopped.
- NVMe and kernel health signals use the current baseline and query only the internal NVMe device.
- A successful maintenance completion is reported only after post-run checks pass; Healthchecks reports a host that does not return or maintenance that fails or times out.
- All five health checks have advancing pings, and their failure/recovery behavior and phone alerts are accepted. The independent heartbeat and temporary check retain their recorded delivery evidence. Do not declare C2 complete before this acceptance.

Homepage and any custom dashboard integration are optional future work, not C1/C2 prerequisites.

**C2 implementation status (9 November 2026):** The heartbeat and five health
signals are deployed. The owner confirmed the heartbeat's five-minute period
and seven-minute grace, and email and ntfy Down/Up delivery passed on a separate
temporary check. On 9 November the shared ping key and Management API tooling
were deployed; all six C2 checks were Up with advancing ping counts after the
cutover. At 15:39 SAST the NVMe probe, maintenance completion, full health run,
and heartbeat succeeded, and all six C2 check-ins were accepted. The
five-signal failure/recovery and phone-alert behavior has not been accepted, so
C2 remains open. The screenshot shared in this task exposed project Ping URLs;
the owner plans to rotate the shared key and update the root-owned host
credential at `/etc/home-server-monitoring/healthchecks-ping-key`, then verify
all six check-ins again. See the
[notification migration and operations plan](../ops/home-server/ntfy-migration-plan.md)
for state policy, credential handling, rollback, and remaining acceptance. The
API credential was confirmed to expose read-write fields; an API write was not
forced during deployment.

### D. Controlled maintenance and updates

The [Section D maintenance runbook and candidate policy](../ops/home-server/maintenance/README.md) are ready for review. The live policy audit confirmed daily unattended upgrades are already enabled. Candidate activation and reboot acceptance are pending.

**Outcome:** Security patching happens routinely, while disruptive changes and reboots happen only after safety checks and can be verified afterward.

**Work map:**

- Audit current unattended upgrades, APT timers, Docker restart policies, and boot behavior before changing policy.
- Enable daily Ubuntu security updates with automatic reboot disabled.
- Coordinate a weekly maintenance window: preflight checks, backup, approved package maintenance, and a reboot only when required and safe.
- Block an elective reboot when backup freshness or critical-service health checks fail; alert and preserve the running system.
- Verify Docker, Home Assistant, fresh telemetry, cloud acknowledgements, remote access, and a completion heartbeat after reboot.
- Use Docker image update notifications (WUD or DIUN are candidates), followed by deliberate, reviewed deployments. Do not blindly auto-update application containers.
- Treat the exact weekday and time as an owner preference to settle during implementation; Sunday morning was proposed in the discussion.

**Prerequisites for unattended rebooting:** A tested recovery path for critical services and an independent external heartbeat must both be in place before unattended conditional reboots are enabled. A recent backup and healthy preflight checks remain required for each elective maintenance reboot.

**Acceptance criteria:**

- A maintenance run skips an elective reboot when its backup or health preflight fails and reports why.
- A controlled conditional reboot has completed, and post-boot checks verify critical services and telemetry recovery.
- The external heartbeat reports success only after those checks pass and alerts when the host fails to return.

### E. Reproducible infrastructure and operations

**Outcome:** The server can be understood and rebuilt from reviewed, version-controlled configuration instead of undocumented manual changes.

**Work map:**

- Decide whether to create a private home-infrastructure repository or keep sanitized operational source here.
- Track Compose definitions, systemd units, scripts, and non-secret configuration examples in Git.
- Keep secrets, live application state, databases, device identifiers, and private backup identities out of Git.
- Document deployment, rollback, backup, restore, and routine operator checks.
- Prefer Compose, Git, and a few focused scripts initially; introduce larger orchestration tooling only to solve a concrete problem.

**Acceptance criteria:**

- Sanitized Compose definitions, systemd units, scripts, and operational procedures are version-controlled, with secrets and live state excluded.
- The documented procedure can recreate the systemd units and Compose configuration from that source.

### F. Household applications (optional)

**Outcome:** Add a small number of useful services without compromising reliability or taking on unnecessary data responsibility.

**Candidates, in likely order:**

- **Mealie:** recipes and meal planning, if it solves an actual household need.
- **Homepage:** private links and selected status information.
- **AdGuard Home and Caddy:** pilot DNS filtering with one device, then use AdGuard on household DHCP after rollback and restore checks. Caddy gives Home Assistant and Beszel private `home.arpa` HTTPS names on the LAN. The single Lenovo remains the DNS host, so an extended outage requires restoring the router's saved DNS configuration.
- **Paperless-ngx:** consider when there is a real document archive and backup/recovery is dependable.

Defer photo libraries and password managers until storage, backup, restore, and ongoing ownership needs are deliberately addressed. Keep the service count small and review whether each service remains useful.

**Acceptance criteria:**

- Each added application has a specific household use case, an owner, a backup and restore approach, and a deliberate update procedure.
- The service is recoverable from documented configuration and data, and remains useful after an initial trial.

#### F1 — AdGuard Home and Caddy implementation package — 2026-11-09

The reviewed-source package is staged under [ops/home-server/network](../ops/home-server/network/README.md). It pins official AdGuard Home and Caddy image digests, scopes DNS and HTTPS listeners to the LAN address, preserves the Lenovo's independent resolver and current Tailscale routes, and adds direct AdGuard probes to Healthchecks/ntfy. The runbook covers a seven-day Mac pilot, failure and restore drills, router cutover/rollback, Caddy CA trust, encrypted recovery points, and updates.

**Status:** Source is not deployed. The pre-deployment review gate is open. The router model and IPv6 DNS/guest-network behavior need a live check, and `192.168.10.78` still needs a DHCP reservation before the service can start. The household DHCP cutover remains after the seven-day pilot and restore checks. No second resolver is planned.

## Suggested implementation path

The stages below are sequencing guidance, not release gates. An agent can be asked to implement any named section or a smaller item within it.

1. **A1 — Verify existing recovery:** audit the R2 backups, test isolated restores, and document recovery requirements. Read-only investigation only; no live service changes, WD changes, new backup tools, or infrastructure migration.
2. **E1 — Capture the infrastructure baseline:** version-control sanitized existing Compose files, systemd units, scripts, and procedures before changing them. Captured 2026-11-04; see [home server infrastructure baseline](../ops/home-server/README.md).
3. **A2 — Protect Cloudflare free-tier usage:** audit account usage, define backup retention, add fail-closed storage-budget checks, and configure usage warnings.
4. **A3 — Prepare household storage:** the WD has one mounted ext4 filesystem, an organised media library, scheduled encrypted service backups and a Healthchecks/ntfy backup alert. The archive checksum and isolated Home Assistant restore passed. The WD backup succeeded on 9 November. Its 10:00 freshness monitor initially failed after the shared Healthchecks loader update; the mismatch was fixed and an 11:23 run delivered an UP notification confirmed by the owner. A missing-drive simulation passed; physical unplug/reconnect and startup checks are planned for tonight, and mount guards for future services remain. See [home server storage](home-server-storage.md).
5. **B — Audit host security and health:** review ports, firewall, container privileges, battery, and disk health.
6. **C — Deploy monitoring and alerts:** add service and data freshness checks, backup visibility, and an independent external heartbeat.
7. **D — Automate maintenance:** add weekly preflight, approved updates, conditional reboot, and recovery verification only after A recovery confidence and C external heartbeat prerequisites are met.
8. **F — Add useful household applications:** consider one service at a time, starting with Mealie if the household recipe workflow warrants it.

### First work package: A1 — Recovery baseline

**Scope:** Read-only investigation and isolated restore tests. No live service changes.

1. Inspect both existing R2 backup scripts, including encryption, retention, and verification behavior.
2. Confirm which application data and configuration each backup includes.
3. Perform a non-destructive Home Assistant restore test in an isolated environment.
4. Verify the collector restore workflow without changing its live identity or source assignments.
5. Document the recovery steps and identify missing credentials, dependencies, or unresolved obstacles.

**Definition of done:** The backups have demonstrated recoverable application data, and the remaining obstacles to restoring the services on replacement hardware are documented.

**Out of scope:** WD inspection or repartitioning, new backup tools, live service changes, and infrastructure migration. Those are separate work packages.

### A1 audit status — 2026-11-09

The R2 jobs and deployed wrappers were inspected read-only. Collector and Home
Assistant R2 backup services both succeeded on 9 November. The latest Home
Assistant archive passed decryption, Recorder integrity, Core config validation
and an isolated no-network startup test. A collector R2 recovery point was
decrypted and restored to a new SQLite database; identity and spool contents
survived verification. The recovery evidence and remaining risks are in
[home-server-recovery.md](home-server-recovery.md). This meets A1's definition of
done: application data has demonstrated recoverability and replacement-host
obstacles are documented. A full collector replacement-host exercise remains
open because it requires server-side generation reconciliation and a second
host.

### E1 infrastructure baseline — 2026-11-04

The observed Home Assistant and collector Compose definitions, systemd services
and timers, host-only collector backup/watchdog/time-sync scripts, firewall rule,
Tailscale Serve routes, non-secret environment templates, service/data inventory
and a no-overwrite replacement-host procedure are recorded in
[ops/home-server](../ops/home-server/README.md). The Lenovo was inspected
read-only; no production service, file, database, route or backup setting changed.

The deployed collector backup and watchdog support files differ from some
app-level operations files. Both deployed behavior and the drift are documented
so the baseline cannot silently replace the live R2 backup path. The owner
confirmed on 2026-11-09 that a separate age identity copy is stored in Bitwarden;
retrieval has not been independently tested. Recovery still depends on obtaining
a server-issued generation reconciliation receipt before a restored collector
can send data. Full replacement-host recovery has not been verified.

## Operating principles

- Prefer recovery, observability, and clarity over adding more containers.
- Preserve the working Tapo collector, its SQLite data, identity, and canonical source assignments.
- Do not expose Home Assistant or other services publicly as a shortcut; retain the private-access model unless explicitly redesigned.
- Separate successful backup upload/byte verification from a tested application restore.
- A service process being up is not proof that its data path is working; use freshness and acknowledgement checks where available.
- Keep monitoring proportionate to a single 8 GB laptop server and its real household use.

## Related operational references

- [Deployed Home Collector operations and recovery](home-collector/README.md)
- [Home Collector architecture](home-collector/ARCHITECTURE.md)
- [Home Collector background PRD](home-collector-prd.md) (historical planning context; deployment records take precedence for live state)
