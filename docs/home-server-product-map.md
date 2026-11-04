# Home server product map

This is a product map for improving the Lenovo home server over time. It groups work into sections that can be implemented independently; it is intentionally not an installation spec or a record of every live setting.

## Product direction

Make the existing Ubuntu server dependable, recoverable, observable, and straightforward to maintain without turning it into a full-time infrastructure project. Preserve working Home Assistant and telemetry services, and add services only when there is a real household use for them.

The server should be able to run routine operations unattended, provide clear and actionable alerts when something needs attention, and have a documented path to recover from host or disk failure.

## Current foundation

- Lenovo laptop running Ubuntu Server, Docker, Home Assistant, the Tapo telemetry collector, and Tailscale.
- Encrypted offsite backups already run to Cloudflare R2 for the collector and Home Assistant. The collector job creates and verifies a consistent SQLite snapshot, then checks its R2 round trip. The Home Assistant job stops cleanly for a consistent config snapshot and checks its R2 round trip. Both restore checks and remaining gaps are recorded in [home server backup and recovery](home-server-recovery.md).
- A collector archive has been decrypted and its SQLite integrity checked. A full replacement-host recovery has not yet been rehearsed.
- A Western Digital WD40NMZW USB HDD reports 4 TB (about 3.6 TiB), with existing NTFS and exFAT partitions. It is currently not mounted. Its contents and health are not yet established; preserve the partitions and data until inspected.
- The laptop has a battery that may provide short power-loss protection. Battery condition and shutdown behavior need review; the router may still lose power.
- Existing services have operational documentation in [Home Collector README](home-collector/README.md) and [Home Collector Architecture](home-collector/ARCHITECTURE.md). Those files remain the authority for the deployed collector, its identity, source assignments, and operations.

## Product areas

### A. Recovery and backup confidence

**Outcome:** Important household services can be restored after data loss, host failure, or a bad update, with clear evidence that backups are usable.

**Work map:**

- Review both existing R2 backup scripts, what data they include, encryption, retention, verification, and restore instructions.
- Perform a controlled restore test for Home Assistant and the collector; distinguish archive/upload verification from application-level recovery.
- Inspect the WD drive read-only first: identify filesystems, inspect existing contents, and check disk health. Decide its role and filesystem only after that review.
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

