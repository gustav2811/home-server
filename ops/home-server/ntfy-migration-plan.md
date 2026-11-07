# C2 notification migration: Healthchecks.io and ntfy

**Status (2026-11-07):** The heartbeat-first adapter and systemd credential
wiring are implemented in Git. The Lenovo has not been switched to
Healthchecks.io yet. No Healthchecks account, check, credential, ntfy topic, or
phone notification has been created or sent.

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

- PR #87 was merged as `4c27b9145d68a80725ec8830512811ce93bd46bc`.
- The four C2 timers are enabled on the Lenovo. The current installed heartbeat
  still targets Sentry, whose C2 Cron monitors are disabled because the
  organization's 1/1 monitor allowance is consumed. That heartbeat check-in is
  not an operational outage alert.
- The first code slice changes only the independent heartbeat publisher. Keep
  the existing five C2 health checks and their local `perform_health_checks()`
  logic unchanged until phase two.
- Keep Sentry application-error reporting and the collector's existing Sentry
  alerts. Do not delete `/etc/home-collector/sentry_dsn` or change collector
  Sentry configuration. Retire only the C2 Cron check-in path as each signal
  moves to Healthchecks.io.
- C1 Beszel, Home Assistant, the collector, backups, Tailscale routes, and WD
  storage stay outside this change.

## Phase 1: independent host heartbeat

Configure one Healthchecks.io check named `home-server-heartbeat` with a
5-minute interval and 7-minute grace period. Enable both the ntfy and
Healthchecks.io email integrations for this check. The separate systemd
heartbeat timer already runs every five minutes without depending on Docker or
the collector; its service will send one normal success ping on every healthy
invocation.

The adapter must use the documented HTTPS ping endpoint, a bounded timeout, and
strict response validation: require HTTP 200 and the exact success body `OK`.
A 200 response alone is insufficient because the API may also return 200 for a
missing check or a rate-limited ping. Never print the ping URL; it is a secret
capability. After the test ping, verify in the Healthchecks.io dashboard that
the latest-ping timestamp advances.

**Phone acceptance:** subscribe the owner's iPhone to a random ntfy.sh topic,
then send a harmless test notification. Verify delivery with the phone locked,
the ntfy app closed, and Wi-Fi disabled. Also confirm the heartbeat's
Healthchecks.io email fallback arrives. Do not call the heartbeat cutover
complete until both routes work on the actual phone/account.

**Timing acceptance:** with a 5-minute interval and 7-minute grace,
Healthchecks.io should detect a missed heartbeat about 12 minutes after the
last successful ping. Systemd timer accuracy and random delay add variation.
Measure this on a separate temporary check; do not interrupt the live
heartbeat timer to test a missed ping.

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

1. Implement and review the heartbeat-only adapter and systemd credential
   wiring. This code slice is complete in the current Git worktree. Keep the
   existing five Sentry-backed health-check calls unchanged.
2. Add tests for repeated healthy heartbeat pings, exact response validation,
   invalid URLs, timeout handling, and non-disclosure of the ping URL. For
   phase two, add coverage for the two-failure state machine, every-run healthy
   pings, recovery, and sanitized failure bodies.
3. Create the Healthchecks.io heartbeat check and configure its 5-minute
   interval, 7-minute grace, ntfy integration, and email fallback. No paid
   plan or payment setting is needed.
4. Test ntfy delivery on the iPhone in the locked/app-closed/Wi-Fi-disabled
   conditions above. Send a separate synthetic Down/Up test through
   Healthchecks.io and confirm both ntfy and email delivery.
5. Install the heartbeat credential and code only after the test routes are
   ready. Run the heartbeat one-shot and verify HTTP response validation plus
   a newer dashboard timestamp. The timer can remain enabled during the
   cutover; do not claim success based only on HTTP 200.
6. After heartbeat acceptance, migrate the five health signals using the
   two-failure policy. Keep the Sentry error and collector alert paths intact.
   Do not declare C2 fully operational until each Healthchecks check advances,
   the two-failure/recovery behavior passes, and real phone alerts work.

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
