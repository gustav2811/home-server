# Home Collector — deployment and operator README

> **Agent context.** This file describes the **actual deployed home telemetry stack**, initially verified on **2026-10-22**, with recovery audit updates through **2026-11-04**. It is operational context, not an installation tutorial and not a source of credentials. Read alongside [`ARCHITECTURE.md`](./ARCHITECTURE.md) for the Mermaid data-flow diagram and short command cheat sheet.
>
> The existing repository PRDs and `apps/tapo-collector/README-operations.md` describe earlier plans, including a mounted-filesystem backup. **The live host uses Cloudflare R2 and `/opt/home-collector/backup-r2.sh` instead.** Some old docs may still say Tapo is shadow-only or the Lenovo is not commissioned; those deployment claims are superseded by this record.

For the 2026-11-04 backup audit, restore evidence and replacement-host procedure,
see [Home server backup and recovery baseline](../home-server-recovery.md).

## 1. What it does

A small, headless Lenovo laptop polls a Tapo P110 smart plug on the Lelit Bianca espresso machine and two Tapo L530 bulbs. It saves native observations in a persistent SQLite outbox and uploads signed batches to a Cloudflare Worker. The Worker validates them and calls Supabase ingestion; the household energy dashboard reads canonical daily readings from Supabase. Each morning an independently verified, **age-encrypted off-site backup** is copied to Cloudflare R2. The decryption identity is on the owner's Mac, **not** the Lenovo.

**Design principle:** this is a small home server. Preserve working collection, safe recovery and straightforward operations. Do not introduce a larger orchestration/monitoring stack without a concrete reason.

## 2. Deployed components

| Component | Actual location / identity | Purpose |
|---|---|---|
| Host | Lenovo Yoga 730-13IWL, Ubuntu Server 26.04.1 LTS, `home-server` | Always-on headless Linux host |
| LAN | `192.168.10.78`, wired `enx00e04c295520` (Wi-Fi `wlp107s0` backup at `.79`) | Reaches Tapo devices on home Wi-Fi |
| Tailnet | `100.65.165.88`, Tailscale SSH enabled | Private remote administration |
| Collector | Docker Compose service `collector`; container `home-collector-collector-1` | Tapo polling, durable spool, signed uploads |
| Collector enrollment | `lenovo-home-server-01`, generation `1` at commissioning | Persistent identity bound to local SQLite spool |
| Image | `sha256:93b802ae2643f511e97572a273dd7fcdcf368546772fc77c847b0fd937b3020b` | Sentry image loaded locally on 2026-10-22; historical exception, superseded by mandatory GHCR policy below. See `release.env` for current value. |
| Telemetry receiver | Cloudflare Worker `investments-telemetry-mac-acceptance` | HMAC verification and synchronous Supabase RPC ingest |
| Receiver endpoint | `https://investments-telemetry-mac-acceptance.gustav-klingbiel.workers.dev/v1/telemetry/tapo/batches` | POST-only signed batch endpoint |
| Signing key ID | `lenovo-20261022` | Cloudflare `COLLECTOR_HMAC_KEYS` entry for Lenovo (never commit key material) |
| Supabase | Project `finance-data` (`irykogsfzzoexmnnthgc`), schema `consumption` | Device enrollment, evidence, readings |
| Dashboard | `personal-finance:apps/dashboard/features/utilities/` and `personal-finance:apps/dashboard/domain/consumption/` | Household utilities and energy views |
| Backup destination | Private R2 bucket `home-collector-backups` | Encrypted off-site archives |
| R2 client | Host root `rclone` remote `r2backup` | Upload/download backup objects via S3-compatible API |
| Recovery identity | Mac `~/.config/home-collector/identity.txt` | `age` private decryption identity, **not on server** |

**Naming caveat:** the Cloudflare Worker retains the old `mac-acceptance` name, but it is currently receiving **Lenovo** telemetry. The *Mac collector* itself is disabled in Supabase. The Worker name does not imply that the laptop is still collecting on the Mac.

### Tapo LAN devices

| Device | Supabase measurement target |
|---|---|
| Bianca P110 | `lelit-bianca` |
| Tapo L530 1 | `tapo-bulb-1` |
| Tapo L530 2 | `tapo-bulb-2` |

Private device addresses and provider IDs remain in the host-only configuration; do not copy them into tracked documentation. The collector validates each stable provider ID while polling. P110 reports meter readings (including current power and daily/hourly energy). The bulbs report provider usage, which should **not** be represented as independent physical metering.

## 3. Architecture and source code