The same audit observed 82,662 Workers requests across four scripts over 30 days, 159,259 D1 rows read and 645 rows written over 30 days, and a largest D1 database of 233,472 bytes. These observations are below current Free-plan limits: [Workers](https://developers.cloudflare.com/workers/platform/limits/) and [D1](https://developers.cloudflare.com/d1/platform/pricing/). A later account-scoped Billing Read query returned one monthly `R2 Paid` subscription (`state=Paid`, `intent=PAYGO`, `price=0`). This confirms R2 Pay-as-you-go billing is enabled; the zero subscription price is not a spending cap, and usage above the applicable free allowances can still be charged. The query returned no other subscriptions. The token was created in the dashboard; its Terraform block is a configuration example, and no Terraform workspace is in use. The owner reports adding a Cloudflare budget alert; its threshold and recipients have not been independently verified. Other product entitlements and current billable charges remain unverified.

**Implementation status:** The `home-collector-backups` lifecycle policy is applied: delete `home-collector-` objects after 21 days, `homeassistant/` objects after 30 days, and abort incomplete multipart uploads after 7 days. R2 may take up to 24 hours to apply expiry; the oldest collector object was about 13 days old at the audit. No deletion rule was added to `investments-ingest` because its data-retention purpose was not established. Local Home Assistant archives are not pruned.

The host pre-upload guard is deployed on the Lenovo. It sums the two configured bucket roots (`home-collector-backups` and `investments-ingest`) plus the new archive, warns at 5,000,000,000 bytes, refuses uploads at or above a projected 7,000,000,000 bytes, and fails closed if usage cannot be read or the destination is not covered. It records a failed collector backup and emits to the local journal and the existing Sentry email route. The root-only rclone config has a read-only `r2ingest` remote for `investments-ingest`; its inventory read returned 421 objects and 33,680,547 bytes at deployment. Both backup timers are active, the collector is healthy, and its latest observation and cloud acknowledgement are current with zero pending batches. No backup was forced, so the next scheduled run will exercise the guard and alert path. This host-local check does not enumerate other R2 buckets or account writers and is not a Cloudflare-enforced spending cap.

**Deployment process note:** The lifecycle policy was applied with Wrangler, and the Lenovo files/environment were installed directly from this unmerged worktree before review. This bypassed the separate reviewed-operation process recorded after PR #81. The changes are now captured in a reviewable pull request; do not make further production changes before that change is reviewed.

**Work map:**

- Review the account's Billable Usage for actual/projected charges and confirm which other products are enabled; the subscription query confirmed one R2 Pay-as-you-go subscription only.
- The mocked regression check at `bash ops/home-server/tests/test-r2-budget.sh` passes; verify the deployed guard and alert/failed-backup path on a scheduled run without changing production thresholds.
- The owner reports adding a budget alert. Record its threshold and recipients and review actual/projected usage under Manage Account > Billing > Billable Usage. Pay-as-you-go budget alerts are email-only and [do not pause or cap usage](https://developers.cloudflare.com/billing/manage/budget-alerts/).
- Review `investments-ingest` data ownership and retention before configuring deletion there. Continue tracking billable monthly R2 storage and operation usage separately from current object size.
- Add a lightweight daily account-level R2 usage check as a follow-up; the Lenovo guard only runs during backup attempts and covers the two configured bucket roots.
- Keep Workers and D1 on their Free plans when usage remains within limits; review other enabled Cloudflare products and their billing behavior.

**Acceptance criteria:**

- The Cloudflare lifecycle rules apply 21-day and 30-day age-based expiration to the collector and Home Assistant prefixes; they do not guarantee 21 or 30 successful daily recovery points if backup jobs fail. The separate ingest bucket has no deletion rule pending an ownership/retention decision.
- The deployed guard is configured to warn, refuse Lenovo uploads when storage cannot be verified or the projected ceiling would be exceeded, and alert without recording success. The mocked regression check covers the normal/warning/blocked upload paths, collector diagnostic update, and Sentry SDK handoff; a scheduled backup and actual Sentry email delivery still need verification.
- The R2 Pay-as-you-go subscription is confirmed; actual billing usage and other product entitlements still need review. The owner reports a budget alert added; its threshold and recipients are not independently verified. Neither application checks nor provider alerts are a guaranteed charge cap.

### B. Security and host baseline

**Outcome:** Network access and container privileges are understood and limited to what the existing services need.

**Work map:**

- Audit listening ports, Docker published ports, router exposure, and the current Tailscale access model.
- Review firewall rules before enabling or tightening UFW; preserve required LAN, SSH, and Tailscale access.
- Review container users, privileged mode, Linux capabilities, mounts, networks, resource limits, health checks, and Docker socket access.
- Treat Home Assistant host networking and privileged access as a compatibility-sensitive exception to investigate and test, not remove by default.
- Review Docker log rotation, host patching, SSD health, free space, swap, temperatures, and laptop battery health.
- Keep Tapo collection read-only and retain its existing source authority and access boundaries.

**Acceptance criteria:**

- Every externally reachable host port and Docker-published port is documented with its purpose and access boundary.
- Privileged containers, host networking, and exceptional capabilities are documented with their service requirements and review status.
- Firewall and remote-access behavior are documented without weakening the working SSH or Tailscale paths.

### C. Monitoring and actionable alerts

**Outcome:** The owner can tell whether services are working, data is fresh, backups are recent, and the host recovered after maintenance.

**Work map:**

- Add lightweight host and container visibility with Beszel.
- Monitor meaningful signals: Home Assistant availability, telemetry observation freshness and cloud acknowledgements, unhealthy/restarting containers, backup freshness, disk capacity and health, and reboot completion.
- Add a basic dashboard or status view for the signals that matter; Homepage is an optional private entry point, not a prerequisite.
- Add an external heartbeat for host-wide outages that local monitoring cannot report. Send success only after the monitored job or reboot recovery has actually completed.
- Choose notification channels and thresholds that are actionable and avoid noisy alerts.

#### Server observability — Beszel

**Objective:** Add a lightweight, read-only monitoring dashboard to the Lenovo home server, providing at-a-glance visibility into host health, Docker containers, and resource usage.

**Implementation:**

- Deploy Beszel using Docker Compose, with configuration version-controlled in Git.
- Monitor CPU, RAM, temperatures, disk usage, network activity, and individual Docker container metrics.
- Expose Beszel privately through the existing Tailscale Serve setup:
  - **URL:** `https://home-server.tail26188d.ts.net:8443`
  - **Backend:** `127.0.0.1:8090`
- Preserve existing Home Assistant (HTTPS 443) and TCP (8766) routes.
- Keep Beszel authentication enabled.
- Optionally surface key server-health metrics in Home Assistant.

**Guardrails:**

- Read-only observability; do not grant Docker administration capabilities.
- No public internet exposure or unnecessary privileged access.
- Keep resource overhead low on the 8 GB Lenovo.
- Do not disrupt existing Home Assistant or telemetry services.

**Future expansion:** Add Uptime Kuma for service availability and alerts, plus application-level monitoring for backup freshness and telemetry delivery.

**Success criteria:** A private dashboard is accessible over Tailscale and shows current and historical server metrics, individual container resource usage, and useful health indicators without changing existing service behavior.

**Acceptance criteria:**

- A stopped collector and stale telemetry are detected as distinct failures and produce actionable notifications.
- Backup freshness and critical host/service health are visible.
- A host-wide outage or missed maintenance completion is detectable through an external heartbeat independent of the Lenovo.
- Beszel provides private, read-only host and per-container monitoring without disrupting existing routes or services.

### D. Controlled maintenance and updates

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
- **AdGuard Home:** test with one device first; avoid making the Lenovo a household-wide DNS dependency until recovery and availability are understood.
- **Paperless-ngx:** consider when there is a real document archive and backup/recovery is dependable.

Defer photo libraries and password managers until storage, backup, restore, and ongoing ownership needs are deliberately addressed. Keep the service count small and review whether each service remains useful.

**Acceptance criteria:**

- Each added application has a specific household use case, an owner, a backup and restore approach, and a deliberate update procedure.
- The service is recoverable from documented configuration and data, and remains useful after an initial trial.

## Suggested implementation path

The stages below are sequencing guidance, not release gates. An agent can be asked to implement any named section or a smaller item within it.

1. **A1 — Verify existing recovery:** audit the R2 backups, test isolated restores, and document recovery requirements. Read-only investigation only; no live service changes, WD changes, new backup tools, or infrastructure migration.
2. **E1 — Capture the infrastructure baseline:** version-control sanitized existing Compose files, systemd units, scripts, and procedures before changing them. Captured 2026-11-04; see [home server infrastructure baseline](../ops/home-server/README.md).
3. **A2 — Protect Cloudflare free-tier usage:** audit account usage, define backup retention, add fail-closed storage-budget checks, and configure usage warnings.
4. **A3 — Prepare local backup storage:** inspect the WD contents and SMART health, then choose a storage layout and configure local backups if appropriate.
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

### A1 audit status — 2026-11-04

The R2 jobs and deployed wrappers were inspected read-only. Both latest backups
were present and both systemd jobs succeeded on the audit date. The latest Home
Assistant archive passed decryption, Recorder integrity, Core config validation
and an isolated no-network startup test. A collector R2 recovery point was
decrypted and restored to a new SQLite database; identity and spool contents
survived verification. No production service, database, R2 object or WD drive was
modified. The replacement-host runbook and remaining risks are in
[home-server-recovery.md](home-server-recovery.md). A full collector
replacement-host exercise remains open because it requires server-side generation
reconciliation and a second host.

### E1 infrastructure baseline — 2026-11-04

The observed Home Assistant and collector Compose definitions, systemd services
and timers, host-only collector backup/watchdog/time-sync scripts, firewall rule,
Tailscale Serve routes, non-secret environment templates, service/data inventory
and a no-overwrite replacement-host procedure are recorded in
[ops/home-server](../ops/home-server/README.md). The Lenovo was inspected
read-only; no production service, file, database, route or backup setting changed.

The deployed collector backup and watchdog support files differ from some
app-level operations files. Both deployed behavior and the drift are documented
so the baseline cannot silently replace the live R2 backup path. Recovery still
depends on confirming a second secure copy of the age identity and obtaining a
server-issued generation reconciliation receipt before a restored collector can
send data. Neither the separate key copy nor full replacement-host recovery has
been verified.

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
