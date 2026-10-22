# Home collector operations

This package is built on macOS; final Ubuntu acceptance belongs on the Lenovo.
Tuya and ISMRT remain authoritative. Publishing an image never changes authority.

## Commission the host

Confirm the target SSD and backups before installing Ubuntu. Record exact Lenovo
model, supported firmware, battery health, Ethernet availability, DHCP reservations,
router isolation, Tailscale owner devices, encrypted off-device backup destination,
and encryption/unattended unlock policy. Do not promise remote recovery from a
firmware hang, failed SSD, interactive unlock or unsupported AC auto-power-on.

Install supported Ubuntu LTS, Docker Engine with Compose, Tailscale, SSH, Cockpit,
`age` and `util-linux`. Permit management only over owner-approved tailnet identities.
Use MFA/device approval and deny collector-initiated tailnet access. No public ports,
Docker socket, Docker-group membership for the collector, CI runner or host networking.
Router isolation must allow enrolled devices, DNS/NTP and HTTPS while denying private
PCs/NAS/router administration. Verify bridge egress from the actual container.

Set host timezone to Africa/Johannesburg; enable NTP. Configure lid/suspend behavior
on AC and battery, cooling, low-battery shutdown and unattended startup. Automatic OS
reboots remain disabled until headless boot and physical recovery are qualified.

As host administrator create `/etc/home-collector` (root:10001, 0750),
`/var/lib/home-collector` (10001:10001, 0700), `/opt/home-collector` (root:root, 0750).
Install compose.yaml, ops scripts and release.env under `/opt/home-collector`.
Configuration and secret files are root:10001, 0640, mounted read-only. The collector
must never receive Supabase service credentials or Cloudflare deploy tokens.
See the collector README/config example for the current validated configuration.

`release.env` contains only an enrolled persistent `COLLECTOR_ID` and
`COLLECTOR_IMAGE=ghcr.io/gustav2811/tapo-collector@sha256:<verified digest>`.
Tag names or `latest` are not deployment identifiers. The image workflow runs tests
and builds amd64 on each PR; a `tapo-v*` release tag publishes and records its digest.

## Collector image releases: GHCR required

- Every agent must publish production collector images through the repository's `.github/workflows/tapo.yml` release workflow. Commit and push the source, create a unique `tapo-v*` release tag on that commit, and wait for the workflow's tests and linux/amd64 image publication to succeed.
- Deploy only `ghcr.io/gustav2811/tapo-collector@sha256:<published digest>`, using the digest recorded by the successful workflow. Pull that exact reference on the Lenovo before replacing the container. Record the source commit, workflow run, registry digest and previous release for rollback.
- Never deploy a local build, bare `sha256:` image ID, mutable tag or `latest`. Never transfer images with `docker save`/`docker load`, SCP, SSH streams or tar archives. Local builds are for testing only. A previous local-image deployment is historical state, not permission to repeat it.
- If GHCR publication, authentication or pulling fails, stop the deployment and report the blocker. Do not bypass GHCR. An exception requires an explicit user instruction authorizing that specific alternative.
- Preserve the existing collector identity, SQLite spool, secrets and source assignments. Follow the current backup/watchdog runbook, then verify container health, fresh durable observations and cloud acknowledgements after replacement; verify Sentry receipt when changing reporting.

## Start and inspect

```sh
cd /opt/home-collector
docker compose --env-file release.env config -q
docker compose --env-file release.env pull
docker compose --env-file release.env up -d --wait
docker compose --env-file release.env exec -T collector collector status --json
docker compose --env-file release.env logs --tail 100 collector
```

Enable Docker on boot. Install the watchdog service/timer under `/etc/systemd/system`
and enable the timer. It uses internal loop health, not WAN/device success; Docker
health alone does not restart an unhealthy container. After three restarts in one
hour it logs an operator error and stops restarting. Tailnet host reachability,
collector liveness, device freshness and cloud acknowledgements are separate signals.
Install `home-collector-time-sync.service` and `.timer` under
`/etc/systemd/system` and enable the timer. It records the host's actual
`timedatectl` NTP synchronization result in `/var/lib/home-collector/` with a
timestamp. The collector reads it through its existing data mount and treats
missing or older-than-three-minute checks as unknown.

