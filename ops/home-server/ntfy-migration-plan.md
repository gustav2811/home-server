# C2 notification migration: Healthchecks.io and ntfy

**Status (2026-11-07):** PR #88 was merged to `master` as
`272b46e765cfde82f6e4b42c8ae9bbe75f431481`. The Healthchecks heartbeat is
installed on the Lenovo and a real ping was confirmed. The production check's
period and grace are owner-confirmed at five minutes and seven minutes,
respectively. Email and ntfy Down/Up delivery passed on the separate
`My First Check` test, which used the same timing; notifications reached the
iPhone while Wi-Fi was disabled. The owner has paused that temporary check.
The five phase-two signals are deployed; acceptance remains open.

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
- The five C2 signals retain their local `perform_health_checks()` logic and
  now report to separate Healthchecks checks. Acceptance remains open.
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

- Store the shared project ping key in a root-owned credential file and inject
  it into the heartbeat and health services using systemd `LoadCredential`.
  Keep the separate read-write API key root-only and out of those services.
  Retain the prior per-check URL credentials for rollback until retired.
  Never place keys or full ping URLs in Git, command-line arguments, unit
  literals, process output, or logs.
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
5. **Deployed; acceptance open:** the five health signals use the two-failure
   policy. Keep the Sentry error and collector alert paths intact. Do not declare
   C2 operational until each check advances and failure/recovery and phone
   alerts are accepted.

## Phase 2 release and cutover (deployed; acceptance open)

**Deployment (2026-11-07):** PR #91 merged as `277efe9a21e91d2b0bb4b8a5c1b7c3dd1cec2e3a` and its monitor and health unit were installed on the Lenovo. The five credentials were confirmed root:root mode 0600. The first run finished successfully at 22:14 SAST, meaning all five healthy submissions received the adapter's accepted response; the health timer remained active. Previous files are retained under `/opt/home-server-monitoring/c2-rollback.ypxg9kYf`. The owner chose to proceed without repeating the temporary two-failure test before cutover. On 9 November, the Management API confirmed all six C2 checks Up with advancing ping counts after the shared-key cutover. Explicit five-signal failure/recovery and phone-alert acceptance remains open; C2 is not complete.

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

## Shared ping key and Management API (deployed)

**Deployment (2026-11-09):** PR #93 merged as
`94d7a336694ecdade210f8c60c9a28b1afd2bb1b` and was installed on the Lenovo.
The migration guard matched the shared key to all six previous credentials and
confirmed unique project checks. The Management API returned read-write key
fields; both services completed successfully and their six check ping counts
advanced. Previous script and units are retained under
`/opt/home-server-monitoring/healthchecks-rollback.ENcRtfGO`, and the six
previous URL credential files remain available for rollback. The WD backup
configuration was not changed. API writes and phone Down/Up alerts were not
forced during deployment.

The monitor units use one root-owned project ping key, injected with systemd
`LoadCredential`. Public slugs live in code. The assembled ping URL still
contains the project key and must never appear in logs, Git, commands or chat.
The separate read-write Management API key has broader authority and must not
be loaded into either recurring monitoring service. Store it root:root 0600 and
use only the root-owned `healthchecks_manage.py` tool. This migration does not
change the WD backup job or remove the prior credentials; preserve those for
rollback. A shared project ping key can signal every check in its project.

Install the reviewed `home_server_monitor.py`, `healthchecks_manage.py`,
`setup_healthchecks_credentials.py`, and the two units as root-owned 0644
files. After provisioning the two key files privately with the setup script,
run `sudo -n /opt/home-server-monitoring/venv/bin/python
/opt/home-server-monitoring/healthchecks_manage.py verify-migration` before
replacing units. This guard checks key ownership and mode, compares the shared
key with all six existing slug URL credentials, and verifies unique matching
slugs through the Management API. It prints no credentials. If it fails, stop;
leave both units and all old credentials intact. The setup takes the existing heartbeat *slug*
URL and a read-write Management API key as hidden terminal input; neither is
included in command arguments or logs. Keep the old credentials and prior
script/units for rollback, compare current files before replacement, verify
units, reload systemd, and confirm accepted pings from both services. Do not
use `?create=1`: its default schedule and integrations do not match C2.

The management command accepts no credentials on its command line. For example:

```bash
sudo -n /opt/home-server-monitoring/venv/bin/python /opt/home-server-monitoring/healthchecks_manage.py list
sudo -n /opt/home-server-monitoring/venv/bin/python /opt/home-server-monitoring/healthchecks_manage.py ensure home-server-example --period 300 --grace 420 --notify ntfy
```

`ensure` creates or updates the matching slug with explicit interval, grace and
notification kinds; it refuses duplicate slugs, missing or ambiguous requested
integrations, and returns sanitized status only. Existing notification routes
are preserved unless `--replace-notifications` is explicitly supplied; absent
requested routes otherwise make the command fail rather than silently remove or
change routes. Use `--notify email` as an
additional argument only when both routes are intended. It does not delete or
pause checks. The current access policy requires the owner's temporary sudo
session for this command; no sudoers or SSH policy is changed by this work.
The API can create and configure checks, but creating a new ntfy integration
itself is not covered by this command.