```
Tapo P110 + L530 bulbs --LAN--> Docker collector on Lenovo
                                     |
                                persistent SQLite
                                     |
                             signed HTTPS/HMAC
                                     v
                    Cloudflare telemetry Worker
                                     |
                             Supabase ingest RPC
                                     v
               consumption raw evidence + readings
                                     |
                       canonical_daily_energy_v1
                                     v
                  Household utilities dashboard

Lenovo snapshot + config --age encrypt--> Cloudflare R2
                                 R2 --> Mac (decrypt + integrity test)
```

Important repository paths (source-of-truth for code, **not necessarily the same as the deployed host files**):

- `apps/tapo-collector/src/tapo_collector/service.py`: poll scheduling and device collection.
- `apps/tapo-collector/src/tapo_collector/adapters.py`: Tapo API normalization.
- `apps/tapo-collector/src/tapo_collector/store.py`: persistent SQLite spool, immutable pending batches, collector identity and diagnostics.
- `apps/tapo-collector/src/tapo_collector/transport.py` and `wire.py`: HTTPS upload and HMAC signing.
- `apps/tapo-collector/src/tapo_collector/cli.py`: `collector` CLI (`run`, `collect-once`, `status`, `healthcheck`, etc.).
- `apps/tapo-collector/Dockerfile`, `apps/tapo-collector/compose.yaml`: image and Compose definitions.
- `apps/tapo-collector/ops/backup.py`: online SQLite snapshot/verify logic **included in the container image**.
- `apps/tapo-collector/README-operations.md`: original operations runbook; its mounted-filesystem backup instructions are **not** the current R2 deployment.
- `personal-finance:apps/telemetry-cloudflare/src/index.ts`: HMAC authentication, validation and Supabase RPC call.
- `personal-finance:apps/telemetry-cloudflare/wrangler.toml`: Worker configuration; explicitly enabled `mac-acceptance` environment.
- `personal-finance:supabase/migrations/20261018042937_tapo_atomic_ingestion.sql` and follow-up `tapo_*` migrations: database ingestion, enrollment, reading eligibility and reporting semantics.
- `personal-finance:apps/dashboard/lib/supabase/read.ts`: calls `canonical_daily_energy_v1` and `tapo_collector_status_v1`.
- `personal-finance:apps/dashboard/features/utilities/queries.ts`: loads the energy panel data.
- `personal-finance:apps/dashboard/domain/consumption/energy-model.ts`: utilities computations and presentation model.
- `docs/tapo-consumption-prd.md`, `docs/home-collector-prd.md`, `docs/tapo-delivery.md`: design/background; **some deployment status is outdated**.

## 4. Paths on the Lenovo (actual deployment)

| Host path | Contents / owner |
|---|---|
| `/opt/home-collector/compose.yaml` | Docker Compose service definition |
| `/opt/home-collector/release.env` | `COLLECTOR_ID`, digest-pinned `COLLECTOR_IMAGE` (root only) |
| `/opt/home-collector/backup-r2.sh` | **Live R2 backup wrapper**, manually installed on the host |
| `/opt/home-collector/watchdog.sh` | **Live watchdog**, manually installed on the host |
| `/etc/home-collector/config.json` | Devices, LAN IPs, upload endpoint, key ID and secret-file paths |
| `/etc/home-collector/tapo_username` | Tapo login; sensitive |
| `/etc/home-collector/tapo_password` | Tapo password; sensitive |
| `/etc/home-collector/telemetry_hmac` | Raw collector HMAC signing secret; sensitive |
| `/etc/home-collector/backup.env` | R2 remote name and public `age` recipient |
| `/var/lib/home-collector/collector.sqlite3` | **Durable telemetry database; do not delete or blindly copy while active** |
| `/var/lib/home-collector/time-sync-status.json` | Host NTP status evidence |
| `/root/.config/rclone/rclone.conf` | R2 S3 endpoint and access credentials, root mode `0600`; sensitive |
| `/etc/systemd/system/home-collector-{time-sync,watchdog,backup}.{service,timer}` | Three systemd service/timer pairs |

On the host, `/etc/home-collector` is `root:10001` mode `0750`; config and Tapo/HMAC credentials are `root:10001` mode `0640`. Collector container runs unprivileged as `10001:10001`, read-only root filesystem, no privileged ports or Docker socket. `/var/lib/home-collector` is owned by UID/GID `10001:10001`.

**Do not commit secrets, `.env` files, rclone credentials or a restored tarball containing these files.** The operational backup script is currently host-only. If incorporating it into the repo, review and sanitize it and keep the deployed variant aligned with source.

