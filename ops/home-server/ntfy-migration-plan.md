# C2 notification migration: Healthchecks.io and ntfy

**Status (2026-11-07):** PR #88 was merged to `master` as
`272b46e765cfde82f6e4b42c8ae9bbe75f431481`. The Healthchecks heartbeat is
installed on the Lenovo and a real ping was confirmed. The production check's
period and grace are owner-confirmed at five minutes and seven minutes,
respectively. Email and ntfy Down/Up delivery passed on the separate
`My First Check` test, which used the same timing; notifications reached the
iPhone while Wi-Fi was disabled. The owner has paused that temporary check.
Migrate the five remaining C2 signals in phase two.

## Architecture

Use **ntfy.sh for phone push delivery** and **Healthchecks.io as the external
scheduled-check receiver**. ntfy provides message delivery; Healthchecks.io
detects missed check-ins while the Lenovo is unavailable. This is an
architecture inference from ntfy's publish/subscribe API and Healthchecks.io's
scheduled-ping model. A topic alone cannot alert when no message arrives.

The current free Healthchecks.io Hobbyist plan allows 20 checks. Start with the
independent heartbeat, then migrate the five existing C2 health signals as a
second phase. No Sentry pay-as-you-go or other paid tier is needed for this
design.

Use ntfy.sh's hosted service rather than hosting ntfy on the Lenovo. A server on
the monitored host shares its outage and cannot deliver that host's alert.
ntfy.sh topics are public to anyone who knows the topic name; use a generated,
high-entropy name as a bearer secret and send only short, sanitized status
messages. Do not include credentials, IP addresses, raw logs, filesystem paths,
or collector payloads.

## Current state and boundaries

- PR #87 was merged as `4c27b9145d68a80725ec8830512811ce93bd46bc`; PR #88
  added and deployed the Healthchecks heartbeat.
- The four C2 timers are enabled on the Lenovo. The independent heartbeat now
  targets Healthchecks.io; its check received a real ping and moved to Up. The
  owner confirms the check uses a five-minute period and seven-minute grace.
- The test check `My First Check` demonstrated Healthchecks email and ntfy
  Down/Up alerts on the owner's iPhone with Wi-Fi disabled. The actual
  test check is now paused; no deliberate Down event was triggered on the
  production heartbeat.
- The existing five C2 health checks and their local `perform_health_checks()`
  logic remain unchanged and still submit Sentry Cron check-ins. Their external
  notification path is phase two.
- Keep Sentry application-error reporting and the collector's existing Sentry
  alerts. Do not delete `/etc/home-collector/sentry_dsn` or change collector
  Sentry configuration. Retire only the C2 Cron check-in path as each signal
  moves to Healthchecks.io.
- C1 Beszel, Home Assistant, the collector, backups, Tailscale routes, and WD
  storage stay outside this change.

## Phase 1: independent host heartbeat

The `home-server-heartbeat` Healthchecks.io check exists, received a real ping,
and was shown as Up. Its separate systemd timer runs every five minutes without
depending on Docker or the collector; its service sends one normal success ping
on every invocation. The owner confirms the check's period is five minutes and
its grace is seven minutes, matching the timer.

Keep the timer and Healthchecks period paired. Five minutes is the current
chosen cadence, not a permanent requirement: if it changes, update the expected
period and re-evaluate the grace window together. With a 5-minute period and
7-minute grace, a missed heartbeat is generally detected about 12 minutes
after the last successful ping, with scheduling variation. Healthy pings are
check-ins; they do not generate a Down/Up alert for every run.

The adapter must use the documented HTTPS ping endpoint, a bounded timeout, and
strict response validation: require HTTP 200 and the exact success body `OK`.
A 200 response alone is insufficient because the API may also return 200 for a
missing check or a rate-limited ping. Never print the ping URL; it is a secret
capability. After the test ping, verify in the Healthchecks.io dashboard that
the latest-ping timestamp advances.

