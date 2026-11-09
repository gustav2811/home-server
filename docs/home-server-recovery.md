# Home server backup and recovery baseline

**Audit date: 2026-11-04.** This runbook records the deployed Home Assistant and
Tapo collector backup paths and the restore checks performed for A1. The deployed
collector description in [Home Collector README](home-collector/README.md) remains
authoritative for its identity, source assignments and operating boundaries.
The sanitized host configuration captured for E1 is in
[Home server infrastructure baseline](../ops/home-server/README.md).

## Audit findings

| | Home Assistant | Tapo collector |
|---|---|---|
| Source data | `/opt/homeassistant/config`, including `.storage` and Recorder SQLite | Online SQLite snapshot of `/var/lib/home-collector/collector.sqlite3`, `/etc/home-collector`, and `release.env` |
| Consistency | The live container is stopped briefly while config and SQLite are archived, then restarted and checked at the local API | `ops/backup.py` uses SQLite's online backup API, integrity-checks the snapshot, and preserves persistent identity, pending batches and query revisions |
| Encryption and destination | `tar.gz` encrypted to the age public recipient; private R2 bucket prefix `homeassistant/` | `tar` encrypted to the same age public recipient; private R2 bucket root |
| Schedule | Daily at 06:15 SAST, persistent systemd timer, up to 3 minutes randomized delay | Daily at 06:00 SAST, persistent systemd timer, up to 5 minutes randomized delay |
| Verification in the live job | R2 object is downloaded and compared byte-for-byte with the local ciphertext | R2 object is downloaded and compared byte-for-byte; only then does the job set `offdevice_backup=verified` |
| Retention | No local pruning; R2 expires `homeassistant/` objects after 30 days | R2 expires `home-collector-` objects after 21 days; the deployed wrapper does not invoke the old mounted-drive retention flow |

The jobs do not back up a whole host. Home Assistant's archive does not include
Docker, its service definition, host network/access configuration or its image.
The collector archive includes its configuration and release environment, but not
the Compose file, host-only backup wrapper, systemd units, OS, Docker image, or
root's R2 credentials. Its Supabase enrollment and canonical source assignments
remain server-side and are not backed up in the SQLite spool.

At the audit, both timers were enabled and active. Both services had `Result=success`
and exit status 0 on 2026-11-04. The latest collector object was
`home-collector-20261104T040030Z.tar.age` (183,515,064 bytes); the latest Home
Assistant object was `homeassistant-20261104T041559Z.tar.gz.age`
(28,564,336 bytes). Object-lock status was not independently checked. The
collector README documents the R2 token as allowing writes and deletes; its live
permissions were not inspected because the credential must remain private.

## Cloudflare usage and safeguards (A2)

At 09:00 UTC on 2026-11-04, R2 Analytics reported 1,262,579,672 bytes across 17
objects in `home-collector-backups` and 33,711,923 bytes across 421 objects in
`investments-ingest` (1,296,291,595 bytes total). The R2 month-to-date totals were
4,942 Class A and 4,974 Class B operations. The same audit observed 82,662
Workers requests over 30 days across four scripts, 159,259 D1 rows read, 645
rows written and a largest D1 database size of 233,472 bytes. These observations
were below current Free-plan limits. The Wrangler OAuth grant did not include
Billing Read at the time of the usage snapshot. A later account-scoped
Billing Read query returned one monthly `R2 Paid` subscription
(`state=Paid`, `intent=PAYGO`, `price=0`); its zero subscription price does not
cap usage-based charges. No other subscriptions were returned. Current object
bytes are not the billable monthly R2 storage average; other product
entitlements and current billable charges remain unverified.

On 2026-11-04, the Cloudflare lifecycle policy was configured to expire
`home-collector-` objects after 21 days, `homeassistant/` objects after 30 days,
and abort incomplete multipart uploads after 7 days. The separate
`investments-ingest` bucket has no deletion policy pending a data ownership and
retention decision. Cloudflare may take up to 24 hours to expire matching
objects; the oldest collector archive was about 13 days old when the rule was
applied.