## Maintenance, update and rollback

Create `/etc/home-collector/maintenance` and stop the watchdog timer before planned
stops. Configure `BACKUP_DESTINATION` to an actual mounted separate filesystem and
`AGE_RECIPIENT` to your public encryption recipient. Keep the private key off-device.
Install the supplied backup service/timer and root-only `backup.env` for daily encrypted copies. Each upgrade starts that same systemd service and verifies its result before replacing the running release, so the root-owned environment file is loaded even from a clean deployment shell.
A failed or stale backup must be investigated; local copies do not satisfy backup RPO.
The retention tool keeps seven daily and four weekly encrypted copies. Preview with `python3 /opt/home-collector/retention.py "$BACKUP_DESTINATION"`. Only after a successful actual encrypted restore, create root-owned `/etc/home-collector/restore-qualified` to enable bounded automatic retention after verified backups. Never delete pending telemetry
as a storage-retention policy.

`deploy.sh <image@sha256:digest>` validates a digest, requires maintenance and verified
off-device backup, records the previous manifest, pulls the image and waits for
internal health. Verify new observations and matching committed acknowledgements
before removing maintenance and re-enabling the watchdog. No automatic image updates.
Keep the previous image. Spool schema v1 has no downgrade migration: only roll back
to a release explicitly declaring schema-v1 compatibility; otherwise restore a
backup offline and reconcile the server generation before reconnecting uploads.

## Backup and restore

`docker compose --env-file release.env exec -T collector python /opt/ops/backup.py backup /data/collector.sqlite3 /data/backup.sqlite3`
uses SQLite's online API, checks integrity and preserves identities/pending bytes.
It refuses an existing destination. Copying live SQLite files without the API is unsafe.
The off-device wrapper encrypts spool, config and release metadata and verifies the
copied ciphertext byte-for-byte. A separate restore test is required to establish
that the owner possesses the right decryption key. Backup age over 24 hours degrades
health; during destination failure the RPO is the last verified off-device copy's age.

To restore, stop the service/watchdog, prevent cloud egress, decrypt with `age -d`
using the off-device key and extract into a private empty staging directory. Verify
with host Python and the supplied `ops/backup.py verify <staged.sqlite3>` and `backup.py restore <staged.sqlite3>
<new.sqlite3>`. Never replace an active database or start two restored collectors.
Compare enrolled collector identity, pending batch hashes and query revisions. Restore
of an older snapshot requires a server-enrolled generation change; do not silently
reuse stale revisions. Reconnect only after reconciliation; duplicate tombstones
make already committed batch replay safe. Record measured recovery time and RPO.

## Lenovo acceptance and recovery checklist

Before cutover, record pass/fail evidence for headless cold boot within five minutes;
monitor/keyboard removal; lid closed AC/battery thermals; private SSH/Cockpit from
outside home Wi-Fi; denied management/LAN paths; process/daemon kill recovery;
72-hour WAN interruption/replay; Tailscale-only failure; single-device outage;
full spool protection; graceful low-battery shutdown; AC restoration; pinned upgrade
and compatible rollback; failed destination/backup recovery and actual encrypted
restore; and seven days unattended operation. Record wall power and physical recovery
contact. Mac/Docker tests do not certify any of these host behaviors.

When telemetry is stale, inspect status locally before restarting. WAN/device failure
requires network/device diagnosis, not restart loops. Preserve spool and logs. A full
disk needs operator storage recovery without deleting unacknowledged observations.
If the host is unreachable and power/firmware/unlock failed, physical intervention
is required. Production cutover remains a separate explicitly recorded action.

Cloud administrators enable `TAPO_MAINTENANCE_ENABLED=true` on the existing ingest
consumer only after both Tapo migrations are present. Its existing daily health job
then prunes only eligible evidence older than 90 days; dedup tombstones and compact
reading/audit provenance remain. No second queue consumer or cron is introduced.
Cloud backup health comes from immutable signed collector health snapshots. Unknown
or failed off-device backup status is degraded even when uploads are current.
