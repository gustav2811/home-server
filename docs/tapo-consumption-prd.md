# Tapo household consumption integration

Implementation: V1 code and Mac shadow verification are delivered in the five-PR stack. Production authority remains disabled; Lenovo commissioning and unattended qualification remain separate. See [delivery and acceptance evidence](tapo-delivery.md).

Status: revised lean V1 design implemented and verified in Mac shadow; LAN/API checks for the P110 and both L530s passed. App/rollover, offline and Lenovo qualification remain before any authority cutover. Lenovo Linux replacement approved separately.
Date: 17 October 2026. Timezone: `Africa/Johannesburg`.
Scope: integration, calculation, infrastructure, migration, and dashboard read requirements. This document does not deploy or implement the integration.

## 1. Outcome and decisions

Replace the unreliable BNETA/Tuya measurement of the Lelit Bianca with a Tapo P110. Add two independently identifiable L530 bulbs to household consumption reporting. Preserve historical espresso consumption, show data freshness and gaps, and retain evidence for recalculation within a defined 90-day window; older daily results retain provenance but cannot be recomputed from expired samples.

The selected architecture is a dedicated, always-on home collector using the tested Tapo Python adapter (pin `tapo` 0.11.1 after the remaining data qualification), outbound HTTPS to a small Cloudflare telemetry Worker, and one synchronous transactional Supabase commit per batch. SQLite is the delivery outbox; V1 has no additional cloud queue/outbox or R2-first acceptance. Supabase remains the backend and the dashboard remains a household-member client.

The dedicated home host will reuse the user's unused Lenovo laptop (approximately 2020, Intel i7, 8 GB RAM, 500 GB SSD), subject to qualification. The separate [home collector PRD](home-collector-prd.md) owns its headless OS, remote management, power and recovery design. The owner approved replacing Windows with the Linux host plan on 17 October 2026; use a persistent SQLite container volume. The Windows-service alternative is outside the selected V1 scope. Disable sleep and verify unattended restart. New host hardware is not a rollout prerequisite, but suitable power, networking and backup remain commissioning requirements. The local host is necessary infrastructure beyond Cloudflare.

The P110 is now API-qualified for state, current power, usage counters, daily energy history and five-minute power history. Use its Wh energy readings as plug-metered data, pending commissioning comparison against the Tapo app and electrical setup. Both household L530s return provider-reported energy through `get_device_usage`; treat those as device-reported, not independently metered truth. Keep their simple runtime/state estimate only as fallback if app/rollover checks fail. Missing data remains unknown.

Dashboard device control is a future phase. V1 has no device mutation endpoints, automation, or MCP server. The collector never calls `on`, `off`, reset, reboot, schedule, or lighting setters while collecting.

## 2. Evidence and current-system fit

Repository inspection establishes:

- `src/tuya/day.ts` currently writes closed-day `energy` in kWh, target `lelit-bianca`, quality `measured`, with deterministic day identity. Raw Tuya logs and a final `_SUCCESS` marker are stored in R2.
- `wrangler.consumer.toml` already binds `investments-ingest`, `investments-jobs`, and its DLQ. Jobs run serially with five retries. The 07:00 UTC cron plans utility work; the 10:00 UTC cron checks health. External/internal request budgets are 45/900 in `src/jobs/budget.ts`.
- The consumer's HTTP handler is queue-only. The bank email ingress and classifier are separate. Neither is the place to add Tapo HTTP uploads.
- `consumption.devices` identifies physical devices by `(source, external_id)`; readings use `(source, source_record_id, metric)` and a separate `measurement_target`. Existing quality values include `measured`, `estimated`, `inferred`, and `corrected`.
- Dashboard `domain/consumption/model.ts` currently sums all energy rows for each target/date and defaults absent series values to zero. It requires a canonical selection step and nullable gaps before hourly and daily Tapo rows can coexist safely.
- Existing household ownership triggers and membership authorization must be reused. Device registration must supply ownership; a service key does not make client-supplied household IDs trustworthy.
- `.github/workflows/deploy.yml` verifies code, applies migrations, provisions queues, and deploys Workers. The queue provisioning script currently reads two Wrangler files; lean Tapo V1 adds no queues. Extend verification/migration/receiver deployment paths explicitly.

These are local code findings, not a live production configuration audit. `docs/consumption-model.md` contains historical claims about missing BNETA ingest and policies that are superseded by code/migrations; implementation must use the current migrations and runtime as authority.

External references, checked during design:

