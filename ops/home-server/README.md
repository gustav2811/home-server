# Home server infrastructure baseline

Captured from the deployed Lenovo by read-only inspection on 2026-11-04. This is
a sanitized record of the working configuration. The Cloudflare lifecycle
policy and host-side R2 budget guard recorded below were applied directly on
2026-11-04 before review; that historical bypass is not a deployment precedent.
The Section C1 Beszel stack was separately deployed after review on 2026-11-06.
Section C2 is installed on the Lenovo. Its independent host heartbeat was
switched to Healthchecks.io on 2026-11-07 and a real ping was confirmed. The
Healthchecks email and ntfy Down/Up routes were tested on a separate temporary
check and reached the owner's iPhone with Wi-Fi disabled. The owner confirms
the production heartbeat check is configured properly, with a five-minute
period and seven-minute grace. The temporary `My First Check` is paused. The
five application, data, backup, storage, and maintenance signals now send to
Healthchecks.io; their acceptance remains open. See [the ntfy migration plan](ntfy-migration-plan.md)
for the remaining rollout work.
The baseline leaves application
data, credentials, device addresses, Tailscale identity and existing production
services on their existing systems.

The five phase-two Healthchecks signals were deployed on 2026-11-07; the first
health run succeeded. See the [migration plan](ntfy-migration-plan.md#phase-2-release-and-cutover-deployed-acceptance-open)
for the deployment record and remaining acceptance. C2 is not complete until
the five advancing pings and failure/recovery and phone alerts are accepted.

On 2026-11-09 the heartbeat and five health signals switched to a shared
root-owned project ping key. A separate root-only Management API key enables
sanitized check management; both services and all six API check-ins succeeded
after cutover. The [deployment record](ntfy-migration-plan.md#shared-ping-key-and-management-api-deployed)
includes rollback and the current sudo access requirement.

## Current monitoring deployment status

The C1 record below describes its original deployment with SMART disabled.
The separately reviewed [SMART bridge](monitoring/beszel-smart.md) was deployed
on 2026-11-07 and reports the SSD and WD without granting the Beszel agent raw
device access or capabilities. The WD local backup and its tested
Healthchecks/ntfy check are documented in [WD backup operations](wd-backup/README.md).

**C1 deployed and verified:** 2026-11-06 (Africa/Johannesburg), from the
reviewed IaC at `c7c5e3fec49e26686d9d70563dad56bb427e96bd`. The subsequent
`4ef2e34` commit only corrected the sudo-session wording in the runbook.

| Component | Deployed configuration / verified result |
| --- | --- |
| Beszel Hub | `docker.io/henrygd/beszel@sha256:8514a69d9bbbcb74f371a3205561ee231fc0289739cea64e8131f341d695b770`; healthy, bound to `127.0.0.1:8090` |
| Beszel agent | `docker.io/henrygd/beszel-agent@sha256:cb6868012964d7a68debaa2c84bb72285e5f08531e81f506bd4c493bf052e41c`; connected to the Hub, non-privileged, SMART and SSH listener disabled |
| Docker API proxy | `home-server-docker-api-proxy.service`, active on `127.0.0.1:2375`; allowlisted reads passed and disallowed requests were rejected |
| Private dashboard route | `https://home-server.tail26188d.ts.net:8443` → `http://127.0.0.1:8090`, tailnet-only; existing `443` and `8766` routes remained unchanged |
| Storage | Hub and agent state under `/var/lib/home-server-monitoring/beszel` on the internal root SSD; no WD mount is used |
| Rollout result | Native dashboard showed `home-server` Up with host and Docker charts; Home Assistant and collector remained running with zero restarts; no failed systemd units |

Beszel 0.21.1 keeps chart history for up to 30 days by default. Its tiers are
1-minute samples for 1 hour, 10-minute samples for 12 hours, 20-minute samples
for 24 hours, 120-minute samples for 7 days, and 480-minute samples for 30
days; older samples are deleted as the history is compacted. No custom
retention setting is configured. The [Beszel 0.21.1 retention implementation](https://github.com/henrygd/beszel/blob/v0.21.1/internal/records/records_deletion.go)
records these deletion windows. The Hub database remains on the internal SSD.

**C2 is partially operational.** Its scripts, environment, baseline, restricted
service units, and Python environment are installed; the health, heartbeat,
NVMe, and kernel timers are enabled. The independent heartbeat now sends to the
`home-server-heartbeat` Healthchecks.io check every five minutes. A real ping
from the Lenovo was confirmed, and the ping URL is stored outside Git in the
root-owned project ping key credential.
The owner confirms the production check uses a five-minute period and
seven-minute grace, matching the timer. The separate `My First Check` test
demonstrated email and ntfy Down/Up delivery on the iPhone with Wi-Fi disabled;
that temporary check is now paused.

The five application, data-freshness, backup, storage, and maintenance signals
now send to Healthchecks.io. Follow the
[ntfy migration plan](ntfy-migration-plan.md) before treating all of C2 as
operational.

## Tracked configuration

| Area | Baseline source |
| --- | --- |
| Home Assistant Compose | homeassistant/compose.yaml |
| Collector Compose | ../../apps/tapo-collector/compose.yaml |
| Collector release variables | env/collector-release.env.example |
| R2 backup variables | env/backup.env.example |
| Deployed systemd services and timers | systemd/ |
| Diagnostics runtime directory | tmpfiles.d/home-collector-diagnostics.conf |
| Collector backup, watchdog, time-sync and deployed R2 budget scripts | scripts/ |
| AdGuard Home and private LAN HTTPS package | network/ |
| Direct AdGuard DNS probes | monitoring/network_health.py and monitoring/systemd/home-server-network-health.* |
| R2 retention policy | r2-lifecycle.json |
| Home Assistant backup script | ../homeassistant/backup-r2.sh |
| Home Assistant image pin for a replacement host | env/homeassistant.env.example |
| Home Assistant firewall service and nftables rule | systemd/homeassistant-firewall.service and nftables/homeassistant.nft |
| Tailscale Serve routes and replacement instructions | tailscale-serve.md |
| Recovery evidence and restore gates | ../../docs/home-server-recovery.md |

The host's collector Compose file matched the tracked app file byte-for-byte.
At capture, the deployed Home Assistant backup script matched its tracked
source; the A2 guard change was installed on the Lenovo on 2026-11-04. The
current collector diagnostics observer and its systemd unit matched tracked
source. The live collector backup service and wrapper differ materially from the
app-level mounted-drive backup flow: the host service runs the R2 wrapper. The
deployed watchdog service/script and time-sync script are also not byte-identical
to app-level operations files. Their deployed versions and timers are captured
here so a rebuild does not silently substitute different behavior.

On 2026-11-09, at the owner's direction, the R2 budget helper and collector and
Home Assistant wrappers were synchronized to tracked commit `d45e5fc`. Installed
SHA-256 hashes match tracked files; ownership stayed root:root and mode 0750.
The old versions and their hashes are preserved in the root-only rollback
directory `/var/backups/home-server-r2-sync.snUtuW`. Shell syntax checks passed;
no backup was forced. Other deployed watchdog and time-sync files still differ
from app-level operations files.

The systemd files here are a deployment snapshot. Review and reconcile any
future edits to the app-level operations files before updating this baseline.

## Running service inventory

| Service | Current role and boundary |
| --- | --- |
| Home Assistant container | Digest-pinned image; host networking with `NET_ADMIN` and `NET_RAW` after dropping all default capabilities; restart unless-stopped; config mounted from `/opt/homeassistant/config`; port 8123 guarded by UFW and nftables. Docker readiness checks the local API and `json-file` logs rotate at `10m` × 3. See the [11 November rollout record](../../docs/home-server-maintenance-audit-2026-11-11.md#deployment-record). |
| Jellyfin | Compose on the Lenovo with read-only media mounts, LAN access and private Tailscale HTTPS. See the [Jellyfin runbook](jellyfin.md). |
| Sonarr, Radarr and Bazarr | Separate Compose project for cataloguing existing media and adding English subtitles. See the [media management runbook](media-arr/README.md). |
| Tapo collector container | Digest-pinned GHCR image; linux/amd64; UID/GID 10001; read-only container root; no published ports; restart unless-stopped; persistent spool mounted from /var/lib/home-collector |
| home-collector-diagnostics.service | Read-only observer on 127.0.0.1:8765; reads a bounded status snapshot from /run/home-collector/diagnostics |
| homeassistant-firewall.service | Loads the Home Assistant nftables rule at boot |
| home-server-network.service | Active AdGuard Home and Caddy Compose project with LAN DNS and HTTPS and loopback-only readiness checks |
| home-server-network-firewall.service | Loads the isolated nftables table for LAN DNS/HTTPS and the loopback-only first-run UI |
| home-collector-time-sync.timer | Runs about every 60 seconds and records host NTP status |
| home-collector-watchdog.timer | Runs about every 60 seconds; restarts only an unhealthy collector loop, with a three-per-hour limit and maintenance marker |
| home-collector-backup.timer | Daily at 06:00 Africa/Johannesburg with up to 300 seconds randomized delay |
| homeassistant-backup.timer | Daily at 06:15 with up to three minutes randomized delay |
| docker.service and tailscaled.service | Enabled host services required for containers and private remote access |

The running collector image reference observed in Docker was
ghcr.io/gustav2811/tapo-collector@sha256:9f1a665d1245d71058c1a96978375285addd55876b3fbf6d9b657df806e83dd7.
Future production releases must still follow the repository's GHCR release
workflow and record its successful run and published digest.

Home Assistant has updated itself since 30 December 2026 (see
[automatic updates](../homeassistant/README.md#automatic-updates)); the live
digest is in `/opt/homeassistant/.env`. The compose default is 2026.12.4:
ghcr.io/home-assistant/home-assistant@sha256:c3df3045f5b54ba0d889fe0f584284fb0c0feb249e2cfd93c1908e831d6cbfea.
The host Compose file defaults to this verified digest. `HOMEASSISTANT_IMAGE`
can select a different tested digest for a reviewed rollout. For a different
recovery point, confirm and test its matching Core version before starting it.

## Persistent data and configuration

| Host location | Contents and recovery handling |
| --- | --- |
| /opt/homeassistant/config | Home Assistant configuration, .storage state and Recorder SQLite database; production state, never replace from Git |
| /var/backups/homeassistant | Root-only local encrypted Home Assistant archives |
| /var/lib/home-collector/collector.sqlite3 | Durable collector spool, identity and delivery evidence; preserve and verify before restore |
| /var/lib/home-collector/time-sync-status.json | Latest host time-sync evidence |
| /opt/homeassistant/compose.yaml | Home Assistant Compose definition, captured here |
| /opt/home-collector/compose.yaml | Collector Compose definition; identical to the tracked app Compose file at capture |
| /opt/home-collector/release.env | Root-only collector ID and image digest; reconstruct from the template and verified restore/release information |
| /etc/home-collector/config.json | Private device configuration, endpoint and secret-file references; do not copy into Git |
| /etc/home-collector/tapo_username, tapo_password, telemetry_hmac, sentry_dsn | Sensitive credentials; provision from the owner's secure source |
| /etc/home-collector/backup.env | R2 remote names, budget thresholds and public age recipient; template is in env/backup.env.example |
| /root/.config/rclone/rclone.conf | Root-only R2 credentials and endpoint configuration, mode 0600; includes a bucket-scoped read-only `r2ingest` alias for budget inventory |
| /etc/systemd/system and /etc/nftables.d | Host service definitions and firewall rule; sanitized versions are captured here |
| /etc/ufw | Host UFW policy; effective defaults and rules are recorded in tailscale-serve.md |
| /var/lib/tailscale/tailscaled.state and /etc/default/tailscaled | Private node identity, Serve state and daemon flags; do not copy the state to a replacement host |
| /var/lib/docker | Re-fetchable image and container storage, not application backup data |

The Home Assistant Compose bind mounts are /opt/homeassistant/config,
/etc/localtime (read-only) and /run/dbus (read-only). The collector bind mounts
are /var/lib/home-collector, /run/home-collector/diagnostics and
/etc/home-collector (read-only). There are no named Compose volumes for these
services.

## Section F network services

The AdGuard Home and Caddy package, pilot, recovery, router cutover and
rollback, monitoring, and update procedure are tracked in
[network services](network/README.md). AdGuard Home and Caddy are running.
Router DHCP cutover and its LAN acceptance checks remain separate.

## Cloudflare R2 budget and retention (A2)

The applied Cloudflare lifecycle policy keeps collector backups under
`home-collector-` for 7 days (cut from 21 on 2026-11-16: each nightly backup is a full 334 MB SQLite copy growing ~12 MB a day, and 21 days would have reached the 7 GB upload cap) and Home Assistant backups under `homeassistant/`
for 30 days, while aborting incomplete multipart uploads after 7 days. The
separate `investments-ingest` bucket has no deletion rule and is excluded from
this work at the owner's direction. Lifecycle expiry can take up to 24 hours.
These age windows do not
guarantee the same number of successful daily recovery points when backup jobs
miss runs. Local Home Assistant archives are not pruned.

The shared guard at `scripts/r2-budget.sh` is installed at
`/usr/local/lib/home-server/r2-budget.sh` on the active Lenovo. It measures the
two configured bucket roots before upload, includes the new archive in its projection, warns at
5,000,000,000 bytes, and refuses an upload at or above 7,000,000,000 bytes or
when usage cannot be verified. It serializes the two backup writers, updates
the collector's failed-backup diagnostic when blocked, and sends a Sentry event
through the existing high-priority email route. It does not enumerate other R2
buckets or writers outside the Lenovo. The root-only rclone config includes a
read-only `r2ingest` remote for `investments-ingest`; the inventory read
succeeded. The scripts and environment were installed without forcing a backup
run. The normal scheduled collector and Home Assistant R2 jobs both succeeded
on 2026-11-09. The warning/refusal branches and a real Sentry email remain
unverified.

Run `bash ops/home-server/tests/test-r2-budget.sh` for mocked regression
coverage. It verifies normal and warning-threshold uploads, that unreadable
inventory and projected limit violations block the upload, that the collector
failure diagnostic is written to a temporary SQLite database, and that the
Sentry SDK receives the expected events through a mocked Docker/Sentry path.
The test does not send a real Sentry event or verify email delivery.

Cloudflare Analytics sampled 1,296,291,595 current object bytes across both R2
buckets at 09:00 UTC on 2026-11-04, with 4,942 Class A and 4,974 Class B
operations month to date. The sampled Workers and D1 activity was below current
Free-plan limits. The account subscriptions API later returned one monthly
`R2 Paid` subscription (`state=Paid`, `intent=PAYGO`, `price=0`). R2 Pay-as-you-go
is usage-billed; a zero subscription price is not a spending cap, and actual
usage charges depend on measured billable usage. The dashboard-created,
account-scoped Billing Read token was used for that query. Its Terraform block
was a configuration example; no Terraform workspace is in use. Other product
entitlements are excluded from current scope. A user-provided
dashboard screenshot on 2026-11-09 shows a default US$1.00 budget alert for
December 2026, one recipient, and US$0.00 of displayed December spend. This
confirms the configuration shown, not delivery or a cap. The current Wrangler
token lacks Billing Read access. The owner reports that Billable Usage shows $0
to date and excludes further billing review from scope. Budget alerts are
informational and do not stop charges.
The local guard only checks on backup
attempts and is not a provider-enforced cap. Read-only Wrangler checks on
2026-11-09 found no object-lock rule on the in-scope collector backup bucket;
its lifecycle expiry remains enabled.

## Install map

Use this map only on a replacement host with empty configuration destinations.
On the active Lenovo, compare files read-only and stop on any difference.

| Source | Destination | Owner and mode |
| --- | --- | --- |
| homeassistant/compose.yaml | /opt/homeassistant/compose.yaml | root:root 0644 |
| env/homeassistant.env.example, after selecting a tested Core digest | /opt/homeassistant/homeassistant.env | root:root 0600 |
| ../../apps/tapo-collector/compose.yaml | /opt/home-collector/compose.yaml | root:root 0644 |
| env/collector-release.env.example, after provisioning values | /opt/home-collector/release.env | root:root 0600 |
| env/backup.env.example, after provisioning values | /etc/home-collector/backup.env | root:root 0600 |
| scripts/collector-backup-r2.sh | /opt/home-collector/backup-r2.sh | root:root 0750 |
| scripts/r2-budget.sh | /usr/local/lib/home-server/r2-budget.sh | root:root 0750 |
| scripts/collector-watchdog.sh | /opt/home-collector/watchdog.sh | root:root 0750 |
| scripts/collector-time-sync-status.sh | /opt/home-collector/ops/time-sync-status.sh | root:root 0750 |
| ../homeassistant/backup-r2.sh | /opt/homeassistant/backup-r2.sh | root:root 0750 |
| ../../apps/tapo-collector/ops/diagnostics.py | /usr/local/lib/home-collector/diagnostics.py | root:root 0644 |
| systemd/*.service and systemd/*.timer | /etc/systemd/system/ with the same basename | root:root 0644 |
| tmpfiles.d/home-collector-diagnostics.conf | /etc/tmpfiles.d/home-collector-diagnostics.conf | root:root 0644 |
| nftables/homeassistant.nft | /etc/nftables.d/homeassistant.nft | root:root 0644 |
| agent-web/, with its `install.sh` | /opt/home-server-web/, /etc/home-server-web/ and two systemd units | see docs/home-server-agent-web.md |

## Section C1 — Beszel deployment record and procedure

C1 is deployed and passed its rollout checks on 2026-11-06; the verified image
digests, private 8443 route, and outcome are recorded above. This section keeps
the reviewed install map and repeatable procedure alongside the actual state.
C1 uses Beszel's native interface. The custom dashboard references are future
integration guidance. C2 application checks and Sentry monitors remain staged
for separate review and approval.

### Install map

| Source | Destination | Owner and mode |
| --- | --- | --- |
| `monitoring/compose.yaml` | `/opt/home-server-monitoring/compose.yaml` | root:root 0644 |
| `monitoring/env/monitoring.env.example`, after provisioning Beszel key/token | `/etc/home-server-monitoring/monitoring.env` | root:root 0600 |
| `monitoring/docker_socket_proxy.py` | `/opt/home-server-monitoring/docker_socket_proxy.py` | root:root 0644 |
| `monitoring/systemd/home-server-docker-api-proxy.service` | `/etc/systemd/system/home-server-docker-api-proxy.service` | root:root 0644 |
| `monitoring/sysusers.d/home-server-docker-proxy.conf` | `/etc/sysusers.d/home-server-docker-proxy.conf` | root:root 0644 |
| Beszel Hub and agent state | `/var/lib/home-server-monitoring/beszel/{hub,agent}` | root:root 0750 |

The env file must contain the Beszel agent's public key and token. Keep it
outside Git and do not print it in logs or chat. The Beszel Hub database and
agent state are bind-mounted under `/var/lib/home-server-monitoring`, which is
on the internal root SSD according to the host baseline. Do not create any
monitoring directory on or mount either WD partition.

### Pre-deployment review

Before any privileged deployment command, the owner must authenticate sudo
inside the same persistent SSH session that will run the deployment commands.
From the Mac terminal, open an interactive shell:

```bash
ssh -tt home-server
# In the Lenovo shell:
sudo -v
```

Run the privileged commands below from that same SSH shell, using `sudo -n`.
Do not assume a sudo timestamp carries across SSH sessions. If the connection
is closed or a new session is opened, authenticate with `sudo -v` inside that
new session before continuing. The owner enters the password; the agent must
never request, receive, store, or type it. If `sudo -n` fails, stop privileged
work and ask the owner to authenticate in the active session.

1. Confirm the PR and this procedure are reviewed. Record the source commit and
   the two image digests from `monitoring/compose.yaml`.
2. From the current host baseline, confirm the monitoring data path remains on
   `/`. Read-only checks may use `findmnt -no SOURCE,FSTYPE /` and `df -h /`;
   do not inspect WD devices, mounts, contents, or the running hash job.
3. Compare the current Home Assistant/collector states and Tailscale Serve
   routes using read-only commands. If unprivileged Docker access is denied and
   `sudo -n` is unavailable, stop privileged inspection and ask the owner to
   authenticate in the same active SSH session before continuing.
4. Confirm the `docker` group exists and that the systemd proxy service can
   join it. The Beszel agent itself must not join that group and must not mount
   the Docker socket.
5. Check whether the intended `8443` Serve route already exists. The recorded
   baseline had only HTTPS `443` to Home Assistant and TCP `8766` to collector
   diagnostics. Do not change shared Serve configuration during the C1 install
   without separate owner coordination. Preserve `443` and `8766` exactly.

Before deployment, run the local proxy/Compose/regression suite. The opt-in
Beszel integration test uses a local Docker context and disposable fake Docker
API; it never targets the Lenovo or mounts a workstation socket:

```bash
RUN_BESZEL_AGENT_INTEGRATION=1 bash ops/home-server/monitoring/tests/run-tests.sh
```

### C1 deployment procedure (completed 2026-11-06)

1. Install the proxy script, systemd unit and sysusers entry from the install
   map. Run `systemd-sysusers` for the new proxy user. Create
   `/opt/home-server-monitoring` root-owned and
   `/var/lib/home-server-monitoring/beszel` root-owned with mode `0750` on the
   internal SSD.
2. Install the env template as
   `/etc/home-server-monitoring/monitoring.env`, mode `0600`. Its agent key and
   token placeholders are inert until the agent container is started.
3. Start only the Hub with absolute paths:

   ```bash
   sudo -n docker compose -p home-server-monitoring \
     -f /opt/home-server-monitoring/compose.yaml \
     --env-file /etc/home-server-monitoring/monitoring.env up -d beszel-hub
   ```

   To complete first-user setup without changing Tailscale Serve, open an SSH
   tunnel from the owner's Mac with
   `ssh -N -L 18090:127.0.0.1:8090 home-server`, then browse to
   `http://127.0.0.1:18090`. Create the initial Hub account and add the system
   to obtain its public key and token. Put those values directly into the
   root-only env file; do not pass them in shell arguments or logs. Log out and
   back in through the same SSH tunnel to prove authenticated access before
   continuing.
4. Install the proxy, reload systemd definitions, and start only
   `home-server-docker-api-proxy.service`. Do not restart Docker. Check the
   proxy locally with allowed `GET /version` and sanitized `GET /info`; verify
   a denied route such as `GET /containers/<id>/logs` returns `403` and does not
   reach Docker.
5. Start only the agent with absolute paths:

   ```bash
   sudo -n docker compose -p home-server-monitoring \
     -f /opt/home-server-monitoring/compose.yaml \
     --env-file /etc/home-server-monitoring/monitoring.env up -d beszel-agent
   ```

   The project defines only `beszel-hub` and `beszel-agent`. Do not run `down`
   or `up` against the Home Assistant or collector projects.
6. Confirm the Hub answers on `127.0.0.1:8090` with authentication enabled and
   the agent is connected over WebSocket. The native dashboard must show host
   CPU/memory plus container CPU, memory, and running state. Compare its root
   filesystem total and available values with `df -h /`; the filesystem entry
   must identify the Lenovo's internal root filesystem. Stop if it shows the
   agent overlay or any unexpected filesystem. Confirm the agent has no
   listening port and neither Beszel container has a Docker socket mount or
   SMART capability.
7. Add the `8443` Tailscale Serve route only after owner coordination and only
   if the current route state confirms it is absent. Re-read Serve status and
   verify the existing `443` and `8766` routes are unchanged.
8. Check `systemctl --failed`, the new project status, Home Assistant, collector
   health and fresh telemetry/cloud acknowledgements, available memory, and
   `df -h /`. Use read-only, non-intensive checks. Report any condition that
   could affect the WD migration in the task chat. Do not run disk tests or
   inspect the archive.

### Rollback

Stop only the new Beszel project with its absolute Compose path, then disable
and stop `home-server-docker-api-proxy.service`. Leave
`/var/lib/home-server-monitoring` intact so history can be reviewed or restored.
Remove a Tailscale route only if C1 added it and after coordinating; never remove
or rewrite the existing Home Assistant `443` or diagnostics `8766` routes.
Rollback must not restart Docker, Home Assistant, Tailscale, or the collector.

## Section C2 — Application health and alert delivery

C1 passed its dashboard and route verification on 2026-11-06. C2's independent
heartbeat and five health signals now report to Healthchecks.io, with ntfy for
phone alerts. On 2026-11-09 all six checks were Up and their ping counts
advanced after the shared-key cutover. The five-signal failure/recovery and
phone-alert acceptance remains open; see [ntfy-migration-plan.md](ntfy-migration-plan.md).
The existing Sentry application-error and collector alerts remain intact. C2
reads only loopback health endpoints, the collector's bounded diagnostics
snapshot, systemd result properties, root `/` capacity, and small status files
from the restricted NVMe/kernel probes.

### C2 pre-deployment snapshot (2026-11-06)

| Check | Verified result |
| --- | --- |
| Root storage | `/` is ext4 on `/dev/nvme0n1p2`; its sysfs path resolves to `/dev/nvme0`. Capacity is 468 GiB total, 120 GiB used, and 324 GiB available (27%). |
| Root NVMe health | An explicit read-only `smartctl --json --all /dev/nvme0` query passed: critical warning 0, available spare 100% (10% threshold), 3% used, media errors 0, error-log entries 13,565, and unsafe shutdowns 62. The three counters match `monitoring/nvme-baseline.json.example`. No other device was queried. |
| Collector | `/healthz` returned 200. `/v1/status` was current at 2026-11-06 13:04:48 UTC; the internal tick, durable observation, and cloud acknowledgement were fresh. The off-device backup was verified and 32,585 seconds old. |
| Home Assistant | The loopback endpoint returned 200. `homeassistant-backup.service` had `Result=success`, exit status 0, at 2026-11-06 06:15:53 SAST. |
| Python venv prerequisite | Ubuntu 26.04.1 has Python 3.14.4; the venv package was absent before staging. Apt's simulation proposed three new packages and no upgrades or removals. |
| Credential and C2 units | `/etc/home-collector/sentry_dsn` exists with mode 0640 and numeric owner/group 0:10001. Its value was read only by systemd through `LoadCredential`; it was never printed. C2 files were not installed at this snapshot. |
| Sentry before staging | The `personal-finance-cloudflare` project had the active daily `ingest-daily-health` monitor. The high-priority issue workflow was connected only to the project issue stream; Cron-monitor email delivery was unverified. |

### C2 staging result (2026-11-06)

- Installed `python3.14-venv` plus its two wheel dependencies; apt reported no
  package upgrades or removals. The hash-locked venv contains certifi 2026.10.23,
  sentry-sdk 2.74.0, and urllib3 2.8.0.
- Installed the four C2 scripts/config files and eleven systemd units. The
  existing `/opt/home-server-monitoring` C1 proxy files were preserved. The
  existing `/etc/home-server-monitoring` directory and `monitoring.env` remain
  root-only; the new C2 env and NVMe baseline are root-owned mode 0644.
- Created the restricted `home-server-monitoring` account (UID/GID 980), its
  separate `/var/lib/home-server-monitoring-c2` state directory, and the
  `/run/home-server-monitoring` probe directory. `systemd-analyze verify`
  passed for all eleven C2 units.
- The explicit `/dev/nvme0` probe and `nvme0` kernel probe both succeeded with
  empty failure lists. Their one-shot systemd services also exited successfully.
  The baseline counters match the current root controller; no other device was
  queried.
- A pre-Sentry health evaluation initially exposed a Home Assistant response
  limit that was smaller than the live homepage. The limit is now 16 KiB, still
  bounded, and the regression test passes. The current health evaluation reports
  no failures across applications, data freshness, backups, storage, or
  maintenance. The health and heartbeat one-shot services both exit 0.
- Sentry created all six C2 Cron monitor definitions, but every one is disabled
  with no environment or recorded check-in. The Sentry monitor API reports no
  Cron monitor seat is available, and disabled monitors ignore check-ins. A
  successful local SDK result and HTTP 200 did not produce backend-visible
  check-ins. No C2 alert rule or routing was changed, and no failure/email test
  was sent.
- At the staging snapshot, all C2 timers were disabled. They were enabled later
  on 2026-11-06 after owner approval. No C1, Docker, Home Assistant, Tailscale,
  or collector restart occurred; no WD disk or mount was accessed. The optional
  Beszel integration remains skipped; the C2 suite reports 48 passed and one
  skipped.

The Sentry seat limit and missing Cron alert route remain unresolved. The
enabled timers do not make C2 operational while Sentry ignores their
check-ins. Follow [ntfy-migration-plan.md](ntfy-migration-plan.md) for the
replacement route and its acceptance gates.

### NVMe error-log slack (2026-11-14)

A second reboot raised the counter to 13,567 and the probe alerted again, with
media errors 0, critical warning 0 and unsafe shutdowns still 62. One harmless
`Invalid Field in Command` entry appears per boot, so `nvme_probe.py` now alerts
on `nvme_error_log_entries_increased` only when the counter is more than 20
above the baseline. Media errors, critical warning, low spare, SMART failure and
unsafe shutdowns still alert on any change. The live baseline file stays at
13,567.

### Post-reboot monitoring snapshot (2026-11-09)

After the 14:30 SAST kernel update reboot, the NVMe probe reported
`nvme_error_log_entries_increased`: the live error-log counter was 13,566
versus the recorded baseline of 13,565. A read-only SMART query passed overall
with critical warning 0, spare 100%, 3% used, media errors 0, and unsafe
shutdowns 62. The newest error-log record reports `Invalid Field in Command`;
its source and timing remain unknown, but the count was stable on later probes
and the current-boot kernel journal had no matching NVMe error. After reviewing
this evidence, the owner approved reconciling the baseline to 13,566. The
previous live file is preserved at
`/etc/home-server-monitoring/nvme-baseline.json.pre-section-b-20261109T153800`.
The probe and health checks passed afterward. Future counter increases still
require review; the monitor remains enabled.

The post-reboot Home Assistant backup monitor initially failed because systemd
had no current-boot service-exit timestamp, despite the 06:17 SAST backup having
completed successfully before reboot. A fresh encrypted backup was verified
to R2 at 14:57 SAST; the subsequent health run reported only the storage issue
and cleared the backup failure state. The maintenance window was marked
aborted at 15:05 SAST while the NVMe probe failed. After the approved baseline
reconciliation, the probe passed at 15:39:18, maintenance completion succeeded
at 15:39:28, and the health run passed at 15:39:41. All C2 failure markers were
cleared; the heartbeat also succeeded at 15:39:33.

### Install map

| Source | Destination | Owner and mode |
| --- | --- | --- |
| `monitoring/home_server_monitor.py`, `nvme_probe.py`, `kernel_health.py`, `requirements.lock` | `/opt/home-server-monitoring/` | root:root 0644 |
| `monitoring/health.env.example`, after threshold review | `/etc/home-server-monitoring/health.env` | root:root 0644 |
| reconciled `monitoring/nvme-baseline.json.example` | `/etc/home-server-monitoring/nvme-baseline.json` | root:root 0644 |
| `monitoring/sysusers.d/home-server-monitoring.conf` | `/etc/sysusers.d/home-server-monitoring.conf` | root:root 0644 |
| `monitoring/tmpfiles.d/home-server-monitoring.conf` | `/etc/tmpfiles.d/home-server-monitoring.conf` | root:root 0644 |
| `monitoring/systemd/*.service` and `*.timer` | `/etc/systemd/system/` | root:root 0644 |
| Healthchecks project ping key (provisioned outside Git) | `/etc/home-server-monitoring/healthchecks-ping-key` | root:root 0600; loaded only by the health and heartbeat services |
| Healthchecks Management API key (provisioned outside Git) | `/etc/home-server-monitoring/healthchecks-management-api-key` | root:root 0600; used only for management |
| Python venv and maintenance state | `/opt/home-server-monitoring/venv`, `/var/lib/home-server-monitoring-c2/` | root-owned venv; monitoring user state, 0750 |
| sanitized probe results | `/run/home-server-monitoring/{nvme-health,kernel-health}.json` | root:home-server-monitoring 0640 |

The existing Sentry DSN remains at `/etc/home-collector/sentry_dsn` for
application and collector reporting. The heartbeat and health services load
the shared Healthchecks ping credential through systemd; never put URLs in Git
or logs. Keep Sentry application-error and collector alerting intact; see
[ntfy-migration-plan.md](ntfy-migration-plan.md) for acceptance steps.

C2 uses `/var/lib/home-server-monitoring-c2` for its maintenance state. The
systemd units must not manage `/var/lib/home-server-monitoring`, which contains
the root-owned C1 Beszel state.

### Original Sentry deployment procedure (historical)

This procedure records the C2 staging and Sentry rollout steps. C2 is already
installed and its timers are enabled, but Sentry has no available Cron monitor
capacity. Do not rerun the install or use the Sentry activation gate below for
the replacement route; follow [ntfy-migration-plan.md](ntfy-migration-plan.md)
for the next alerting change.

1. Authenticate sudo with `sudo -v` inside the persistent deployment SSH
   session before running any privileged command. Use `sudo -n` below from
   that same session. If a new SSH session is opened, authenticate within it;
   never assume sudo credentials carry across sessions. If `sudo -n` fails,
   stop and ask the owner to authenticate in the active session.
2. Confirm `/var/lib` and `/opt/home-server-monitoring` remain on `/` using
   `findmnt -T /var/lib` and `df -h /`. Keep C1's
   `/var/lib/home-server-monitoring` ownership and data
   unchanged. Do not inspect WD devices, mounts, contents, or the hash job.
3. Stage only the C2 files from the reviewed commit in the unprivileged
   deployment account's private directory `/home/gustav/home-server-c2-stage`,
   preserving `systemd/`, `sysusers.d/`, and `tmpfiles.d/` subdirectories; do
   not stage credentials. In the sudo-authenticated SSH session, install the
   scripts, lock, policy files, and units from that directory. Compare any
   existing target with the reviewed source first and stop on differences.
   Preserve the C1 Compose files and Docker proxy unit. The live check found the
   Python 3.14 venv package missing, so install it before creating the C2 venv:

   ```bash
   sudo -n apt-get install -y --no-install-recommends python3.14-venv
   sudo -n install -d -o root -g root -m 0755 /opt/home-server-monitoring
   if sudo -n test -d /etc/home-server-monitoring; then
     sudo -n stat -c '%A %U:%G %n' /etc/home-server-monitoring
   else
     sudo -n install -d -o root -g root -m 0700 /etc/home-server-monitoring
   fi
   sudo -n install -o root -g root -m 0644 /home/gustav/home-server-c2-stage/home_server_monitor.py /opt/home-server-monitoring/home_server_monitor.py
   sudo -n install -o root -g root -m 0644 /home/gustav/home-server-c2-stage/nvme_probe.py /opt/home-server-monitoring/nvme_probe.py
   sudo -n install -o root -g root -m 0644 /home/gustav/home-server-c2-stage/kernel_health.py /opt/home-server-monitoring/kernel_health.py
   sudo -n install -o root -g root -m 0644 /home/gustav/home-server-c2-stage/requirements.lock /opt/home-server-monitoring/requirements.lock
   sudo -n install -o root -g root -m 0644 /home/gustav/home-server-c2-stage/health.env.example /etc/home-server-monitoring/health.env
   sudo -n python3 -m venv /opt/home-server-monitoring/venv
   sudo -n /opt/home-server-monitoring/venv/bin/python -m pip install --disable-pip-version-check --no-cache-dir --require-hashes --only-binary=:all: --index-url https://pypi.org/simple -r /opt/home-server-monitoring/requirements.lock
   ```

   Install only these C2 units from the staged `systemd/` directory:
   `home-server-health.service`, `home-server-health.timer`,
   `home-server-heartbeat.service`, `home-server-heartbeat.timer`,
   `home-server-kernel-health@.service`,
   `home-server-kernel-health@.timer`,
   `home-server-maintenance-abort.service`,
   `home-server-maintenance-complete.service`,
   `home-server-maintenance-start.service`, `home-server-nvme@.service`, and
   `home-server-nvme@.timer`. Do not install the C1 Docker proxy unit again.
   Install these units with:

   ```bash
   for unit in home-server-health.service home-server-health.timer home-server-heartbeat.service home-server-heartbeat.timer home-server-kernel-health@.service home-server-kernel-health@.timer home-server-maintenance-abort.service home-server-maintenance-complete.service home-server-maintenance-start.service home-server-nvme@.service home-server-nvme@.timer; do
     sudo -n install -o root -g root -m 0644 "/home/gustav/home-server-c2-stage/systemd/$unit" "/etc/systemd/system/$unit"
   done
   sudo -n install -o root -g root -m 0644 /home/gustav/home-server-c2-stage/sysusers.d/home-server-monitoring.conf /etc/sysusers.d/home-server-monitoring.conf
   sudo -n install -o root -g root -m 0644 /home/gustav/home-server-c2-stage/tmpfiles.d/home-server-monitoring.conf /etc/tmpfiles.d/home-server-monitoring.conf
   ```

   The current Lenovo's `/etc/home-server-monitoring` is root-only and already
   contains `monitoring.env`; preserve that directory's ownership, mode, and
   contents. In particular, do not apply mode 0755 to this existing directory.
   Keep `health.env` secret-free, root-owned, and mode 0644. Its thresholds
   must agree with the observed cadence before activation. The reconciled
   baseline is only for the root controller identified in step 5. Create the
   venv on `/` and install only the hash-locked packages from the official
   Python package index.
4. Run `systemd-sysusers` and `systemd-tmpfiles --create` for only the new C2
   entries. Verify only the C2 units, then reload systemd:

   ```bash
   sudo -n systemd-sysusers /etc/sysusers.d/home-server-monitoring.conf
   sudo -n systemd-tmpfiles --create /etc/tmpfiles.d/home-server-monitoring.conf
   sudo -n systemd-analyze verify \
     /etc/systemd/system/home-server-health.service \
     /etc/systemd/system/home-server-health.timer \
     /etc/systemd/system/home-server-heartbeat.service \
     /etc/systemd/system/home-server-heartbeat.timer \
     /etc/systemd/system/home-server-kernel-health@.service \
     /etc/systemd/system/home-server-kernel-health@.timer \
     /etc/systemd/system/home-server-maintenance-abort.service \
     /etc/systemd/system/home-server-maintenance-complete.service \
     /etc/systemd/system/home-server-maintenance-start.service \
     /etc/systemd/system/home-server-nvme@.service \
     /etc/systemd/system/home-server-nvme@.timer
   sudo -n systemctl daemon-reload
   ```

   Confirm `/etc/home-collector/sentry_dsn` exists by checking its presence
   and permissions only. Never read or print it. Stop if the credential is
   absent; provision it separately from the owner's secure source, root-owned
   and mode 0640, before activation.
5. Derive the NVMe controller from the root filesystem's block-device path
   only. Do not run `smartctl --scan`, query any other device, or use a general
   SMART option in Beszel. Reconcile `nvme-baseline.json` to the current
   internal controller, including the historical error-log and unsafe-shutdown
   counters. The probe itself verifies the selected controller resolves from
   `/` before it invokes `smartctl`. Install the baseline only after all three
   counters match the reviewed example:

   ```bash
   sudo -n install -o root -g root -m 0644 /home/gustav/home-server-c2-stage/nvme-baseline.json.example /etc/home-server-monitoring/nvme-baseline.json
   ```

   If the path is ambiguous or the counters differ, stop; do not raise the
   baseline to silence a new health error. Keep the NVMe timer disabled and
   report the acceptance gap for review.
6. Confirm that the existing Sentry email workflow will alert on Cron-monitor
   incidents for this project. The current high-priority issue email workflow
   has no explicit Cron-monitor source, so do not treat it as verified. Do not
   change Sentry routing during installation. Complete the separately
   review-approved email test only after the route is confirmed.
7. Enable only the new C2 timers, using the reviewed controller instance (for
   example `nvme0` only if that is confirmed from `/`):

   ```bash
   sudo -n systemctl enable --now home-server-heartbeat.timer home-server-health.timer
   sudo -n systemctl enable --now home-server-nvme@nvme0.timer home-server-kernel-health@nvme0.timer
   ```

   The heartbeat does not read collector or application state. Do not restart
   Docker, Home Assistant, Tailscale, or the collector.
8. Verify separate Sentry check-ins for heartbeat, applications, data
   freshness, backups, storage, and maintenance state. Confirm the check-in
   failure threshold is two, the existing Sentry email route receives a
   separately approved test alert, and successful backup signals reflect the
   existing round-trip
   verification. Check `systemctl --failed`, all new timers, current collector
   freshness and backup age, Home Assistant availability, NVMe/kernel probe
   age, available memory, and `df -h /`. Report anything that could affect the
   WD migration in the task chat.

### Maintenance check-ins

Record maintenance start before its work, then finish only after the job's
post-run or post-reboot checks have passed:

```bash
sudo -n systemctl start home-server-maintenance-start.service
# Perform the separately reviewed maintenance and recovery checks.
sudo -n systemctl start home-server-maintenance-complete.service
```

The start service writes a state record on the internal SSD. The existing
five-minute health timer reports the maintenance monitor as healthy while that
record is under six hours old, and as failed after an abort or timeout. The
monitor is created with the other scheduled C2 monitors when the health timer
first runs. If maintenance is abandoned or fails, mark it with
`home-server-maintenance-abort.service`; the state remains visible until
recovery. Completion removes the state only after the host, critical services,
collector data freshness, backups, root capacity, and configured NVMe/kernel
checks pass. Do not enable the health timer before the separate C2 activation
approval.

### C2 rollback

Disable and stop only `home-server-heartbeat.timer`, `home-server-health.timer`,
and the configured `home-server-nvme@<controller>.timer` and
`home-server-kernel-health@<controller>.timer`. Leave C1 running and preserve
`/var/lib/home-server-monitoring` (C1), `/var/lib/home-server-monitoring-c2`
(C2), probe evidence, the SMART baseline, and the existing Sentry credential.
Do not touch WD storage, existing services, Docker, Home Assistant, Tailscale,
the collector, or Serve routes.

The diagnostics service also requires the system account and private group
home-collector-diagnostics with no home directory or login shell. Its tmpfiles
rule creates the runtime directory before Compose mounts it. Recreate the
existing UID/GID ownership and modes for application data and /etc/home-collector
from the operational README; do not copy the live database or credentials from
the Lenovo.

## Replacement-host prerequisites

Before installing services, confirm the replacement host has:

- A supported Ubuntu release with `docker.io` and the Docker Compose v2 plugin,
  `systemd`, the venv package matching its Python interpreter, `nftables`, `ufw`,
  `rclone`, `age`, `curl`, and `sqlite3` available.
- Working DNS and time synchronization, outbound access to GHCR, Cloudflare R2,
  the telemetry receiver and Supabase, plus owner-authorized Tailscale enrollment.
- Empty service destinations listed in the install map, with `/opt`, `/etc`,
  `/var/lib` and `/var/backups` space planned for restored data and backups.
- The `home-collector-diagnostics` system user and group, and the existing
  collector UID/GID 10001 ownership for `/var/lib/home-collector`.
- Secure access to the age identity, R2 credentials, Tailscale enrollment,
  collector device credentials and HMAC/Sentry secrets. Provision them directly
  on the host with root-only permissions; never put their values in Git or logs.
- A verified Home Assistant recovery archive and collector archive, the
  published collector GHCR digest, a tested Home Assistant image digest, and
  the server-approved collector generation receipt before collector egress.

Do not enable the collector until its offline restore, identity/generation
checks and receipt reconciliation have succeeded. The age identity must be
available to decrypt on the trusted Mac; do not install the private key on the
server.

## Backup and recovery dependencies

Both backup jobs create encrypted archives and verify the R2 object by reading
it back and comparing ciphertext bytes. The collector takes an online SQLite
snapshot inside the container, then archives the snapshot, /etc/home-collector
and release.env. Home Assistant stops briefly to create a consistent archive of
its config. The deployed scripts are the source for their exact behavior.

The archives do not contain host Compose/systemd configuration, the collector
image, root's rclone credentials, Tailscale identity, or server-side Supabase
enrollment and source assignments. The recovery procedure is in
../../docs/home-server-recovery.md.

The private age identity stays on the owner's Mac. The audit confirmed that key
was used for decryption but did not verify a separate secure recovery copy.
Replacement-host recovery therefore depends on first confirming that second
copy. R2 credentials must be provisioned separately from the owner's secure
credential source; neither the access key nor secret is in the templates.

For collector recovery, keep the previous host stopped and the restored
collector offline. Verify the SQLite database, persistent collector identity,
generation, pending batches and query revisions. Obtain the server-issued
generation reconciliation receipt and reconcile to the server-approved
generation before allowing cloud egress. Preserve server-side enrollment and
source assignments; do not invent a receipt or start two collectors with the
same identity.

## Deployment procedure

This procedure is for a replacement host after a separate recovery decision.
It is not an instruction to rebuild or synchronize the active Lenovo.

1. Record the source commit, Home Assistant and collector image digests, and
   recovery points. Confirm the old collector is stopped and will stay offline.
2. Prepare a supported Ubuntu host, Docker Compose, root-owned deployment
   directories and the approved Tailscale access path. Create the diagnostics
   system account/group if that service will be restored. Enroll this host as a
   new Tailscale node; do not copy the old node state.
3. Provision secrets from the owner's secure sources. Replace every template
   placeholder before use. Set the existing collector ID from the verified
   restored database and use a collector digest published by the GHCR workflow.
   Set the Home Assistant image to a digest tested with the selected recovery
   point. Configure root's rclone remote separately.
4. Review the captured Compose, systemd, firewall and script files. Install them
   only into empty destinations with the documented owner and modes. If any
   target path already exists, stop and compare it. Keep identical files in
   place; resolve differences separately before proceeding. Never use rsync
   deletion or replace a live database.
5. Restore Home Assistant into a private staging directory. Check Recorder
   integrity and config, then start a disposable instance without network or
   published ports. Install it at the service path only after those checks pass.
6. Restore the collector into private staging. Run its offline restore and
   verification, inspect identity/generation and evidence counts, then obtain
   and apply the server-issued generation receipt while collection and network
   egress remain disabled.
7. Rebuild firewall policy from reviewed values for the replacement host. First
   confirm the LAN interface, IPv4 subnet, IPv6 policy and remote access path
   from a local console or a second, independently verified Tailscale session.
   Set `IPV6=yes` in `/etc/default/ufw` when IPv6 filtering is required; the UFW
   rules must cover IPv6 as deliberately as IPv4. Keep the default inbound deny
   and outbound allow policy, then add only the needed SSH/Tailscale and LAN
   access rules. Validate with `sudo ufw show added`, `sudo ufw status verbose`
   and `sudo nft list ruleset` before enabling or reloading either firewall.
   Never apply the captured `wlp107s0`/`192.168.10.0/24` rule without checking
   that it matches the replacement host. A mistaken UFW or nftables change can
   lock out SSH and Tailscale; keep console access available and do not close
   the verified session until reconnection succeeds. Install the tmpfiles rule
   and systemd units, then activate the required host services:

       sudo systemd-tmpfiles --create /etc/tmpfiles.d/home-collector-diagnostics.conf
       sudo systemctl daemon-reload
       sudo systemctl enable --now docker.service tailscaled.service
       sudo systemctl enable --now homeassistant-firewall.service home-collector-diagnostics.service home-collector-time-sync.timer

   Do this only after reviewing the host-specific firewall rules.
8. Start Home Assistant with the staged, digest-pinned image and its restored
   config using the homeassistant.env image pin. Verify the local API and
   configure Tailscale Serve using tailscale-serve.md. Run the backup service
   once and verify its R2 round trip before enabling the Home Assistant timer:

       sudo docker compose -f /opt/homeassistant/compose.yaml --env-file /opt/homeassistant/homeassistant.env up -d
       sudo systemctl start homeassistant-backup.service
       sudo systemctl enable --now homeassistant-backup.timer
9. Start exactly one collector only after generation reconciliation passes and
   the old host is confirmed offline. Then enable the watchdog timer. Run the
   backup service once and verify its R2 round trip before enabling the collector
   backup timer:

       sudo docker compose -f /opt/home-collector/compose.yaml --env-file /opt/home-collector/release.env up -d
       sudo systemctl enable --now home-collector-watchdog.timer
       sudo systemctl start home-collector-backup.service
       sudo systemctl enable --now home-collector-backup.timer

   Verify health, new durable observations, cloud acknowledgement, pending and
   quarantined batches, backup jobs and Tailscale routes.
10. Record the recovery point, resulting generation, source commit, image
    digests, GHCR workflow run, observed service health and remaining gaps.

For the active Lenovo, baseline adoption is read-only: compare deployed files
with this source and review differences. Make no production file, service,
network, database, backup-retention or Tailscale change as part of capturing
this baseline. Any later deployment or reconciliation is a separate reviewed
operation.