The shared pre-upload check is installed for both Lenovo backup jobs. It
accounts for both configured buckets plus the next archive, warns at 5 GB,
blocks at a projected 7 GB, fails closed when usage is unreadable, and records a
blocked collector backup as failed. The new root-only, read-only `r2ingest`
remote successfully listed 421 `investments-ingest` objects totaling
33,680,547 bytes. Both backup timers remain active; the collector is healthy
with a fresh observation and cloud acknowledgement and zero pending batches.
Threshold events are routed to the local journal and existing Sentry email rule,
but the guard has not been exercised by a real backup run since installation.
The mocked regression check at `ops/home-server/tests/test-r2-budget.sh` passes
the normal, warning, and blocked upload paths, verifies the collector diagnostic in a
temporary SQLite database, and captures the event at a mocked Sentry SDK. It
does not verify real email delivery. The guard checks the two configured bucket
roots on Lenovo backup attempts; it does not
enumerate other R2 buckets or account writers and is not a continuous
account-wide monitor. The owner reports adding a Cloudflare budget alert; its
threshold and recipients have not been independently verified. The account
scoped Billing Read token was created in the dashboard; its Terraform block was
a configuration example, not evidence of a Terraform workspace. Cloudflare
budget alerts are informational, not spending caps.

The 21-day and 30-day lifecycle settings are age-based expiration windows, not
guarantees of 21 or 30 successful daily recovery points. If scheduled backups
miss several days, the lifecycle rules still expire objects when they reach
their configured age.

## Restore checks performed

### Home Assistant

The latest R2 object was streamed to a mode-0700 scratch directory on the Mac; the
private age identity was used only there. On Home Assistant Core 2026.10.4:

- Age decryption and extraction of the config archive succeeded.
- The Recorder database passed SQLite `PRAGMA integrity_check` (`ok`).
- `check_config` passed against the restored config.
- A disposable restored instance reached its loopback API while attached to
  `--network none`, with no published ports. It was stopped and removed.

No live Home Assistant service or configuration was changed. This verifies the
latest archive can be decrypted and the application can start from its config in
an isolated environment. It does not rehearse replacement-host provisioning.

### Tapo collector

The 2026-10-22 R2 archive was downloaded read-only and matched byte-for-byte with
the already preserved restore sample. It decrypted on the Mac. The documented
`ops/backup.py restore` command created a new SQLite file, and `verify` passed.
The restored file had integrity `ok`, collector identity
`lenovo-home-server-01`, generation `1`, 529 observations, 63 batches and zero
pending batches. No collector was started and no telemetry was published.

This verifies decryption and SQLite restore for that R2 recovery point. It does not
exercise the latest 183 MB archive, a running collector, or server-generation
reconciliation on a replacement host. The latest object was confirmed present by
the read-only R2 listing.

## Replacement-host recovery procedure

This is a controlled procedure, not permission to cut over a live service. Keep the
old Lenovo's collector stopped and isolated before a replacement can use the same
collector identity. Never start two collectors with the same persistent identity.

1. **Prepare the host without collector egress.** Install a supported Ubuntu host,
   Docker Compose and the approved private administration path. Recreate the
   directory ownership and service definitions from the reviewed, sanitized
   [infrastructure baseline](../ops/home-server/README.md).
   Provision R2 read credentials and other host secrets from the owner's secure
   credential source; these are not in either application archive.
2. **Retrieve and decrypt on the trusted Mac.** Check the R2 listing and select the
   newest successful object under the collector root or `homeassistant/` prefix.
   Use a private scratch directory and the age identity kept off the server. Never
   print or commit extracted config or secrets. Preserve the encrypted source
   object and do not rotate or delete backups during recovery.