| Reference | Design implication |
| --- | --- |
| [Tapo project](https://github.com/mihai-dinculescu/tapo) | Unofficial Rust library with Python bindings; authenticates using Tapo credentials and device IP. It is a LAN client, not a hosted cloud telemetry API. |
| [Capability matrix](https://github.com/mihai-dinculescu/tapo/blob/main/SUPPORTED_DEVICES.md) | Current matrix lists `get_device_usage` for L530 and P110; P110 also has interval energy/power-history methods. |
| [P110 example](https://github.com/mihai-dinculescu/tapo/blob/main/tapo-py/examples/tapo_p110.py) | Confirms the supported calls and interval constraints. The tested daily query returned the whole quarter, including future zero placeholders; filter future buckets by the local as-of time. |
| [Energy result](https://github.com/mihai-dinculescu/tapo/blob/main/tapo/src/responses/energy_data_result.rs), [usage result](https://github.com/mihai-dinculescu/tapo/blob/main/tapo/src/responses/energy_usage_result.rs), [current power](https://github.com/mihai-dinculescu/tapo/blob/main/tapo/src/responses/current_power_result.rs), [power history](https://github.com/mihai-dinculescu/tapo/blob/main/tapo/src/responses/power_data_result.rs) | `get_energy_usage` today/month energy is Wh and current power is mW; `get_current_power` and `get_power_data` are W; energy interval entries are Wh; power-history gaps are nullable. Normalize by method and retain native fields. |
| [Energy-monitoring usage result](https://github.com/mihai-dinculescu/tapo/blob/main/tapo/src/responses/device_usage_energy_monitoring_result.rs) | Typed `get_device_usage` includes runtime in minutes and `power_usage` plus `saved_power` in Wh. Exclude `saved_power` from household consumption. |
| [L530E report, python-kasa #1701](https://github.com/python-kasa/python-kasa/issues/1701) | A user reports `power_usage` from specific L530 hardware/firmware. The two household bulbs are now verified compatible with the selected library; independent physical metering is still unproven. |
| Owner's device-info screenshot (17 October 2026) and LAN probe | Both devices are Tapo L530, hardware 3.0, firmware `1.4.4 Build 260716 Rel.091150`, region/timezone `Africa/Johannesburg` (`time_diff=120`). API nicknames are L530.1 at `.165` and L530.2 at `.19`. |
| [Energy request implementation](https://github.com/mihai-dinculescu/tapo/blob/main/tapo/src/requests/get_energy_data.rs) | Library uses host local timezone for request construction. Set collector `TZ=Africa/Johannesburg` and test midnight mapping. |
| [Workers limits](https://developers.cloudflare.com/workers/platform/limits/), [Queues limits](https://developers.cloudflare.com/queues/platform/limits/) | Bound invocation work and messages; do not execute native Python extensions in a TypeScript Worker. |
| [Supabase RLS](https://supabase.com/docs/guides/database/postgres/row-level-security) | All dashboard reads require household authorization; privileged ingestion stays server-side. |

### P110 LAN data proof (17 October 2026)

The new P110 was identified at `192.168.10.146` by an authenticated direct API read. It reports model `P110`, hardware `1.20`, firmware `1.4.3 Build 251223 Rel.100616`, region `Africa/Johannesburg`, offset `+120` minutes, and relay state off. Its configured device nickname decodes to `Lelit Bianca`, matching the owner's setup. The current address is a DHCP lease; reserve it in the router before collector deployment and identify the device by its provider ID in the enrollment record rather than treating the IP as identity.

With the plug relay off, the read-only calls `get_device_info`, `get_device_info_json`, `get_current_power`, `get_device_usage`, `get_energy_usage`, `get_energy_data(Daily, quarter_start)`, and `get_power_data(Every5Minutes, range)` all succeeded. No relay or automation state was changed. The API returned 0 W current power, `today_energy=9 Wh`, `month_energy=9 Wh`, and `today_runtime=2 min`; `get_device_usage` agreed at 9 Wh today. Device local time was `2026-10-17 21:11:49`, consistent with Johannesburg time at the probe. The daily history bucket starting `2026-10-16T22:00:00Z` (17 October at 00:00 SAST) also contained 9 Wh, confirming the day boundary for this observation.

The documented daily API call returned 92 quarter day entries, including future-dated zero entries through December. Accept only intervals whose start is not in the future relative to the device-local as-of time; a future zero is not a measured zero. Five-minute power history returned `None` for unavailable older intervals and 0 W for later intervals, so preserve missing separately from zero. These checks qualify API access and basic SAST mapping, but not independent meter accuracy, a full midnight rollover, or actual mains/Wi-Fi outage behavior.

### LAN data proof (17 October 2026)

Using an existing computer on the home LAN and `tapo` 0.11.1, both bulbs authenticated and returned `get_device_info`, raw `get_device_info_json`, and typed `get_device_usage` results. No credentials or stable device identifiers are stored in this spec. The Python binding exposes raw device-info JSON, while usage is exposed as its typed response; the package capability matrix does not list a raw usage-JSON method.

| API nickname / LAN address | State at test | Runtime today / 7d / 30d (minutes) | `power_usage` today / 7d / 30d (Wh) |
| --- | --- | ---: | ---: |
| L530.1 / `192.168.10.165` | off | 0 / 386 / 1,463 | 0 / 38 / 143 |
| L530.2 / `192.168.10.19` | off | 0 / 1,428 / 14,635 | 0 / 84 / 900 |

The 7-day values total 122 Wh and the 30-day values total 1,043 Wh across the two bulbs. `saved_power` was also returned (today / 7d / 30d: L530.1 0 / 348 / 1,320 Wh; L530.2 0 / 1,344 / 13,735 Wh); it is a separate savings statistic and must never be added to household energy. Both bulbs reported `has_set_location_info=true`, region `Africa/Johannesburg` and offset `+120` minutes. Both were switched on and off through the API and verified at each state; each was restored to its original off state. The short pulse did not change rounded daily counters. A request to a reserved, non-routable test address failed within the bounded timeout, but actual mains/Wi-Fi loss and day rollover are still unqualified. The counters were zero for today at observation time; this does not yet establish the app's daily cutoff.

Use `power_usage` as provider-reported Wh (not physical meter data), retain runtime as minutes, and exclude `saved_power`. Compare these rolling totals with the Tapo app and repeat across a Johannesburg local-day boundary. Capture redacted fixtures only. Keep the simple runtime/state model deferred unless app comparison, rollover, or retention checks fail.

## 3. Requirements and success criteria

1. One P110 and two bulbs register as distinct physical devices with stable provider IDs, firmware, capabilities, names, and last-seen timestamps. IP changes never create a new device.
2. The Bianca chart retains Tuya history and continues with P110 data through an explicit cutover, with no duplicated energy.
3. Closed P110 days are available by 09:00 SAST when the device, LAN, host, Internet, and upstream services are healthy. Normal telemetry reaches the dashboard within five minutes at the 95th percentile.
4. Bulbs show state/runtime and qualified device-reported energy if available, otherwise a labelled simple estimate and coverage. If neither source nor model qualifies, energy stays unavailable.
5. A 72-hour Internet interruption loses no already collected observations, assuming the host and its persistent disk remain healthy. Recover device history after a collector outage wherever the device actually retains it; never promise retrospective bulb state recovery.
6. Duplicate, replayed, concurrent, or reordered deliveries do not inflate consumption or replace newer accepted source revisions with old ones.
7. Device energy explains a subset of whole-home consumption. ISMRT remains the authority for whole-home usage and actual utility charges.
8. Hardware or credentials failure is visible independently from successful transport heartbeat.

Non-goals: replacing ISMRT, posting appliance charges to FinWise, changing the classifier, detecting coffee shots, controlling the Bianca, claiming revenue-meter accuracy, or fabricating pre-installation Tapo history.

## 4. Lean V1 architecture and scope decision

```mermaid
flowchart LR
  P[P110 and two L530 devices] -->|LAN queries| C[Home Python collector]
  C --> S[(SQLite outbox)]
  S -->|Signed HTTPS batch| W[Telemetry Worker]
  W -->|One transactional RPC| DB[(Supabase consumption)]
  DB -->|Household member reads| D[Dashboard]
```

The Tapo library runs at home because ordinary Cloudflare fetch cannot reach private LAN device addresses and the native Python/Rust package does not run inside the existing TypeScript Worker. Tailscale is for management, not telemetry. No router forwarding or inbound device API is required.

**Selected V1:** a bounded authenticated HTTP Worker validates and maps a batch and calls one Supabase transaction. It acknowledges only committed ingestion. This retains local offline persistence and idempotent consumption without a distributed receipt outbox, enqueue leases, orphan R2 cleanup or a new queue consumer.

Keep the bank email HTTP Worker, its queue consumer, classifier and dashboard separate. ISMRT and legacy Tuya stay on their existing consumer jobs. The new Tapo Worker is a small synchronous telemetry adapter; share source-RPC helpers where suitable without folding it into the ingest webhook or classifier.

**Deferred option:** R2-first archival plus processing on the existing consumer, durable pending receipts and recovery leases. Revisit only if measured request limits/backlog, independent raw archival requirements or additional integrations justify it. Future scope is not a V1 acceptance dependency. Do not half-build async acceptance: V1 must never return success before database commit.

### Collection

Use one serialized session per device and one active collector/spool. Validate stable provider ID/model against enrollment; IP reassignment is quarantined. Device errors are persisted independently so one bulb cannot block the others. Queries have bounded timeouts, one session refresh/retry, then exponential backoff with jitter capped at 15 minutes.

Poll P110 state/current power every 60 seconds, `get_energy_usage` counters every five minutes, and hourly history every 15 minutes. Use `get_energy_data(Daily, quarter_start)` after 00:10 SAST to close yesterday and recheck the preceding seven closed days at 08:00 SAST. Filter future-dated placeholders; quarter-boundary daily queries and bounded hourly ranges must follow the qualified firmware/library behavior, and request range is not a retention guarantee.

For bulbs, `get_device_usage` currently returns usable `power_usage` and `saved_power` counters in Wh plus runtime in minutes on both tested L530s. Poll state/runtime/energy every five minutes; sample counters more frequently near midnight only as justified by rollover tests. Sixty-second bulb state collection is enabled only for a needed state-integration fallback. Treat `power_usage` as provider-reported rather than independently metered, exclude `saved_power`, and record actual response timestamps/units while rejecting clock anomalies.

Persist immutable observations, per-device query revisions, batch IDs and their exact JSON bytes transactionally in SQLite before upload. Upload every two minutes or at the batch limit. Only matching committed acknowledgement marks a batch delivered. Pending data is never evicted silently. Host storage, backups and restart behavior are specified by the companion PRD.

## 5. Upload and commit contract

`POST /v1/telemetry/tapo/batches` accepts versioned JSON, at most 128 KiB and 200 observations; tune smaller after CPU profiling. Envelope fields: `v`, `collector_id`, `batch_id`, `created_at`, `collector_version`, and observations with stable `observation_id`, provider device ID, `query_revision`, method, observed time, requested interval and allowlisted native result fields. Result schemas are fixed from real fixtures before implementation.

Authenticate using a per-collector HMAC key/key ID, current request timestamp, method/path, batch ID and SHA-256 of exact body bytes. Accept a five-minute signature window; retransmission preserves body/identity and uses a new request timestamp. TLS, constant-time signature comparison, size/rate limits and server-side collector/device enrollment are required. Household, targets and canonical eligibility cannot be selected by the caller.

The Worker validates the entire batch, maps facts and submits a **single transactional service-only RPC** that:

1. Resolves registry/household ownership and rejects unregistered or cross-household devices.
2. Inserts a committed-batch identity/hash record, source evidence and observations, with unique source observation IDs.
3. Applies eligible readings and newer source revisions, preserving changed-value audit metadata.
4. Commits the entire batch or none of it. Canonical reporting reads only committed facts.

Return HTTP 200 with batch ID/hash and `status=committed` only after successful RPC completion. Same ID/hash returns the same committed acknowledgement without rewriting facts; same ID/different hash returns 409. Unique constraints and transactional locking handle concurrent retries. Batch-identity insert and facts must be in the same transaction so a failed write cannot leave a false success marker.

If the response is lost after commit, the collector retries the identical batch safely. Network/timeout/429/5xx failures stay pending with backoff; validation errors are quarantined locally with a bounded reason and surfaced for operator correction. A conflicting hash is never fixed by silently changing the batch identity. Permanent failure of one batch must not indefinitely block later valid batches. No processing occurs in a background `waitUntil` after success.

V1 retains allowlisted native payload evidence in the existing raw-event storage in the same transaction, for 90 days, with hashes and derived provenance retained longer. Keep the small daily-summary/audit evidence referenced by retained readings indefinitely; do not violate existing raw-event foreign keys by deleting referenced rows. Unreferenced high-frequency evidence can expire after 90 days. Large history responses are split into bounded observations/batches before upload. There is no claim of an immutable independent archive surviving a Supabase loss: database backup is a separate operational dependency. R2 archival can be added later. Committed batch-ID/hash tombstones survive evidence expiry for the life of the collector to make old backup replay idempotent.

## 6. Minimal V1 data model and identities

Use existing `consumption.devices`, `raw_events`, `readings` and `ingestion_runs` with additive ownership validation and an atomic Tapo ingestion wrapper. Do not edit generated types directly.

- Enroll one `source=tapo` row per physical device and a small service-owned collector/device allowlist. Preserve existing Tuya devices. Household is resolved server-side.
- Retain stable target `lelit-bianca`; use `light-1` and `light-2` with configurable names. Store effective source/device assignment boundaries in a small assignment table to prevent duplicate authority during transfer.
- Add a committed-batch identity/hash table for idempotency, **not** a pending-receipt job/outbox table. Include collector identity/generation and enrollment status. Generations are an operator recovery mechanism only when restoring old counters, not an extra routine workflow.
- Keep point observations and immutable evidence distinct from interval energy. Use existing raw-event JSON for the small V1 volume rather than introducing a separate high-frequency observation platform.
- Store reading method, resolution, finality, coverage, revision, native unit, evidence ID/hash and optional fixed wattage/model version in validated metadata initially. Add dedicated columns only where query/index/constraint needs justify them.
- A versioned simple per-bulb wattage config is sufficient if fallback is needed. Defer power-model catalogue, brightness/color calibration and generic revision tables. Preserve each accepted change's evidence and previous/current value in source audit events.

Use `tapo:energy:<device>:day:<date>` and `tapo:energy:<device>:hour:<UTC-start>` natural identities, plus separately named provisional snapshots. Bulb fallback estimates have their own identity/method and cannot be added to provider energy for the same interval. Recalculation changes a canonical row with audit, not a new summable model-version row.

Compare revisions per device/method/interval within the enrolled collector generation. Serialize overlapping queries locally and allocate revisions at query start. Later retrieval means the latest observed provider answer, not a guaranteed provider-side update version. Retain anomalous regressions for review; never let a low-quality estimate replace measured/provider authority. Blind unconditional upsert of reordered readings is insufficient. Restore with rolled-back revision counters requires explicit generation reconciliation; old generations may replay already committed identities but cannot replace new facts.

Member reads remain household-scoped; ingestion RPCs are service-only with public/anonymous execution revoked and fixed search paths. Cross-household and nonmember tests are required. The telemetry Worker has the necessary server secret, while the laptop and dashboard receive no Supabase service key. The existing consumer's service key and ISMRT ownership remain unchanged.

## 7. Consumption calculations

### Common time and unit rules

All reporting days are local calendar days, `[00:00, next 00:00)` SAST. For 17 October 2026 the UTC interval is `[2026-10-16T22:00Z, 2026-10-17T22:00Z)`. Store UTC instants and local timezone explicitly. Both device and host timezone must be checked during commissioning and periodically; clock mismatch quarantines affected history rather than shifting it silently. Configure a 120-second clock-skew alert threshold and qualify whether the firmware timestamps support that precision.

Preserve native energy in Wh; display `kWh = Wh / 1000`. For usage-response current power, `W = mW / 1000`; other power methods require their own tested unit mapping. Store decimal arithmetic, validate nonnegative finite values, and round only for display. Null native runtime is unknown, not zero. Never sum today snapshots, rolling month values, or overlapping histories.

### P110 authoritative energy

1. Use `get_energy_usage.today_energy` as the current-day provisional counter and `month_energy` only as a diagnostic cross-check. Never add month totals or overlapping history to a daily reading.
2. Retrieve `get_energy_data(EnergyDataInterval.Daily, quarter_start)` after local midnight. It returns quarter day buckets in Wh; exclude future-dated placeholders. Promote the previous local day to a closed daily observation only after its interval has ended and the bucket passes timestamp, value and continuity checks. Mark it `measured`, `finality=closed`, with evidence/revision. Closed means the interval ended, not that firmware can never revise it.
3. If a daily bucket is unavailable or invalid, use distinct, complete hourly Wh buckets whose explicit intervals partition the SAST day without gaps or overlap (24 one-hour buckets for qualified SAST firmware). Mark measured, method `hourly_sum`, and validate boundary/coverage. Keep daily and hourly facts independently but select one representation for each report.
4. Current-day values remain provisional snapshots, updated by revision, never added to closed daily totals. Clearly separate live/provisional views from closed-day reports.
5. If energy history is absent, optional power integration is estimated and uses only observed spans separated by at most 120 seconds. `Wh = sum((P_previous + P_current)/2 * delta_seconds/3600)`. Do not bridge outages or extrapolate short heater pulses over gaps. Display coverage; no full-day number from incomplete spans. A later measured bucket supersedes this estimate in the canonical report.
6. Counter decreases within a day, inconsistent timezone, impossible interval length, device replacement, or implausible values become explicit reset/anomaly events. No negative deltas or automatic consumption zero. Daily history is preferred over counter differencing across resets.
7. When daily and complete hourly totals disagree, retain both and flag differences exceeding `max(5 Wh, 2% of daily Wh)` as a provisional operational threshold to tune during qualification. Daily wins unless rejected by validation. Do not silently scale hourly values.

Improve the Tuya baseline with current power, intraday history, coverage, and recovery evidence. Voltage/current and reliable brew-session detection are not guaranteed by these P110 methods.

### L530: qualify provider energy before estimating

The [May 2026 issue report](https://github.com/python-kasa/python-kasa/issues/1701) includes `power_usage.today_mwh` and rolling-period fields for one L530 combination. In the tested `tapo` 0.11.1 package, L530 `get_device_usage` returns a typed energy-monitoring result with runtime minutes and `power_usage`/`saved_power` Wh counters; both household bulbs returned these fields. `get_device_info_json` provides raw metadata, but there is no raw-usage JSON method listed in the package capability matrix. Pin the tested adapter version and retain redacted typed usage fixtures; do not bypass device authentication.

For **each actual bulb**, record model/hardware/firmware, payload fields, units, reset/rollover behavior, retained history, timezone and agreement with the app. Reported energy may itself be estimated by firmware: label `device-reported energy` and use `quality=estimated` until physical metering is independently established. Runtime remains minutes. Do not equate the presence of energy fields with a physical meter.

If confirmed milliwatt-hours, `kWh = mWh / 1,000,000`; never confuse `mWh` with megawatt-hours or assume unsuffixed fields share that scale. `saved_power` is not consumed energy. Rolling 7/30-day values are diagnostic cross-checks, not daily buckets to sum or reliably invert into days.

A today's-energy counter supports a provisional daily snapshot and positive same-day observed deltas. It does **not** automatically establish a complete yesterday total: qualify a closed-day history endpoint or final counter behavior first. A last pre-midnight sample without a verified final close leaves an uncovered tail; a post-midnight reset does not recover it. Counter decreases within the day are anomalies. Counter-delta intervals may cover polling gaps only if continuity/no reset is established; source-counter coverage differs from state-poll coverage. Missing history may leave partial days even with provider fields.

Fallback, only where provider energy is unusable: configure a documented fixed on-wattage from the actual label/calibration, and standby watts if known. Integrate observed state spans no longer than 120 seconds apart:

`E_kWh = sum(P_config(state) * covered_seconds) / 3,600,000`.

Do not assume brightness/RGB power is linear, invent a default bulb wattage, infer that unreachable means off, bridge gaps, or combine state estimates with a runtime-counter/provider estimate for the same interval. A verified runtime fallback may use `P_on * runtime_minutes / 60000` with clearly stated standby/completeness limitations. If neither energy nor a defensible config qualifies, show runtime/state with energy unavailable. Defer generic power-model infrastructure and calibration lookup tables.

Report every useful observed value with method and coverage, including partial estimates. For state integration, fully observed means covered spans partition the day; incomplete days are not hidden. **V1 attribution policy:** at least 95% verified temporal coverage and no unresolved reset/clock anomaly permits a labelled partial estimated contribution in an approximate household breakdown. Below 95%, show it in device details and exclude it from that breakdown. This threshold is a product policy, not an accuracy guarantee; wattage-model uncertainty still applies. Never scale 98% coverage to 100% or manufacture missing energy.

### Household reconciliation and costs

For each closed day with aligned source windows:

- `H` is ISMRT whole-home kWh, `B` is canonical Bianca kWh, and `L1/L2` are qualified provider values or labelled bulb estimates with coverage.
- Whole-home headline remains `H`. Show measured monitored share `B/H` separately from estimated bulb contribution `(L1+L2)/H`.
- With full aligned coverage, `H - B - L1 - L2` is an estimated unattributed remainder whenever bulb energy is estimated. For eligible partial bulb coverage, the same subtraction is labelled `other + unobserved usage`, including missing bulb energy; it is never exact other-appliance consumption. Show each coverage and an unquantified unknown component, not an invented numeric gap. Below eligibility, omit that bulb from attribution and explicitly leave its usage within the unattributed remainder. If `H` or a required measured Bianca interval is absent, show only available device subtotals and no whole-home reconciliation.
- Never aggregate `H+B+L1+L2`. If the residual is negative, show a reconciliation discrepancy and preserve the signed value in diagnostics; do not hide it by clamping.
- Shares are undefined when `H` is missing or nonpositive. Partial cutover days require complete authoritative coverage before calculating shares.
- Optional attributed appliance cost uses the matching ISMRT electricity usage charge divided by matching whole-home kWh, excluding deposits, fees and unrelated corrections. Multiply by canonical device kWh and label an estimated allocation, even for measured device energy. Missing rate means cost unavailable. It never creates a ledger charge or changes actual household spend. No tariff estimate from the Tapo app is financial authority.

## 8. Bianca migration and canonical reporting

V1 treats every non-midnight transfer day as partial and excludes it from complete daily totals and shares, even if segment evidence is available. Segment evidence is retained for diagnostics; automatic composition across providers is deferred.

Keep target `lelit-bianca` stable and retain both physical plug rows and all raw history. Record the actual unplug/transfer timestamp as the assignment cutover; stop new routine Tuya planning after retirement, but allow bounded pre-cutover repair/replay. Update Tuya health checks so retirement is not an outage. Do not delete its credentials until any planned historical recovery is complete.

Prefer switching at local midnight. For a midday transfer, a full Tuya daily aggregate cannot be split by proportional time: use original timestamped `add_ele` evidence for the pre-cutover segment and qualified P110 interval/counter evidence for the post-cutover segment. These segments remain diagnostic in V1; mark that day partial/unknown and resume complete reporting next day. Do not silently lose or double-count energy during overlap testing.

Add a canonical daily reporting function/view used by all energy cards, charts, device shares, exports, and comparisons. Select one authoritative source/representation per target and covered interval using assignments and precedence: measured daily, complete measured hourly sum, then qualified provider-reported energy or explicitly enabled estimates. Provider-reported and application-estimated values are mutually exclusive per bulb interval; prefer qualified provider evidence without claiming physical metering. Return closed partial values with coverage flags for the approximate attribution policy; exclude diagnostic/provisional rows and partial days from complete-day totals, not from device detail views. Aggregate daily facts into weeks/months only after this selection. Historical Tuya rows stay eligible before cutover and are never reclassified as Tapo.

The read model returns nullable energy, quality, method, finality, coverage, last observed/received times, and anomalies. Replace current zero defaults for absent readings. Display `Smart bulb` separately from `Meter`, and use generic devices/targets rather than hard-coded espresso-only totals. Use existing chart conventions; visual redesign is outside this PRD.

## 9. Deployment infrastructure

| Component | Lean V1 change |
| --- | --- |
| `apps/tapo-collector` | Linux amd64 image, pinned tested Tapo adapter, SQLite outbox, Compose and status/backup tools |
| `personal-finance:apps/telemetry-cloudflare` | Authenticated synchronous Worker; Supabase RPC client and source mapper; no R2/queue binding or cron |
| Existing ingest consumer | Leave ISMRT/Tuya jobs intact; retire future Tuya scheduling/health at cutover; reuse existing health scheduling for Tapo freshness where practical |
| Supabase | Atomic ingestion/dedup RPC, minimal enrollment/assignment storage, canonical read model and authorization |
| CI/deployment | Add collector/receiver path filters and tests; migrate before receiver rollout; publish pinned collector image separately from local installation |

Receiver secrets: Supabase service credential and collector HMAC keys, plus observability configuration. Collector secrets: Tapo credentials and upload HMAC key. No shared credential reaches the browser. Preserve dashboard-managed Worker vars where applicable and validate required secrets without empty defaults. Queue provisioning changes and an R2 lifecycle are not needed for V1 Tapo.

Use bounded batches and one database call per upload. Preserve the repository's conservative request budgeting approach where reused; profile maximum JSON mapping/HMAC and database time against the actual Cloudflare plan. Smaller batches or a paid CPU budget may be required. A timeout keeps the local outbox pending; never acknowledge work merely to meet HTTP limits. If load cannot fit bounded synchronous requests, that is a concrete trigger to reconsider async processing.

At a five-minute cadence two bulbs generate far fewer observations than 60-second state sampling; measure actual payload volume in the spike/soak rather than sizing a generic IoT platform. Retain unreferenced source payload evidence for 90 days and daily readings/provenance plus their referenced compact evidence indefinitely. Model recalculation is limited to retained evidence. Preserve dedup hashes independently of payload retention. Database backup, actual cloud usage and measured Lenovo electricity draw are operational costs; do not claim zero cost.

## 10. Reliability, security and future scope

Track collector heartbeat, per-device last success, source intervals, local pending batch age, last database acknowledgement, clock anomalies and coverage separately. Initial alerts: heartbeat stale ten minutes, device stale after multiple failed polls over ten minutes (tuned to method cadence), pending delivery older than fifteen minutes, P110 prior-day data absent at 09:00 SAST. Existing consumer health jobs may read these committed facts; no pending cloud processing status exists in V1. Clock failures, validation quarantine and restore-generation problems are durable diagnostics, not zeros.

Failure semantics: Internet/Worker/database outages preserve local batches; lost success responses replay idempotently; DB rollback creates no acknowledgement; permanent invalid batches are locally quarantined; device failure affects only that device; host/storage loss is limited by the backup RPO. Backups prioritize pending observations, collector identity/revisions and config: readings already committed in Supabase do not need laptop-based reconstruction.

Keep management private through Tailscale and SSH with MFA, device approval and restrictive identity/device policy. A compromised collector must not initiate connections to other tailnet devices. Use router-enforced IoT network isolation for the collector/devices from personal PCs/NAS where supported; validate device reachability. No public management ports, subnet router, exit node or generic device command endpoint. Tapo credentials may authorize control even though our collector is read-only; protect them accordingly. The headless host PRD owns exact setup and acceptance.

Future device control needs a separate household-authorized, audited command plane with desired-state operations, expiry, capability checks and outbound local execution. V1 telemetry keys authorize no commands. Bianca energization needs its own explicit enablement decision. Async cloud receipts/replay and generic power models are deferred until evidence of need.

## 11. Implementation order and acceptance gates

1. **Prove the data before reinstalling (bulb LAN probe complete):** on 17 October 2026, both confirmed L530 v3.0 / firmware `1.4.4 Build 260716 Rel.091150` bulbs authenticated from an existing LAN computer using `tapo` 0.11.1. `get_device_usage` returned runtime minutes and provider-reported `power_usage`/`saved_power` Wh values; API on/off and state verification succeeded, restoring both bulbs to their original off state. The probe confirmed Johannesburg region/offset and a bounded failure to a reserved unreachable address. Still compare counters with the app across a day boundary and qualify actual device power/Wi-Fi loss and retained history. The P110 API probe is complete; still verify its electrical labels, app counters, long-term history retention, midnight rollover and actual offline behavior before cutover. Do not reinstall the Lenovo before this remaining device qualification informs the adapter choice. Credentials were loaded from the ignored local `.env` and were not printed or recorded. Check the physical P110 label, Bianca rating plate and socket/adapter ratings rather than relying on a retailer's generic specification. Keep only redacted fixtures.
2. **Provision the approved Lenovo:** hardware/backup checks, Ubuntu, private remote access, Docker/Cockpit, power/lid behavior and headless reboot. Measure idle/operating wall power. No generic infrastructure build is a prerequisite to the data spike.
3. **Integrate the smallest vertical slice:** SQLite outbox, signed synchronous upload/atomic dedup, one P110 daily reading, canonical selection and member-visible dashboard. Add provider-reported bulb energy as the primary input, subject to app/rollover qualification; retain runtime/state estimation only as a fallback if those checks fail. Keep Tuya authoritative during shadow ingest; the P110 is not in series with Tuya unless explicitly qualified safe. App comparison or a separately qualified meter can validate the P110 before the physical transfer; do not assume both plugs can simultaneously monitor the Bianca.
4. **Harden before production cutover:** complete backup restore, outage/replay tests, heartbeat alerts, batch/revision reorder tests and a seven-day soak. Compare actual daily P110 totals with available independent/app evidence, record transfer boundary and cut over only after data/host gates pass. Extended R2/queue receipt infrastructure is not required for this gate.

Required tests:

- Native conversions, including 1,000 Wh = 1 kWh and 1,000,000 mWh = 1 kWh; actual device unit fixtures and missing optional fields.
- SAST midnight/month/year/quarter boundaries, missing final bulb counter, resets and rolling counters; the currently typed L530 usage result includes provider Wh counters; confirm counter reset/rollover semantics with fixtures and a local-day observation.
- Same batch replay, concurrent duplicates, conflicting hash, lost response after commit, transaction rollback, stale revisions and old backup replay after raw payload expiry.
- Invalid/expired/tampered signatures, size/rate limits, unauthorized device/household and nonmember reads; no secret leakage or setters invoked.
- Daily plus hourly facts select once; measured zero differs from unknown; partial cutover day never doubles source energy.
- Bulb 98% state coverage stays visible, is labelled partial, and is not extrapolated; below 95% remains visible in details. Full-day firmware energy can qualify despite state poll gaps only with counter/history continuity evidence.
- Whole-home 10 kWh, Bianca 2 kWh and two complete 0.1 kWh estimates yield 10 kWh home and 7.8 kWh estimated remainder. If bulb estimates are partial, remainder includes unobserved usage and cannot be labelled exact other consumption.
- Seventy-two-hour Internet loss preserves already committed local samples with healthy storage; DB outage/restart and backlog drain do not duplicate readings. Actual off-device restore, bounded host restart and identity recovery pass.

Rollback disables new Tapo uploads/canonical selection while preserving facts and dedup audit. Retire Tuya future scheduling only after transfer; returning to Tuya requires physically valid measurement evidence. Export assignments/reading identities, reconcile unaffected totals and document forward repair. Use pinned collector rollback with spool-schema compatibility checks.

## 12. Remaining commissioning inputs

The design is selected; commissioning must record host hardware/OS and storage, the tested regional P110/L530 versions and firmware, Tapo account/local-access configuration, stable device IDs and reserved IPs (including reserving the P110’s current `192.168.10.146` lease), names/locations for the bulbs, bulb label wattages or calibration evidence, and the physical transfer time. Exact energy-history retention and long-term API behavior remain qualification results. If a firmware lacks reliable P110 daily energy, complete hourly energy is the measured fallback; if neither qualifies, do not cut over as a measured-energy replacement.

### Commissioning security and restore details

Run the collector as a dedicated non-admin account and non-root container, with read-only secret files, a writable spool volume only, no Docker socket, and no inbound listening service. Host management follows the companion private Tailscale/SSH policy; temporary LAN setup access is removed after commissioning. Permit only necessary outbound device queries, DNS, time synchronization, image updates and HTTPS telemetry. V1 source evidence remains service-written in Supabase and household-scoped for authorized reads; do not expose unrestricted raw payload downloads. Any future R2 archive must remain private. Use encrypted host storage/backups where supported and document recovery-key custody. Operational logs retain 30 days and exclude native response bodies.

HMAC headers are `X-Collector-Id`, `X-Key-Id`, `X-Request-Timestamp`, `X-Batch-Id`, and `X-Signature`; canonical signing bytes and encoding are fixed in the transport test fixtures. Reject unknown key IDs. Rotate by installing the new receiver key first, updating the collector, verifying successful new-key traffic, then revoking the old key after the bounded rollout window. Compromise disables collector enrollment and revokes both keys immediately. Clock-auth failures trigger local NTP diagnostics and an alert; never disable timestamp validation.

Back up SQLite using its online backup API daily to an encrypted local backup on separate storage where available; test restore during commissioning. Successful daily off-device backup targets up to 24-hour RPO for disk loss; backup failures expose the actual older recovery point and is distinct from the zero-loss Internet-outage guarantee. On restore, check integrity, enroll a new revision generation if counters may have rolled back, replay retained unacknowledged batches against committed-batch dedup, and request qualified device history for missing intervals. Bulb states lost with storage remain gaps.

Closed-day finality means the interval ended, not provider immutability. Store last verification and revision times; recheck the preceding seven closed days as a selected operational policy and allow explicit historical reconciliation outside that horizon. Exports state their as-of time and quality. Revised closed totals are auditable. Lifecycle verification must prove that only the documented retention classes expire and committed-batch identity/hash tombstones survive raw payload expiry.