**Phone acceptance (delivery tested):** the separate temporary check sent both
email and ntfy Down/Up notifications; the owner confirmed receipt on the iPhone
with Wi-Fi disabled. The owner reports the production heartbeat is configured
properly; its alert path itself was not forced Down for testing. The temporary
test check is now paused.

**Timing acceptance:** the temporary test check reached Down and delivered its
alert with a 5-minute period and 7-minute grace. The live heartbeat timer was
not interrupted. Systemd timer accuracy and random delay add variation to the
nominal 12-minute missed-ping window.

## Phase 2: migrate the five local health signals

Keep the existing C2 checks and map their existing result slugs to five
Healthchecks.io checks, each at a 5-minute interval and 7-minute grace:

| Healthchecks.io check | Existing local signal |
| --- | --- |
| `home-server-applications` | Collector process and Home Assistant availability |
| `home-server-data-freshness` | Collector tick, durable observation, and cloud acknowledgement |
| `home-server-backups` | Collector offsite copy and Home Assistant backup verification/age |
| `home-server-storage` | Root free space, internal NVMe status, and filtered kernel status |
| `home-server-maintenance` | Maintenance state, six-hour limit, abort, and post-check result |

Use this state policy per health check:

- Every healthy five-minute observation sends a normal success ping and resets
  its consecutive-failure counter.
- The first consecutive failed observation increments persistent local state
  and sends no ping. It must not send a false success.
- The second consecutive failed observation sends `/fail` with only
  sanitized failure codes.
- The first healthy observation after failure sends success, resolves the
  check, and resets the counter.

With a 7-minute grace, one missed 5-minute health run should not trigger
Down before the next observation. The two-failure local threshold should alert
for persistent health problems in roughly 5–10 minutes after they begin, with
timer jitter. Test both timings on a temporary check before cutover; do not
assume the nominal calculation matches the live system.

Initially enable ntfy for all five checks and measure alert volume. If a full
host outage causes too many phone notifications, keep all six Healthchecks.io
records but route ntfy only for the heartbeat and higher-priority application
checks. The heartbeat keeps both ntfy and email; other five checks use ntfy
only initially.

## Credentials and data handling

- Store the heartbeat ping URL in a root-owned credential file and inject it
  only into `home-server-heartbeat.service` using systemd `LoadCredential`.
- Store the five health ping URLs separately and inject them only into
  `home-server-health.service` during phase two. Never place ping URLs in Git,
  command-line arguments, unit literals, process output, or logs.
- Use a random ntfy.sh topic and share it only with the owner's phone and the
  Healthchecks.io integration. Anyone who learns it may read or publish to it;
  do not treat the topic as server-side access control.
- Healthchecks.io's current free tier keeps 100 event records per check, about
  eight hours at a five-minute cadence. Keep longer diagnostic history in the
  existing local journal and status files.

## Git implementation and cutover

1. **Complete:** PR #88 merged the heartbeat-only adapter and systemd credential
   wiring. Keep the existing five Sentry-backed health-check calls unchanged
   until phase two.
2. **Complete for phase one:** PR #88 included the heartbeat tests (55 tests
   passed in the reviewed PR). For phase two, add coverage for the two-failure
   state machine, every-run healthy pings, recovery, and sanitized failure
   bodies.
3. **Complete:** the owner created `home-server-heartbeat`, installed its secret
   credential, confirmed a real ping from the Lenovo, and confirmed the
   production schedule is 5-minute period / 7-minute grace. No ping URL or topic
   is stored in Git.
4. **Delivery tested:** a separate temporary check sent Down and Up alerts to
   both email and ntfy; the owner confirmed iPhone delivery with Wi-Fi off.
   That test check is paused; no production failure was induced.
5. **Open:** migrate the five health signals using the two-failure policy.
   Keep the Sentry error and collector alert paths intact. Do not declare all
   of C2 operational until each Healthchecks check advances, the
   two-failure/recovery behavior passes, and alerts are confirmed on the phone.

## Phase 2 release and cutover (deployed; acceptance open)