3. **Restore Home Assistant independently.** Extract `config/` into a new,
   private staging directory. Check the Recorder database read-only and run
   `check_config` with the matching Core version. Start a disposable instance with
   `--network none` and no published ports first. Only after it passes should the
   config be installed at `/opt/homeassistant/config` and the reviewed Home
   Assistant service started with the intended private access boundary.
4. **Restore the collector offline.** Extract `collector.sqlite3`, the archived
   `/etc/home-collector` config and `release.env` into private staging. Verify the
   SQLite file and create a separate restored database with
   `apps/tapo-collector/ops/backup.py restore`. Compare collector identity,
   generation, pending-batch hashes and query revisions with the evidence retained
   for the old host. Do not replace a live database.
5. **Reconcile generation before egress.** Preserve the enrolled collector ID and
   existing Supabase device/source assignments. For a restored older snapshot,
   obtain the server reconciliation receipt from the authorized cloud operator.
   With collection still stopped and container network disabled, follow the
   procedure in [collector README](../apps/tapo-collector/README.md):

   ```sh
   docker compose --env-file release.env run --rm --no-deps --network none \
     collector reconcile-generation --expected-old 1 --new 2 \
     --server-receipt /etc/home-collector/reconcile.json
   ```

   Use the actual prior and server-approved new generation. The command seals
   unbatched old evidence before advancing the generation. Retain the receipt and
   review/export evidence before proceeding. Do not invent a receipt or change
   device enrollment/source assignments to get past a restore error.
6. **Reconnect once.** Install the verified database at
   `/var/lib/home-collector/collector.sqlite3`, verify ownership and permissions,
   then start one collector using the digest-pinned image and reviewed Compose
   config. Check `collector status --json`, fresh durable observations, the cloud
   acknowledgement, generation, pending and quarantined batches, and the existing
   source assignments. Record the restore point, measured RPO and recovery time.

If the old host cannot be confirmed stopped, keep the replacement collector
offline and resolve that ambiguity before any cloud upload.

## Remaining risks and minimal improvements

Ordered by recovery impact:

1. **High — recovery depends on off-host credentials and key custody.** The age
   private identity is documented on the Mac, while R2 credentials are root-only
   on the Lenovo; neither is in the application archives. On 2026-11-09 the owner
   confirmed a separate copy of the age identity is stored in Bitwarden; its
   retrieval was not independently tested. Document how to provision
   replacement-host R2 access.
2. **High — a full collector replacement has not been rehearsed.** Generation
   reconciliation requires a server-issued receipt and coordinated old-host
   shutdown. No replacement-host exercise has verified this end-to-end. Rehearse
   it with a disposable host and a non-production enrollment before relying on it.
3. **High — the R2 bucket is the only verified off-site destination.** The
   collector backup token is documented as allowing writes and deletes; live
   permissions and object-lock status were not inspected. A credential compromise
   or bucket loss could remove all recovery points. Restrict upload credentials to
   the minimum needed and add an independently controlled immutable copy or
   equivalent protection.
4. **Medium — R2 safeguard execution needs scheduled-run verification.**
   Backup-prefix retention and the host pre-upload guard are configured. Mocked
   regression checks pass, but a real scheduled backup and Sentry email receipt
   remain unverified. The owner reports adding a provider budget alert; its
   threshold and recipients have not been independently verified, and actual
   charges remain unchecked.
5. **Medium — replacement-host recovery is not rehearsed.** The sanitized
   Compose, systemd, firewall, routing and host-script baseline is now in Git, but
   it has not been applied to a replacement host. The live collector backup
   wrapper is captured separately from the older app-level mounted-drive backup
   flow; never install that older script in place of the live R2 wrapper.
6. **Medium — backup success is not a restore alert.** Collector status records a
   backup as healthy for up to 24 hours, while Home Assistant relies on systemd
   status and logs. No external missed-backup alert was verified.

Minimal next steps are to review actual billable usage and the reported budget
alert's threshold and recipients, observe a scheduled backup through the
deployed guard, verify separate age-key custody,
rehearse collector generation reconciliation on a disposable non-production
host, and add a periodic restore exercise.
