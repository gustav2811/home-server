# Tapo collector

`collector run --config /etc/home-collector/config.json` owns one SQLite spool and performs read-only P110/L530 polling. The JSON format is documented by `config.example.json`; use provider IDs from server enrollment and stable reserved LAN addresses. Secret fields are file paths, never inline values.

P110 current power is collected every minute, its provisional counter every five minutes, hourly history every fifteen minutes, daily history after 00:10 SAST, and rechecked at 08:00 SAST. L530 state and provider usage are read every five minutes. `collector status --json` and `collector healthcheck` work without WAN access.

Uploads run in their own single-worker loop, independent of device polling. Each
pass sends at most `upload_batch_limit` due batches (default 10), then waits
`upload_interval_seconds` (default 2). Retries keep their persisted exponential
backoff. On Linux, a root-owned host time-sync monitor may atomically write
`/var/lib/home-collector/time-sync-status.json` with `status` (`synchronized` or
`unsynchronized`) and an ISO `checked_at` timestamp. The collector reports that
value only while it is at most three minutes old; absent, malformed or stale
status remains `unknown`. Development environments may omit the file.

After restoring an old spool, obtain the server reconciliation receipt, review/export retained pending evidence, then run `collector reconcile-generation --expected-old 1 --new 2 --server-receipt /etc/home-collector/reconcile.json`. The command validates SQLite, seals any unbatched old evidence into immutable generation-1 batches, and advances collection to generation 2. Old pending bytes remain uploadable for cloud archive/audit acknowledgement only; they cannot update authoritative readings. Recollect qualified device history to repair any gap.

Delivery health includes both `pending_batches` and `quarantined_batches`. Zero
pending batches does not prove delivery: rejected uploads remain quarantined
until an operator investigates and uses the guarded retry method. The quarantine
count is also sent in health snapshots for Sources → Telemetry. Old snapshots
can lag the local status, especially while uploads are being rejected. Deploy
a receiver that accepts the optional counter before upgrading the collector.
