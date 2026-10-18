# Headless home collector on the Lenovo laptop

Implementation: V1 code and Mac shadow verification are being delivered as a five-PR stack. Production authority remains disabled; Lenovo commissioning and unattended qualification remain separate. See [delivery and acceptance evidence](tapo-delivery.md).

Status: Lenovo Windows replacement plan approved by the owner on 17 October 2026; provisioning and implementation pending. Date: 17 October 2026. Timezone: Africa/Johannesburg.
Companion: [Tapo consumption integration](tapo-consumption-prd.md).

## 1. Product outcome

Repurpose the unused Lenovo laptop as an always-on home appliance that collects Tapo telemetry and can be inspected and administered remotely without its damaged screen or keyboard. The user has an external monitor and keyboard for initial setup and exceptional physical recovery.

Reported hardware: approximately 2020 model, Intel i7, 8 GB RAM and 500 GB SSD, currently running Windows. This is comfortably sufficient for the proposed three-device collector, subject to disk, battery, cooling and network qualification. No replacement mini PC is required initially. Exact model, Windows edition, firmware options and battery health have not been inspected.

The selected production configuration is **Ubuntu Server 24.04 LTS, Docker Engine/Compose, Tailscale, OpenSSH and Cockpit**. Ubuntu 24.04 is a deliberately mature supported baseline, not a claim that it is the newest release. Use the latest supported 24.04 installation image and security updates when provisioning. No desktop session or automatic user login is required. Cockpit supplies a private browser host console; SSH supplies administration and deployment. The Windows alternative below is retained for reference and is outside the selected V1 implementation.

The owner explicitly approved replacing Windows on this unused Lenovo with the Linux home-collector plan on 17 October 2026. Do not request this OS-choice approval again. Before installation, positively identify the Lenovo and its target internal SSD, confirm that any needed files are backed up, and preserve recovery media and any BitLocker recovery key. This approval applies to the Lenovo only; it does not authorize erasing other machines or attached disks. Installation has not been performed.

Success means the user can leave the machine on its dedicated power outlet, disconnect the monitor and keyboard, and view health and restart the collector from their normal computer while away from home. Initially perform host reboots and software upgrades only while physically home; enable away-from-home host reboot as a later operational capability after on-site reboot/firmware recovery tests pass and the limitation is accepted. Recovering a machine that is off, has failed storage, or is stopped at firmware/unlock prompts is a separate physical recovery boundary.

## 2. Scope and relationship to the integration

This document owns the physical host, operating system, remote management, collector packaging, local persistence, updates, health and recovery. The companion PRD owns synchronous Cloudflare telemetry Worker, atomic Supabase writes, source selection, energy calculations, household authorization and device-control expansion.

The existing repository dashboard, Workers and classifier remain separate. The laptop has no Supabase service key and performs no finance writes. It collects source observations and uploads signed batches. Tailscale is for management; collection and public HTTPS upload must work even if Tailscale is unavailable. Household device controls are not part of host administration.

The approved laptop decision removes the need to purchase a new home host. A dedicated charger/outlet and optionally a wired-network adapter may still be needed. Reuse the laptop first and assess electricity consumption during the soak.

## 3. OS decision

| Choice | Operational behavior | Decision |
| --- | --- | --- |
| Ubuntu Server directly on SSD | Native Linux services and containers start without desktop login; small management surface; terminal and browser administration | Selected and approved for this dedicated appliance |
| Windows 11 with native Python service | Keeps Windows and enables graphical remote support; requires supported edition, service packaging, power/update configuration and native package qualification | Reference alternative; not selected for V1 |
| Windows with Docker Desktop/WSL as the appliance runtime | Adds desktop/VM lifecycle and networking dependencies that need independent unattended-boot qualification | Not selected for V1 |
| Dual boot | The inactive OS cannot collect; boot menus complicate unattended recovery | Not selected |

Linux is the approved V1 platform; Windows support is not required for this implementation. Do not implement both service managers for V1. Keep the Python core and upload contract portable so the OS choice can change later.