**Deployment (2026-11-07):** PR #91 merged as `277efe9a21e91d2b0bb4b8a5c1b7c3dd1cec2e3a` and its monitor and health unit were installed on the Lenovo. The five credentials were confirmed root:root mode 0600. The first run finished successfully at 22:14 SAST, meaning all five healthy submissions received the adapter's accepted response; the health timer remained active. Previous files are retained under `/opt/home-server-monitoring/c2-rollback.ypxg9kYf`. The owner chose to proceed without repeating the temporary two-failure test before cutover. Dashboard verification of advancing pings and explicit failure/recovery and phone-alert acceptance remain open; C2 is not complete.

The phase-two implementation replaces the five Sentry Cron check-ins in the
health service with Healthchecks pings. It retains all local probes and the
maintenance state machine. Each signal has independent persistent state in
`/var/lib/home-server-monitoring-c2`: the first failure records state without a
ping; the second sends a sanitized `/fail`; further failures do not resend an
accepted failure. Failed deliveries are retried on subsequent failed runs. A
successful recovery ping clears the counter only after the endpoint accepts it.
An interrupted write or corrupt state is reported locally and does not create a
false success. Existing Sentry application and collector reporting is unchanged.

Before installing the new service, create the five named checks in Healthchecks
with a 5-minute period, 7-minute grace, and ntfy notifications. Provision each
URL privately on the host as a separate root:root 0600 file under
`/etc/home-server-monitoring/`, named `healthchecks-<signal>-url`, where signal
is `applications`, `data-freshness`, `backups`, `storage`, or `maintenance`.
Use a private editor or secure input on the host; do not put URLs in commands,
arguments, shell history, logs, Git, or chat. Verify file ownership and modes
without displaying content. Do not change the heartbeat credential.

Stage the reviewed commit without credentials. Compare the deployed monitoring
script and health unit with their expected previous versions, then install only
`home_server_monitor.py` and `home-server-health.service`, root-owned mode 0644.
Preserve the existing health environment, C2 state directory, maintenance
state, Sentry DSN, and all unrelated services. Run `systemd-analyze verify` on
the installed health unit and `systemctl daemon-reload`; keep the existing
five-minute timer enabled. Record the commit and prior versions for rollback.
A missing credential prevents the service from starting; provision all five
before replacing the unit. Check the service result and sanitized journal, then
have the owner confirm that each of the five latest-ping timestamps advances on
successive timer runs. Do not display credential values.

Use a separate temporary Healthchecks check for controlled failure and recovery
tests, including the two-observation threshold and phone Down/Up delivery;
do not break a production service. Confirm timing with the selected period and
grace, including one missed observation, and record the owner's acceptance.
C2 remains incomplete until all five production checks have advancing pings
and the failure/recovery and phone-alert behavior is accepted.

For rollback, restore the recorded prior script and health unit together,
reload systemd, and verify the health timer continues. The previous Sentry Cron
route has no available monitor capacity, so rollback does not restore reliable
external alerts; use the independent heartbeat and report the gap. Keep the
five credentials and persistent state private for diagnosis, and do not alter
collector or application Sentry configuration.

## Rollback

If the Healthchecks endpoint or phone delivery is unreliable, stop the
heartbeat timer and retain its installed local files. Keep C1 and existing
services running. Do not remove Sentry application/collector alerts or delete
Sentry monitor definitions. Resume the heartbeat only after the endpoint,
email fallback, and phone delivery pass acceptance.

## References

- [ntfy publishing, topic security, and message options](https://docs.ntfy.sh/publish/)
- [ntfy phone subscriptions](https://docs.ntfy.sh/subscribe/phone/)
- [Healthchecks.io concepts and check states](https://healthchecks.io/docs/)
- [Healthchecks.io ping API](https://healthchecks.io/docs/http_api/)
- [Healthchecks.io notification integrations](https://healthchecks.io/docs/configuring_notifications/)
- [Healthchecks.io plan limits](https://healthchecks.io/pricing/)
- [Healthchecks.io feature comparison showing ntfy integration](https://healthchecks.io/docs/healthchecks_sentry_comparison/)
