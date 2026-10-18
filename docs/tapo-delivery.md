# Tapo V1 delivery

Implementation follows the Tapo consumption and home collector PRDs. Tuya remains
the Bianca authority, and ISMRT remains whole-home and charge authority. No production
Tapo assignment or physical transfer has been enabled.

## Stack

The five changes are ordered:

1. [Local collector — PR 65](https://github.com/gustav2811/personal-finance/pull/65).
2. [Supabase ingestion — PR 66](https://github.com/gustav2811/personal-finance/pull/66).
3. [Telemetry Worker — PR 67](https://github.com/gustav2811/personal-finance/pull/67).
4. [Dashboard — PR 68](https://github.com/gustav2811/personal-finance/pull/68).
5. [Linux packaging and CI — PR 69](https://github.com/gustav2811/personal-finance/pull/69).
Each PR targets its predecessor. Merge in order, then retarget as GitHub requires.
No Lenovo setup or Windows replacement is performed by this delivery.

The published Linux amd64 shadow image is pinned in
[`apps/tapo-collector/releases/mac-shadow-0.1.0.json`](../apps/tapo-collector/releases/mac-shadow-0.1.0.json).
Its CI build publishes an image; it does not deploy it to the Lenovo.

## Mac evidence

On 18 October 2026 the actual read-only collector polled all three physical devices,
persisted native observations and history in SQLite, signed exact batch bytes and
received a committed acknowledgement from the deployed Cloudflare shadow receiver.
The first batch contained 55 observations across all three enrolled devices. Replaying
that identity/hash returned the same acknowledgement and left one committed batch.
No device setters were invoked. A separate fault-injected upload failure preserved another real-device batch with the exact hash; reconnecting drained it successfully. An authenticated member-role live query returned all three physical Tapo device rows, one collector health row, 108 canonical Tuya days and zero canonical Tapo days.

The baseline and post-ingestion figures match: Tuya has 108 energy readings totaling
133.901 kWh; ISMRT has 173 energy readings totaling 2,031,685 Wh. There are zero enabled
Tapo canonical assignments. Existing unowned Bianca history was explicitly enrolled
into the household already owning the ISMRT devices before member canonical reads
were enabled; values and identities were preserved.

The Mac acceptance endpoint is a separate explicitly enabled shadow environment.
The default receiver remains disabled with no public route. Its keys are scoped to
the enrolled collector; service and upload credentials remain outside Git. A real
Cloudflare 1010 denial exposed Python's default urllib user agent; the collector now
sends an explicit application user agent. The original quarantined bytes were
released through the guarded operator command and replayed without a new identity.

## Verification and limits

- Collector tests include immutable outbox replay, revisions, SAST interval handling,
  generation recovery and bounded health snapshots.
- An accelerated 72-hour collection model persists plug samples every minute and
  both bulbs every five minutes, restarts SQLite and drains exact pending batches.
  This is fault simulation, not an elapsed 72-hour physical outage.
- Forty-four top-level Tapo assertions in the disposable PostgreSQL suite cover atomic replay/hash conflicts, rollback,
  cross-household enrollment, member/nonmember reads, canonical source selection,
  complete hourly aggregation, missing periods, zero, partial cutover and restore.
- A redacted actual-device fixture is signed by the Python collector module and
  accepted by the Worker parser. Worker tests also cover malformed signatures,
  schema, timestamp, body bounds and database failure.
- Dashboard tests, typechecking and production build pass. Device telemetry and
  collector/transport/backup health are separate from authoritative charts.
- The Linux amd64 image builds and runs as UID 10001 with a read-only root and
  dropped capabilities. SQLite online backup/restore and retention tests pass.

Actual Tapo-app comparison, full midnight rollover, meter accuracy, physical mains/
Wi-Fi outage, and device history retention still require qualification. They do not
enable canonical authority. The Lenovo still needs installation, private management,
headless cold boot, lid/thermal/battery tests, actual encrypted off-device restore,
72-hour WAN qualification and the seven-day unattended soak described in the PRDs.
The backup destination and unattended encryption policy remain commissioning inputs.

## Operator prerequisites

Apply both additive migrations before deploying the receiver/dashboard. Register
physical device rows with explicit household ownership and an evidence-backed
`active_from`; call the service-only `provision_tapo_collector_device_v1` for each
collector/device/target binding. No household, target or canonical flag comes from
a telemetry request. Audit existing Tuya ownership explicitly; never assign an
unowned legacy device to an arbitrary household.

For restore, stop polling, verify/decrypt the actual backup and reconcile server
generation with the service-only `reconcile_tapo_collector_generation_v1` from a
trusted cloud administrator session. Save its receipt privately, then use the
collector's guarded local reconciliation command. Old immutable batches replay
archive-only and cannot overwrite current readings; qualified history re-collection
repairs gaps. Never put a Supabase service credential on the home collector.

Follow [Linux operations](../apps/tapo-collector/README-operations.md) for pinned
images, backups, watchdog, maintenance, update and rollback. No image publication
or CI run deploys anything to the Lenovo or changes source authority.