Ubuntu 24.04 has standard security maintenance through May 2029. [Ubuntu release lifecycle](https://ubuntu.com/about/release-cycle). Verify Lenovo Ethernet/Wi-Fi, display output and SSD support using temporary boot media before an install.

## 4. User journeys and requirements

1. **Initial setup:** attach the external display/keyboard, identify the Lenovo and disk, inspect health, verify backups and target disk, configure firmware/network/power, install software and enroll remote access. Keep the peripherals until headless acceptance passes.
2. **Everyday view:** from an approved remote computer, open the investments dashboard for source freshness and consumption; open the private host console for CPU, memory, disk, service and host logs. These are different views of different responsibilities.
3. **Operate remotely:** SSH into the laptop, inspect collector status, restart only that service or validate configuration. Perform initial release upgrades and host reboots while physically home; remote host reboot is enabled only after the recovery gate passes. Neither screen attachment nor Windows login is involved.
4. **Internet outage:** polling continues to durable local storage; remote access becomes unavailable; cloud reports a stale heartbeat. Reconnection uploads the same persisted batch identities safely.
5. **Restart/update:** after a reboot the OS, network, Tailscale, Docker and collector return without local input. Collector starts polling as the LAN becomes available, regardless of cloud connectivity.
6. **Failure recovery:** follow a short decision tree distinguishing application failure, VPN/network failure and powered-off/failed hardware. Local monitor/keyboard remain the fallback for boot and firmware problems.

Normal-operation targets: collector process recovery within two minutes; remote access and polling restored within five minutes of a healthy boot with available network; telemetry available in the cloud within five minutes at p95 under the companion's healthy-service assumptions. Planned updates create explicitly reported coverage gaps.

## 5. Physical placement and power

- Use the correct Lenovo-rated charger on a dedicated, always-powered outlet. This is an ordinary power outlet, not a requirement to buy another smart plug. Do not power the collector through the Bianca's P110 or a device it may later control.
- Prefer Ethernet to the home router/switch, using a qualified USB Ethernet adapter if needed. The collector must still reach the Wi-Fi Tapo devices across the LAN; guest/client isolation or VLAN rules can block this even when Internet access works. Wi-Fi is acceptable after a disconnect/reconnect soak.
- Place on a stable ventilated surface. Confirm air intake/exhaust with the lid closed; leave it open with the display off if cooling requires that. Disabling lid suspend is not permission to obstruct ventilation.
- Inspect battery condition and charger stability. An unhealthy or swollen battery requires physical remediation before unattended operation. A healthy battery can bridge short mains outages for the laptop, but does not power the router, access point or Tapo devices.
- Where the exact model supports it, configure a conservation/charge limit using a supported firmware/vendor mechanism and verify it persists. Do not prescribe a model-specific Lenovo utility before identifying the model.
- Disable automatic suspend/hibernate on AC and lid-close suspend in both docked and undocked cases. Allow the display to turn off. Retain thermal protection and configure graceful shutdown on critically low battery. Test actual behavior rather than relying only on a settings screenshot.
- Verify firmware AC-restore/auto-power-on options if present. If unavailable, a fully exhausted battery followed by returning mains may require pressing the physical button. This limitation must be recorded in acceptance; Internet remote access cannot solve it.
- Wake-on-LAN is optional only after wired NIC/firmware/OS tests and with an already-powered LAN sender. It is not the recovery baseline. A smart outlet does not guarantee laptop power-on, especially while its battery keeps it running. Remote hardware console equipment is deferred unless physical intervention becomes frequent.

Measure average wall power for at least 24 hours after setup. Project monthly energy as `average_watts × 24 × 30 / 1000` kWh, then apply the household's actual applicable electricity rate. For illustration, 15 W would be 10.8 kWh per 30 days; this is arithmetic, not a prediction of this Lenovo's draw. Reassess host replacement only after measuring running cost and reliability.

## 6. Headless and remote-access architecture

```mermaid
flowchart LR
  A[Owner computer with Tailscale] -->|Private SSH| H[Lenovo Linux host]
  A -->|Private browser console| K[Cockpit on host]
  H --> C[Collector container]
  C -->|LAN| T[P110 and two L530 bulbs]
  C --> S[(SQLite on SSD)]
  C -->|Signed outbound HTTPS| F[Cloudflare receiver]
  F --> D[Existing cloud processing and dashboard]
```

### Access model

Install Tailscale on the **host** as a boot service and on the owner's normal computer. Give the server a stable name such as `home-collector` and a restricted server tag. Use a deliberate tailnet policy granting only the owner's identity/devices access to SSH and Cockpit; do not leave a broad allow-all policy as the acceptance state. The account uses MFA and new-device approval. Deny collector-initiated connections to other tailnet devices; owner-to-collector access does not imply reverse access. Do not enable subnet routing, exit-node operation or public Funnel access.

V1 uses ordinary OpenSSH over the private Tailscale network, authenticated with an owner SSH key. Tailscale SSH is an alternative with a different authorization mechanism; do not enable both accidentally. Disable root SSH and SSH password authentication after key-based access is tested. Retain a separate local administrator password for physical recovery and Cockpit authentication. SSH password disablement does not remove Cockpit's account authentication.

Cockpit is the browser interface for **host** resource usage, system services, journal logs and reboot; custom device charts remain in investments. Install the distribution package on the host, not a privileged container. Require its own login, deny direct root login, and require explicit privilege escalation for administration. Bind its socket to loopback and use an authenticated SSH port forward as the initial safe access path, for example local port 9090 to host loopback 9090. A later convenience configuration may bind it to the Tailscale address with explicit firewall rules and validated HTTPS certificates. Do not publish port 9090 on all interfaces by default or teach the user to ignore arbitrary certificate errors. Validate the chosen browser certificate/access path during commissioning.

Where the router supports it, isolate the collector and Tapo devices on an IoT network/VLAN with router-enforced rules denying access to personal computers, NAS and router administration. Allow the collector to query only its enrolled devices plus necessary Internet/DNS/time/update services. Test this network path before migration; a guest network that isolates every client may block polling. If network isolation is unavailable, record and explicitly accept the remaining LAN lateral-movement risk before production cutover; host firewall and Tailscale policy alone do not contain a compromised host administrator.

The host firewall permits management only over the private Tailscale interface, with a documented temporary local-LAN SSH setup rule removed after remote access is proven. Restrict forwarded/container exposure separately: Docker-published ports can interact with host firewall rules. V1 publishes **no collector ports**. No router port forwarding or public RDP/SSH/Cockpit endpoint is needed.

Use a persistent Tailscale node, not an ephemeral enrollment. Review node-key expiry explicitly for this unattended server and record the selected server policy; if expiry is disabled, restrict access and document revocation. An enrollment auth key is not the long-lived node credential. Remove one-time enrollment secrets after use and do not bake them into images. Revoking management access must not stop local collection or uploads.

Sources: [Tailscale server setup](https://tailscale.com/docs/how-to/set-up-servers), [Tailscale SSH distinction](https://tailscale.com/docs/features/tailscale-ssh), [Cockpit setup](https://cockpit-project.org/running.html), [Docker Engine on Ubuntu and firewall behavior](https://docs.docker.com/engine/install/ubuntu/).

### Remote recovery boundaries

| Condition | Available response |
| --- | --- |
| Collector fails; OS/network healthy | SSH/Cockpit to inspect and restart; bounded automatic restart |
| Cloud receiver unavailable | Inspect local spool remotely if Internet/VPN still work; keep polling |
| Tailscale unavailable but cloud upload works | Dashboard still updates; use physical/trusted-LAN recovery, not a new public management port |
| Home Internet/router down | Remote access unavailable; local collection works only while LAN/devices remain reachable |
| Host off, firmware stuck, disk failed or unlock prompt | Physical intervention or separately provisioned hardware console |

## 7. Collector implementation and service lifecycle

Create `apps/tapo-collector` with a small Python service and a platform-neutral core: configuration validation, device adapters, scheduler, SQLite outbox, signed uploader and health/status command. Separate the adapter from the scheduler so additional local-device integrations can be added without changing host management. Keep energy aggregation and authoritative daily reporting in cloud processing as specified by the companion.

Deliverables include a pinned dependency lockfile, tests with redacted fixtures, Dockerfile for Linux amd64, Compose file, example non-secret config, Linux provisioning checklist, deployment/rollback scripts and operator runbook. Validate compatible `tapo` wheels; build its Rust extension in a multi-stage image only if required. Build images in CI and pin deployment by digest. Do not compile dependencies on every boot.

Use system-wide Docker Engine, not Docker Desktop. Enable the daemon at boot. Compose declares a non-root collector user, read-only root filesystem, dropped Linux capabilities, `no-new-privileges`, writable `/data` bind mount and limited temporary storage. No Docker socket or host network namespace is required for explicitly configured device IPs; qualify bridge egress to the LAN. Limit the collector initially to 512 MiB RAM and one CPU, adjusting only from measured usage. Never grant the collector account Docker-group privileges; Docker administration is privileged and belongs to the host administrator.

Deploy configuration under `/etc/home-collector`, persistent data under `/var/lib/home-collector`, and release metadata under `/opt/home-collector`. Parent directories and secrets are administrator-owned with the minimum read permissions for the container UID. SQLite/WAL files live on a local filesystem, not a network share or container writable layer.

Only one process/replica may own a spool and enrolled device set. Persist collector ID, server-enrolled generation, observation IDs, query revisions and batch identities across upgrades. Reinstalling software is not a reason to generate a new collector identity. Restore from an older backup requires revision-generation reconciliation before canonical cloud updates.

Docker restart policy restores a crashed process/daemon reboot. An unhealthy container is not automatically restarted merely because its health check fails. Provide a host timer/watchdog that restarts only a locally wedged collector after repeated internal-liveness failures, with a maximum of three restarts per hour before alerting. WAN/device failures are degraded health, not reasons for endless process restarts. Planned stop/maintenance disables the watchdog deliberately.

On SIGTERM, stop scheduling queries, commit already collected observations, preserve unacknowledged batches and exit within 30 seconds; allow a 45-second container stop timeout. Poll/retry network readiness internally; boot must not depend on a successful cloud request. The process must start before any user login.

### Sampling and upload contract

Follow the companion's contract without duplicating financial logic:

- Query configured devices by stable ID and reserved IP. Read P110 state/current power every 60 seconds and `get_energy_usage` daily/month counters every five minutes; read hourly energy history every 15 minutes. Call `get_energy_data(Daily, quarter_start)` after 00:10 SAST as the primary source for closing yesterday, and re-read the preceding seven closed days at 08:00 SAST. Promote only completed SAST intervals; filter future-dated placeholders and preserve `None` power-history intervals as missing rather than zero. Read qualified bulb state/runtime/provider-energy counters every five minutes.
- Both tested L530 v3.0 bulbs return `power_usage` and `saved_power` from typed `get_device_usage` results in Wh, plus runtime in minutes. Use provider-reported `power_usage` as the primary bulb energy input, exclude `saved_power`, and do not call the values independently metered. Keep 60-second state polling and a simple fixed-watt estimate as fallback only if app comparison, rollover, or history qualification fails. Midnight counters must be qualified before claiming a closed-day total.
- Device requests are read-only, serialized per device with bounded timeouts, refresh/retry and backoff. A bulb failure never blocks the plug. Persist observed clock/timezone anomalies.
- Upload every two minutes, splitting at 200 observations or 128 KiB. Use the exact immutable JSON bytes and batch ID on every retry, with a freshly signed request timestamp. Only a matching `status=committed` acknowledgement, returned after the atomic Supabase commit, removes a batch from pending. There is no V1 queue receipt/outbox. Lost responses retry the same identity safely. Malformed acknowledgements remain retryable/quarantined, not silently accepted.
- Set host and container timezone to Africa/Johannesburg and enable time synchronization. Store UTC timestamps; detect clock jumps. Record failed polls and gaps without fabricating zero energy. Internet or VPN loss does not halt LAN polling.
- No on/off, reset, reboot or lighting setters are used. Future dashboard device commands require the companion's separate authorization and command-plane design.

## 8. Local storage and health views

Use transactional SQLite with WAL and a durability setting appropriate to acknowledged local writes (`synchronous=FULL` baseline). Validate crash recovery against real storage. Reserve a configurable 2 GiB spool budget plus at least 1 GiB free-disk safety margin; verify at least seven days of representative telemetry fits. Budget includes SQLite and WAL growth, not only JSON bytes. Never enforce retention by deleting unacknowledged observations.

Cloud-acknowledged local batches may be retained seven days for diagnostics before compaction. Unacknowledged evidence remains until safely delivered or explicitly exported by an operator. At 70%/90% spool use emit warning/critical health; when full, pause high-frequency collection, preserve pending evidence and record the resulting coverage gap using reserved diagnostic space. Bound logs to 30 days and a size cap. Checkpoint/vacuum only under controlled conditions with adequate free disk.

`collector status --json` must work without cloud access and expose: release digest, uptime, last internal tick, per-device last success/error class, time-sync status, latest durable observation, pending batch count/bytes/oldest age, last cloud acknowledgement, disk/spool use and maintenance state. Redact credentials, signatures, native session objects and unnecessary LAN details. The same bounded diagnostic fields may be included in cloud heartbeat telemetry; they are not additional consumption observations.

Use three independently visible states: host reachable, collector internally healthy, and cloud delivery current. Cockpit covers the host; CLI/logs cover local operation; the investments dashboard covers committed ingestion and per-device freshness; V1 has no separate pending cloud processing stage. A reachable laptop with a stopped collector must not appear healthy merely because Tailscale is online.

Do not add a public health server, Portainer, Kubernetes, or a remote shell inside the investments dashboard. Their additional privilege/maintenance cost is not justified for one service. A future small collector-status web page can be considered after CLI and host-console use shows a concrete need.

## 9. Secrets, updates and backup

Local secrets are the Tapo credentials and collector upload HMAC key, mounted read-only. Host Tailscale state and owner login keys remain outside the container. Cloudflare deployment credentials and Supabase service keys never reside here. Restrict local diagnostics/export permissions because device activity can reveal occupancy.

Use unattended OS security updates with automatic reboot disabled initially. Review reboot-required status weekly and schedule necessary reboots explicitly, initially only while the owner is physically home with the external monitor and keyboard available. No fixed overnight reboot window is selected until physical recovery and firmware behavior are proven. Apply urgent security fixes sooner. Major OS upgrades are separate maintenance events with backup, peripheral availability and rollback planning. Do not silently auto-update the collector image: manually promote a tested pinned digest, preserve its previous digest and run health checks after deployment.

Image publishing can use the existing CI platform; publishing is not deployment to the laptop. V1 deployment is an administrator SSH action over Tailscale that pulls a prebuilt approved image using a narrowly scoped read credential if private, validates config, backs up SQLite, changes the digest and verifies polling/upload. Do not install a general-purpose CI runner on the home machine or grant cloud CI an unrestricted remote shell. Schema migrations in the spool must be transactional and state whether downgrade is supported; incompatible downgrades require explicit backup restore and cloud reconciliation.

Take a SQLite online backup daily and before every application upgrade. Prioritize pending observations/outbox state, collector identity/revision metadata, configuration and release manifest; already-ingested energy readings remain authoritative in Supabase and need no laptop reconstruction. Use one straightforward encrypted backup transport to the selected destination; encrypt secret-bearing backups. A backup on the same SSD is only convenient recovery from software mistakes. At least one encrypted copy must be on separate user-controlled storage, such as removable storage or an available private backup destination. Selection of that destination is a commissioning input, not an assumption that a NAS already exists. Keep seven daily and four weekly backups, with encryption keys stored separately from the laptop and tested restore instructions.

Expose last successful verified off-device backup time, destination availability, backup age and bounded error class in local status and cloud heartbeat. A local copy alone does not mark backup healthy. Warn when off-device backup age exceeds 24 hours or any attempt fails; cloud health shows the degraded backup state and clears it only after a verified copy succeeds. Retry destination failures without blocking telemetry. A removable destination must remain available for scheduled copies to meet the target.

The 72-hour Internet-outage guarantee assumes a healthy host/disk and protects already collected observations. Disk-loss recovery targets up to 24-hour RPO only while daily off-device backups succeed; during destination/network failure the actual RPO is the age of the latest verified separate copy. Historical bulb states lost before backup remain unknown. Restore tests must check SQLite integrity, identities and pending acknowledgements before reconnecting uploads. Never clone one collector backup into two simultaneously active collectors.

Encryption must match headless boot: interactive full-disk unlock on each restart fails unattended acceptance. Select and test TPM-backed unattended unlock if supported by the chosen OS/hardware, or document a different at-rest policy and physical-security tradeoff. Keep recovery keys off-device. Do not claim both interactive encrypted boot and automatic remote reboot recovery without an actual unlock design.

## 10. Windows-preserving fallback

If the owner chooses to keep Windows, first identify its version/edition and supported update path. Windows 10 standard support ended on 14 October 2025; do not assume this unused laptop is already running supported Windows 11 or enrolled in applicable extended security support. [Microsoft support](https://support.microsoft.com/en-au/windows/experience/connectivity-networking/how-to-use-remote-desktop).

Use a native Python Windows service with a qualified service wrapper, automatic boot start, dedicated restricted account, persistent SSD spool and service-recovery policy. It must run when logged out and after an update reboot. A scheduled desktop script or auto-login session does not meet this requirement. The core collector/status/upload behaviors remain the same; Linux paths and container packaging do not apply to this alternative.

Install Tailscale in unattended mode and verify cold boot/logout behavior. Windows Pro/Enterprise/Education can host Remote Desktop; Windows Home cannot. For a qualified RDP host, use the owner's remote client through Tailscale, Network Level Authentication, a restricted account and firewall access limited to the private network. [Microsoft RDP editions](https://learn.microsoft.com/en-us/windows-server/remote/remote-desktop-services/remotepc/remote-desktop-allow-access), [Tailscale unattended Windows operation](https://tailscale.com/docs/how-to/run-unattended).

If Windows Home is installed and graphical access is mandatory, explicitly choose an edition upgrade or separately qualify a supported unattended remote-desktop product before rollout. Do not assume RDP works, rely on unsupported RDP patches, or expose it on the router. Windows power/lid settings, update reboots, battery shutdown and encryption recovery need the same empirical acceptance tests as Linux.

## 11. Delivery plan and acceptance

### Milestones

0. **Prove device data on the existing computer first (LAN/API probes complete):** on 17 October 2026, both L530 v3.0 bulbs and the P110 authenticated using `tapo` 0.11.1. The Bianca P110 is currently at `192.168.10.146`, model `P110`, hardware `1.20`, firmware `1.4.3 Build 251223 Rel.100616`; the API returned 0 W current power, 9 Wh today and month-to-date, and two minutes of runtime. Its quarter daily history placed that 9 Wh in the SAST 17 October bucket. API-reported local time/offset matched `Africa/Johannesburg`; power history exposed both `None` (missing) and 0 W. All calls were read-only and the plug relay/automations were left untouched. Both bulbs also passed authenticated usage reads and reversible on/off state verification, restoring their initial off state. Still compare readings with the app, observe a full midnight rollover and qualify actual power/Wi-Fi loss and history retention. Reserve the P110’s current DHCP lease before deployment. Do not reinstall the Lenovo before remaining device qualification informs the adapter choice. Credentials were read from the ignored local `.env` and not printed or recorded.
1. **Qualify and provision the approved Lenovo:** inspect SSD/battery/cooling and verify backups/target disk, then install Ubuntu, configure private Tailscale/SSH/Cockpit, Docker and power/network settings. Prove a headless reboot without user login and measure wall power.
2. **Integrate the smallest useful collector:** package the qualified adapter, SQLite outbox/status, signed uploads to the synchronous Worker, atomic Supabase dedup and canonical member-visible readings. Use a shadow Tapo source while Tuya remains authoritative; bulb estimates are fallback work only if needed.
3. **Harden and cut over:** exercise backup restore, 72-hour Internet outage/replay, heartbeat alerts, revision ordering, update/rollback and seven-day soak before production authority changes. Add extended asynchronous receipts/replay only if a later requirement justifies them; they are not V1 gates. Physical Bianca transfer and canonical cutover remain separately recorded in the integration PRD.

### Required acceptance evidence

| Test | Passing result |
| --- | --- |
| Capacity and thermal soak | All three devices serviced; no swapping/thermal shutdown; adequate free SSD and stable temperatures with chosen placement |
| Monitor/keyboard removal | Collector and remote administration continue without physical peripherals |
| Lid closed, including undocked | No unintended sleep on AC; cooling remains acceptable; display-off does not stop service |
| Reboot while logged out | Network, VPN and collector recover within five minutes without login or unlock prompts |
| Remote access off home Wi-Fi | Owner can reach SSH/Cockpit from an external network; unapproved devices, unauthorized identities, reverse collector-to-tailnet access and public/LAN management attempts are denied |
| LAN containment | Router rules block collector access to personal PCs/NAS/router admin while enrolled device polling works; unavailable isolation has a documented, accepted residual risk |
| Host vs collector health | Stopped/wedged collector is visible even while Tailscale remains online; watchdog is bounded |
| Kill collector/daemon restart | Automatic recovery within two minutes; committed observations and batch identities survive |
| Disconnect Internet for 72 hours while LAN remains available | Polling persists; all committed batches replay without duplication; no evidence eviction |
| Disconnect Tailscale only | Polling and HTTPS upload continue; management failure is distinguishable |
| Disconnect/reconnect one bulb or router | Other devices continue where reachable; missing periods are unknown; recovery is automatic |
| Mains interruption on healthy battery | Actual runtime measured; graceful low-battery behavior recorded; router/device reachability limitations documented |
| Full shutdown and AC restoration | Tested auto-power-on result recorded; if unsupported, explicit physical-power-button limitation accepted |
| Full spool/disk safety threshold | Pending evidence preserved; alerts/gaps persisted; no silent data loss or restart loop |
| Upgrade/rollback | Pinned release changes and backup work; downgrade compatibility checked; no duplicate collector identity |
| Backup destination unavailable | Local/cloud backup health becomes degraded; reported actual RPO increases; telemetry continues and backup retries recover |
| Backup restore from the actual encrypted off-device copy onto a test instance | Integrity and identity verified; no two active collectors; RPO and generation handling demonstrated |
| Read-only and credential checks | No relay/light mutation; no credentials in image, logs, diagnostics or browser/cloud status |

At handover provide the private hostname, owner access instructions, service/status/restart/update/backup commands, installed versions/digests, configuration locations, battery/firmware limitations and a one-page recovery checklist. Store secrets separately. Document who can physically press the power button if the host cannot restart itself.

## 12. Remaining inputs

The main design can proceed without buying another computer. Before installation confirm the exact Lenovo model, battery condition, current Windows edition, target internal SSD and backup readiness, whether Ethernet is available, router LAN layout, owner Tailscale account/devices and external backup destination. These are commissioning inputs, not reasons to postpone the PRD. The Windows replacement decision is approved and is no longer an outstanding input.