## 5. Supabase: enrollment, source cutover and data ownership

- `consumption.devices`: physical device records, current names `Bianca P110`, `Tapo L530 1`, `Tapo L530 2`.
- `consumption.tapo_collectors`: `lenovo-home-server-01` is **active**; historical `mac-acceptance-20261017` is **disabled** (2026-10-22).
- `consumption.tapo_collector_devices`: which devices each collector may submit observations for.
- `consumption.tapo_committed_batches`: immutable ingestion receipts/deduplication identities.
- `consumption.tapo_observations`, `consumption.tapo_reading_revisions`: native evidence and revision trail.
- `consumption.readings`: normalized readings; historic Tuya and new Tapo records coexist.
- `consumption.device_source_assignments`: explicit, effective-dated canonical source selection.
- `public.ingest_tapo_batch_v1`: service-only ingest RPC used by Worker.
- `public.canonical_daily_energy_v1`: daily consumption queried by the dashboard.
- `public.tapo_collector_status_v1`: dashboard collector status RPC.

**Verified canonical change on 2026-10-22** (the owner confirmed the Tapo app's P110 energy readings exactly matched):

- Target `lelit-bianca` uses **Tapo P110 from 2026-10-18 00:00 SAST** (`2026-10-17 22:00 UTC`), enforced by an enabled `device_source_assignments` record.
- Historical **Tuya** readings remain untouched and canonical before the switch (108 historic Tuya energy rows retained).
- **2026-10-17** is intentionally a partial hardware-transition day and not reported as a complete canonical day.
- Canonical query verified: 2026-10-15 / 16 use **Tuya**; 2026-10-18 / 19 / 20 / 21 use **Tapo**. No duplicate source totals.
- Bulb observations/readings are ingested but **no canonical-source assignments were enabled for the bulbs** by this change.
- ISMRT remains the whole-home meter/usage-charge source. Tapo does not become financial authority.

**Remaining optional cleanup:** retire or disable stale upstream Tuya **poll scheduling/health checks** if that job still runs. The physical BNeta/Tuya plug was decommissioned; no Cloudflare ingest-job configuration was changed during the canonical assignment update. Keep its historical rows.

## 6. Operating commands

On your **Mac**, `ssh home-server` uses the preconfigured LAN SSH alias when the Mac can reach the home LAN. Remote access without a Tailscale client on the Mac used the **Tailscale admin web SSH Console**; do not assume the Mac's SSH alias works from every external network. Tailscale on the Lenovo is enabled, and an iPhone Tailscale connection was verified.

On the **Lenovo**, use `sudo -i` to enter a root shell for admin operations; `/opt/home-collector` is `root:root 0750` and intentionally inaccessible to the normal account by `cd`.

All Compose examples below use absolute file paths, so they work from any directory:

```bash
# Container health and status
sudo docker compose -f /opt/home-collector/compose.yaml \
  --env-file /opt/home-collector/release.env ps

# Collector's durable status counters / cloud acknowledgement / backup health
sudo docker compose -f /opt/home-collector/compose.yaml \
  --env-file /opt/home-collector/release.env \
  exec -T collector collector status --json

# Application logs
sudo docker compose -f /opt/home-collector/compose.yaml \
  --env-file /opt/home-collector/release.env logs --tail 80 collector

# All three scheduled host services
systemctl list-timers --all | grep home-collector

# Review last daily R2 backup job
systemctl status home-collector-backup.service --no-pager
journalctl -u home-collector-backup.service -n 50 --no-pager

# List encrypted off-site archives (root's rclone remote)
sudo rclone lsl r2backup:home-collector-backups

# Manual encrypted backup (when needed)
sudo systemctl start home-collector-backup.service

# Docker auto-start policy
systemctl is-enabled docker
sudo docker inspect home-collector-collector-1 \
  --format '{{.HostConfig.RestartPolicy.Name}}'
```

Useful status fields: `latest_durable_observation`, `last_cloud_acknowledgement`, `pending_batches` (normally 0 or transiently nonzero), `time_sync` (normally `synchronized`), `offdevice_backup` (`verified`), `offdevice_backup_healthy` (true while recent), `collector_generation` (initially 1). A healthy Docker container alone does **not** prove fresh Tapo readings or cloud delivery.

## 7. Timers and continuity

| Unit | Trigger / role | State after commissioning |
|---|---|---|
| `home-collector-time-sync.timer` | ~Every 60 s; records Ubuntu NTP health | Enabled |
| `home-collector-watchdog.timer` | ~Every 60 s; restarts genuinely unhealthy collector loops, max 3/hour | Enabled |
| `home-collector-backup.timer` | Daily `06:00 SAST` with up to 5 minutes randomized delay | Enabled, first scheduled run 2026-10-23 |

Docker Compose uses restart policy `unless-stopped`; no public ports are published. Cloud upload retry and local SQLite persist across transient WAN failures. **Do not repeatedly restart the collector to fix a Cloudflare or Tapo outage.** Investigate `pending_batches`, request errors and device reachability first.

## 8. Encrypted Cloudflare R2 backups

- Bucket: `home-collector-backups`, private; rclone remote: `r2backup`.
- Bucket S3 endpoint: `https://0975bb8e042b737788a61583e2ec6cfc.r2.cloudflarestorage.com` (no bucket suffix in endpoint config).
- Host rclone config: `/root/.config/rclone/rclone.conf`, mode `0600`.
- rclone compatibility settings: `no_check_bucket = true` and `no_head = true` (used with bucket-scoped Cloudflare R2 token).
- Systemd executes `/opt/home-collector/backup-r2.sh`, not the repo's `backup-offdevice.sh` designed for a mounted drive.
- Script obtains an online SQLite snapshot **inside the container** using `/opt/ops/backup.py`, archives snapshot + `/etc/home-collector` configuration + release metadata, encrypts with the Mac's **public age recipient**, uploads via rclone, re-downloads the encrypted object and verifies **byte-for-byte** using `cmp`.
- The local script writes `offdevice_backup=verified` in the collector diagnostics only after the remote round trip passes.
- Backup naming: `home-collector-YYYYMMDDTHHMMSSZ.tar.age` (timestamp in UTC).
- First backup: `home-collector-20261022T140026Z.tar.age` (~953 KB), uploaded and independently downloaded/compared successfully.
- Restore proof: on 2026-11-04, that R2 object was downloaded read-only, matched byte-for-byte with the preserved test sample, decrypted on the Mac with `~/.config/home-collector/identity.txt`, and restored to a new SQLite file using `ops/backup.py restore`. `verify` and `PRAGMA integrity_check` passed; identity was `lenovo-home-server-01`, generation `1`, with **529 observations, 63 batches and 0 pending batches**. The collector was not started.
- Current R2 inventory on 2026-11-04: 15 collector archives were present in the bucket root; the newest was `home-collector-20261104T040030Z.tar.age` (183,515,064 bytes). At 09:00 UTC, the bucket contained 17 objects totaling 1,262,579,672 bytes (about 1.176 GiB), including two Home Assistant archives. Cloudflare lifecycle rules now delete `home-collector-` objects after 21 days and `homeassistant/` objects after 30 days, and abort incomplete multipart uploads after 7 days. Expiration may take up to 24 hours; no current collector archive was yet at the 21-day age.

**Important limitations:**

1. An encrypted database restore/decryption was tested from the 2026-10-22 recovery point. The latest 183 MB object was listed but not restored; a full new-host replacement/reconciliation was **not** rehearsed.
2. The lifecycle rules are deletion policies, not immutability; local Home Assistant archives are not pruned. The separate `investments-ingest` bucket has no retention rule pending a data-ownership decision.
3. The bucket-scoped R2 token currently allows object writes and deletes. Optional bucket locking / immutability is a future hardening item, **not** a deployment prerequisite.
4. The shared pre-upload budget guard is installed on the Lenovo and the root-only, read-only `r2ingest` remote successfully lists `investments-ingest`. The next scheduled collector backup will exercise the guard; no manual backup was triggered during installation.
5. The collector's local SQLite store retains delivered evidence. Monitor if storage grows materially before considering local pruning.
6. The **private** age key must be kept on the Mac plus a separate secure recovery copy; it must never be deployed to the Lenovo.

### Tapo history archive

The repository now contains a separate history archive path. It is distinct from
the full SQLite recovery snapshots above.

- `collector archive-export` streams only delivered batches into a deterministic
  gzip JSONL object. Each record contains the exact persisted batch body,
  SHA-256 metadata and delivery timestamps.
- `collector archive-verify` validates the compressed object, every batch body,
  collector identity and observation count.
- `ops/build_parquet.py` creates a Zstandard-compressed Parquet projection for
  local DuckDB queries. The `archive` optional dependency is not part of the
  production collector image.
- `ops/archive_parquet_retention.py` plans or applies a TTL to derived Parquet
  files through their manifest sidecars. It never deletes exact R2 archive
  objects.
- `ops/archive-r2.sh` uploads the object and manifest to the separate
  `home-collector-tapo-archive/v1` prefix, downloads both objects again, compares
  them byte-for-byte, registers the verified cutoff with the signed telemetry
  Worker and records local verification.
- `collector archive-prune` is the only delivered-row TTL operation. It requires
  the exact registered archive hash and cannot delete pending or quarantined
  batches.

The archive prefix must not inherit the short recovery-snapshot lifecycle rule.
The host wrapper is source-only until a tested GHCR collector release, host
installation, R2 round trip and restore drill are complete.

### Recovery cautions

A backup includes **sensitive configuration and credentials**. Decrypt only onto a trusted machine into a private (`0700`) directory, ideally extracting only `collector.sqlite3` when verifying. Do **not** publish the archive or any extracted secrets. For a true host replacement, keep the old collector stopped, verify the recovered database, follow the repository's **server-generation reconciliation** procedure before cloud egress, and never start two copies of the same persistent collector identity.

The recovery archive does not include the host's Compose file, systemd units,
host-only R2 wrapper or Docker image. Replacement-host preparation and the
generation-reconciliation gate are documented in the [home server recovery
baseline](../home-server-recovery.md). Preserve the enrolled identity and existing
server-side device/source assignments.

For offline SQLite integrity check on the Mac after extracting only the SQLite file:

```bash
python3 - <<'PY'
import sqlite3
from pathlib import Path
p = Path.home() / '.config/home-collector/restore-test/collector.sqlite3'
with sqlite3.connect(f'file:{p}?mode=ro', uri=True) as db:
    assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
    assert db.execute("SELECT value FROM collector_state WHERE key='collector_id'").fetchone()[0] == 'lenovo-home-server-01'
print('Restore verification OK')
PY
```

## Collector image releases: GHCR required

- Every agent must publish production collector images through the repository's `.github/workflows/tapo.yml` release workflow. Commit and push the source, create a unique `tapo-v*` release tag on that commit, and wait for the workflow's tests and linux/amd64 image publication to succeed.
- Deploy only `ghcr.io/gustav2811/tapo-collector@sha256:<published digest>`, using the digest recorded by the successful workflow. Pull that exact reference on the Lenovo before replacing the container. Record the source commit, workflow run, registry digest and previous release for rollback.
- Never deploy a local build, bare `sha256:` image ID, mutable tag or `latest`. Never transfer images with `docker save`/`docker load`, SCP, SSH streams or tar archives. Local builds are for testing only. A previous local-image deployment is historical state, not permission to repeat it.
- If GHCR publication, authentication or pulling fails, stop the deployment and report the blocker. Do not bypass GHCR. An exception requires an explicit user instruction authorizing that specific alternative.
- Preserve the existing collector identity, SQLite spool, secrets and source assignments. Follow the current backup/watchdog runbook, then verify container health, fresh durable observations and cloud acknowledgements after replacement; verify Sentry receipt when changing reporting.

## 9. Agent rules / future changes

1. **Inspect before changing.** The collector is already live. Distinguish repo source, host deployment, Cloudflare Worker and Supabase database mutations.
2. **Never reveal secrets.** Avoid printing `tapo_password`, `telemetry_hmac`, the actual R2 secret access key or the Mac's age private key. Nothing under `/etc/home-collector` or `/root/.config/rclone` belongs in git without sanitization.
3. **Preserve SQLite identity, outbox and dedup state.** Do not delete the database to fix a connection problem. Do not use a fresh `COLLECTOR_ID` to work around a restore error.
4. **GHCR releases are mandatory.** Follow the collector image release policy above. Publishing a GHCR image does not deploy to the Lenovo. A rollback may require schema compatibility and documented generation reconciliation.
5. **Preserve source boundaries.** The canonical Bianca switch was explicitly approved and applied; Tuya historical evidence stays intact. Do not infer that all Tapo devices are canonical, or that ISMRT should be replaced.
6. **Know the actual backup system.** Host `backup-r2.sh` overrides the earlier mounted-volume backup runbook. Do not silently revert the service to the old non-existent `backup-offdevice.sh`.
7. **Home-scale operations.** Network segmentation and elaborate enterprise observability were consciously deferred. Do not block normal progress on optional hardening.
8. **Outdated document cleanup.** Earlier `docs/tapo-delivery.md` and `apps/tapo-collector/README-operations.md` still describe pre-commissioning status. Treat this deployment record as current; update those older documents only when their content is next maintained.

## Read-only diagnostics (implementation 2026-10-23)

**Current status: deployed and accepted on 2026-10-23.** The owner enrolled cloud
tasks using a Reusable/Ephemeral auth key carrying `tag:codex-diagnostics` and
replaced the original single-IP source rule with that dedicated tag. The
endpoint remains `http://100.65.165.88:8766`; the destination IP remains
configuration, not permanent identity. The historical single-IP activation and
pending-test notes below are superseded by this status and the final acceptance
record at the end of this section. No keys are stored in the repository.


The collector can export a reduced atomic snapshot once per minute to
`/run/home-collector/diagnostics/status.json` (container `/diagnostics`), enabled
by `COLLECTOR_DIAGNOSTICS_DIRECTORY`. Export failures are contained in an
independent task; collection and uploading do not depend on the observer or
Tailscale. Tick, durable observation and cloud acknowledgement are distinct
nullable UTC timestamps. Unknown backup/time-sync state is preserved.

The host observer source and systemd/tmpfiles definitions live in
`apps/tapo-collector/ops/diagnostics.py` and `home-collector-diagnostics.*`.
Install the script root-owned at `/usr/local/lib/home-collector/diagnostics.py`.
Create a system user/group `home-collector-diagnostics` with no login, home,
Docker membership, or collector group membership. Install the unit and tmpfiles
configuration into `/etc/systemd/system/` and `/etc/tmpfiles.d/` respectively.
The snapshot directory is UID 10001, observer group, mode **2750**; atomic files
are **0640**. The observer cannot write there. Boot tmpfiles setup precedes
Docker; it must run before the first Compose deployment mounts this directory.

The observer binds `127.0.0.1:8765` only. `/healthz` describes HTTP liveness;
`/v1/status` validates the full allowlist, caps reads/responses at 16 KiB, marks
snapshots older than 180 seconds stale and rejects future skew over 30 seconds.
Missing/corrupt/unsupported snapshots produce fixed 503 errors. Other routes
return 404, non-GET methods 405. There are no logs, commands or file routes.
The systemd sandbox hides spool/config/Docker paths and makes the filesystem
read-only. The collector has only the new snapshot bind mount; no published port
or Docker socket is introduced.

**Tailnet rollout gate:** `codex-environment` was verified as `100.86.93.50`;
server address is currently `100.65.165.88`. Before enabling Serve, inspect the
current tailnet policy and allow only that device to the chosen diagnostics
port. Existing broad grants must not accidentally include this port. Preserve
owner SSH/Cockpit management. Tailscale 1.104.2 supports
`tailscale serve --bg --http=<port> http://127.0.0.1:8765`; no Funnel. Port and
numeric-IP proxy URL remain **unverified until tested from the authorized
Codex environment**. Do not claim rollout completion from a localhost test.

Verify missing/malformed/stale responses using an isolated test snapshot, never
editing the collector spool. As the observer user and within its sandbox,
verify denial of config/spool/Docker reads and snapshot writes. Stop the
observer and compare durable observation and cloud ACK timestamps across a
collection cycle. Reboot and separately verify tmpfiles modes, snapshot
freshness, observer readiness and tailnet numeric-IP access. An offline Codex
device prevents end-to-end proxy acceptance. A second unauthorized device is
needed for the negative access test.

Rollback: disable only the diagnostics Serve port, stop/disable
`home-collector-diagnostics.service`, restore the saved Compose/release pair if
rolling back the collector, and start the previous GHCR digest. Keep identity,
SQLite, pending/quarantined batches, secrets and existing host timers. Do not
reset all Serve configuration or change the host management policy.

### Diagnostics deployment record

- Source: `0a6f980` (feature branch `feature/collector-read-only-diagnostics`).
- Release tag: `tapo-v0.1.0-diagnostics-20261023-2`.
- Successful tests and GHCR publication: [run 39909482057](https://github.com/gustav2811/personal-finance/actions/runs/39909482057).
- Deployed image: `ghcr.io/gustav2811/tapo-collector@sha256:9f1a665d1245d71058c1a96978375285addd55876b3fbf6d9b657df806e83dd7`.
- Previous image: `ghcr.io/gustav2811/tapo-collector@sha256:60a889ea126ae4e766b3dac3ec7d034e37cddae3eec2dd180f1a869fc10afebd`.
- Root-only rollback files: `/opt/home-collector/{compose.yaml,release.env}.before-diagnostics-20261023`.
- Pre-deployment R2 backup service: `Result=success`, `ExecMainStatus=0`.
- Snapshot ownership verified: directory `2750 10001:982`, file `0640 10001:982`;
  observer `home-collector-diagnostics` UID 999/GID 982 with no supplementary groups.
- Live loopback status returned 660 bytes, current, synchronized clock, verified
  backup, zero pending/quarantined batches. Response reviewed: allowlisted fields
  only; no device identifiers, addresses, errors, credentials, or logs.
- Observer account was denied reads of SQLite/config/Docker socket and writes
  to the snapshot directory. Collector is healthy with zero published ports.
- Tailscale Serve and endpoint ACL are **not enabled**; numeric-IP proxy access
  and unauthorized-device rejection remain acceptance gates.

A candidate policy matching the owner's default-only policy screenshots is in
`apps/tapo-collector/ops/tailscale-diagnostics-policy.example.json`. It reserves
port **8766** from the existing broad grant, grants only Codex's exact device
IP to server TCP 8766, preserves the default SSH check rule, and adds accept/deny
tests for Codex and the owner's iPhone. This is **prepared, not applied**. Review
against the complete live policy before replacing it. Existing broad access on
other ports is retained; this feature does not turn the whole tailnet into a
least-privilege administration network. Candidate private exposure command after
policy verification: `sudo -n tailscale serve --bg --http=8766 http://127.0.0.1:8765`.
Candidate environment URL: `http://100.65.165.88:8766/v1/status` (unverified).

Additional live acceptance:

- With the observer stopped, durable observations advanced from `06:08:33Z`
  to `06:09:45Z`, and cloud ACK from `06:08:34Z` to `06:09:49Z`, with pending
  batches remaining zero. HTTP service failure did not stop collection/uploads.
- Reboot at `2026-10-23 08:10:54 SAST`: Docker, Tailscale and the observer started
  without login. A new current snapshot appeared at `06:11:11Z`; setgid runtime
  directory ownership survived boot recreation. Fresh post-boot device/cloud
  progress is checked separately from this initial HTTP readiness.
- Post-boot device/cloud recovery confirmed: observation `06:11:21Z`, cloud ACK
  `06:11:22Z`, with current snapshot `06:12:11Z`, zero pending/quarantined batches.
- Tailscale visual validator requires a positive lower port bound: use `1-8765`
  and `8767-65535` (port zero is not a valid grant range endpoint).

### Private endpoint activation

The owner applied the corrected visual policy: the broad grant permits ports
`1-8765` and `8767-65535`, with a separate exact-device grant
`100.86.93.50 → 100.65.165.88 tcp:8766`. Lenovo's live compiled packet filter
was inspected and confirmed this exact source/destination/protocol restriction
on 8766; the general rule excludes that port for both address families.

**Numeric-IP compatibility:** Tailscale 1.104.2's `--http=8766` proxy answered
404 for a numeric-IP Host header while accepting its tailnet hostname. The live
configuration therefore uses Tailscale Serve's private TCP forwarding to the
loopback HTTP service:

```bash
sudo -n tailscale serve --bg --tcp=8766 tcp://127.0.0.1:8765
# Undo only this endpoint:
sudo -n tailscale serve --tcp=8766 off
```

This forwards only the existing read-only HTTP listener. It adds no SSH,
Docker, arbitrary upstream selection, public listener or Funnel. The caller
continues to use HTTP through its inherited proxy, with no TLS/proxy verification
change and no application token. The listener was verified bound exclusively
to the server's IPv4/IPv6 Tailscale addresses on port 8766; the observer itself
remains at 127.0.0.1:8765. An ordinary Mac-to-LAN-IP connection on 8766 failed.

Actual numeric-IP paths, verified **from Lenovo itself**:

- `http://100.65.165.88:8766/healthz` → 200
- `http://100.65.165.88:8766/v1/status` → 200 current snapshot
- POST status → 405; unknown path → 404

Self-originated requests do not prove external tailnet authorization. The Codex
device was offline during activation, so proxy-origin acceptance and a live
unauthorized-iPhone rejection remain pending. Do not claim those tests passed
from the compiled-policy inspection alone.

Final Serve persistence reboot: host booted at `2026-10-23 08:16:28 SAST`.
Docker, Tailscale and diagnostics were active without login; Serve's 8766 TCP
forward survived, and the numeric-IP health route returned 200 with a fresh
snapshot generated at `06:16:39Z`. Earlier reboot verification separately proved
post-boot device observations and cloud acknowledgements. External proxy and
unauthorized-device tests remain pending owner follow-up.

### Final external acceptance (owner-reported, 2026-10-23 SAST)

Cloud requests used the inherited HTTP proxy with bypass disabled. The endpoint
uses HTTP over the private Tailscale path; no TLS or proxy verification was
disabled. At 09:07:31–09:07:34, health and status returned 200. Status was 662 B,
schema 1, current, generated at 09:06:40. Unknown-path GET returned 404 (21 B) at
09:07:45–09:07:47; empty-body POST status returned 405 (30 B) at 09:07:47.
The second status at 09:09:20 was current, generated at 09:08:40.

Tick and durable observation advanced from 09:06:27 to 09:08:34; cloud ACK
advanced from 09:06:29 to 09:08:37. Both snapshots had zero pending and
quarantined batches. All bodies were under 16 KiB. The health response carried
`Cache-Control: no-store`; the cloud report did not separately transcribe that
header for each status/error response (the local contract checks cover it).
No CORS or server-version header was observed; the intermediary sent
`Server: envoy` without a version. The response scan found no credentials,
device identities/addresses, raw logs or exception text. The cloud observer
could not independently attribute the JSON 404/405 bodies to Envoy versus the
backend; the matching backend behavior was independently verified on Lenovo.

The owner then tested the exact health URL in Safari with iPhone Tailscale
connected and reported a long wait followed by failure to open the page.
Authorized cloud access and unauthorized iPhone denial therefore both passed.

Deployment reconciliation before merge: live observer script, systemd service
and tmpfiles config SHA-256 hashes match repository files. The running image
matches the successful GHCR release recorded above, with fresh cloud ACK and
zero backlog. Runtime files have not changed since that release; the remaining
commits update tests, policy examples and operational evidence. No further
production deployment or restart is needed for this feature.

### Release record: first home-server repo release (2026-11-27)

- Source: `f01c62837da533f00bf940a6fabb3cf4f4908e4b`, tag `tapo-v0.2.2-home-server-repo`, workflow run `46035904957` (`gustav2811/home-server`).
- Deployed digest: `ghcr.io/gustav2811/tapo-collector@sha256:2d6c2e6736a6085741c2536c78e50206892400cb8960d256a89ed4b076d936b9`, pulled on the Lenovo by exact digest and applied through `release.env` (17:04 UTC). Reached over Tailscale because the LAN route was unavailable.
- Previous release (rollback): `home-collector-local:0.2.1-session-refresh-bd82af8`, a local-image historical deployment. Saved as `/opt/home-collector/release-before-ghcr-home-server-20261127.env`.
- Pre-deploy: manual `home-collector-backup.service` run, encrypted R2 archive `home-collector-20261127T170254Z.tar.gz.age` byte-verified.
- Verified after replacement: container healthy; durable observation 17:04:22Z; cloud acknowledgement 17:04:24Z; pending batches 0; time sync synchronized; off-device backup verified; collector generation 1; watchdog and backup timers active.

### Release record: session contention tolerance (2026-11-28)

- Why: Home Assistant's TP-Link integration polls the same P110 and both L530s. Each client's login drops the other's session, so about once an hour a request failed with `Decryption error` after the one refresh-and-retry, a tick was skipped and `device_identity` reached Sentry (issue `PERSONAL-FINANCE-CLOUDFLARE-S`, 208 events since 2026-11-16). Now a second `Decryption error` waits 1.5 s, logs in again and retries once more, and `device_identity` is reported only after 3 consecutive failing ticks for a device.
- Source: `0a3c64a7bbba212c408ea42ad7c0b6c93584736c`, tag `tapo-v0.2.3-session-contention`, workflow run `46119889892` (`gustav2811/home-server`).
- Deployed digest: `ghcr.io/gustav2811/tapo-collector@sha256:a767a998498f209fda1dbcaf84db5fcfc6c34655e90e26bc187256f395c81679`, pulled on the Lenovo by exact digest and applied through `release.env` (07:11 UTC).
- Previous release (rollback): `ghcr.io/gustav2811/tapo-collector@sha256:2d6c2e6736a6085741c2536c78e50206892400cb8960d256a89ed4b076d936b9` (`tapo-v0.2.2-home-server-repo`). Saved as `/opt/home-collector/release-2026-11-28-before-session-contention.env`.
- Pre-deploy: backlog 0 pending and 0 quarantined; manual `home-collector-backup.service` run, encrypted R2 archive `home-collector-20261128T071007Z.tar.gz.age` byte-verified.
- Verified after replacement: container healthy; durable observations and cloud acknowledgements advancing every minute (07:12:37Z to 07:14:39Z, ack about 2 s later); pending 0; time sync synchronized; off-device backup verified; collector generation 1; watchdog and backup timers active; `home-server-health` not failed.
