# Section C — Monitoring and actionable alerts

**Status (2026-11-07):** C1 is deployed and verified on the Lenovo from the
reviewed IaC. The Hub and agent image digests, active private 8443 route, and
rollout checks are recorded in [`ops/home-server/README.md`](README.md). The
existing Tailscale 443 and 8766 routes remain unchanged. C2 was staged from
commit `8ddf612` and its four timers were enabled later on 2026-11-06 after
owner approval. Sentry's six C2 Cron monitors remain disabled because the
organization's 1/1 monitor allowance is full; no C2 check-ins are recorded.
The five other C2 signals run local checks without working external Sentry
alerts. The independent host heartbeat now uses Healthchecks.io. The separate
WD backup freshness check also uses Healthchecks.io and its ntfy failure and
recovery notifications were confirmed on the owner's phone.
The Sentry rollout below is historical. See the
[ntfy migration plan](ntfy-migration-plan.md) for the staged cutover and
acceptance gates.

## Delivery split

### C1 — Beszel observability (first)

Deliver the smallest useful monitoring deployment first: Beszel Hub and agent,
host and per-container metrics, persistent state on the internal SSD, and a
bounded Docker API proxy. Use Beszel's native authenticated dashboard. The Hub
listens only on `127.0.0.1:8090`; its working private URL is
`https://home-server.tail26188d.ts.net:8443` through the coordinated,
tailnet-only Tailscale Serve route.

The Hub and host-network agent run in a dedicated Compose project. The agent
connects outbound to `http://127.0.0.1:8090` over Beszel's authenticated
WebSocket and has `DISABLE_SSH=true`. The agent has no inbound listener, no
Docker socket, no privileged mode, no `CAP_SYS_ADMIN`, and no raw disk access.
Separate restricted host probes supply SMART snapshots to the agent; see
[the deployed SMART bridge](monitoring/beszel-smart.md). Hub password authentication stays enabled and container details/logs
stay disabled.

Beszel's documented local Unix-socket mode was evaluated. It shares a socket
directory between Hub and agent and is useful when the Hub needs to reach a
local agent. For this host-network agent, an outbound WebSocket to the loopback
Hub avoids that extra shared socket and permits disabling the agent listener
entirely.

The proxy is a small systemd service bound to `127.0.0.1:2375`. It connects to
`/var/run/docker.sock` as a dedicated user in the Docker group, but only
forwards these exact Beszel requests:

- `GET /version`
- `GET /info` with only `OperatingSystem` and `KernelVersion` returned to the agent
- `GET /containers/json` with no query string
- `GET /containers/{12-64 hex ID}/stats?stream=0&one-shot=1`

Every other path and every non-GET method is rejected before the Docker socket
is contacted. Container inspect, logs, archives, exec, events, and lifecycle
endpoints are blocked. The Docker `/info` response is reduced to the two fields
the pinned agent uses for its host summary; daemon labels, IDs, plugins, and
other metadata are discarded. Unit tests use a fake Docker Unix socket, assert
the allowed requests reach it, and verify rejected requests do not. An opt-in
integration test runs the digest-pinned Beszel agent against the same proxy and
a disposable Docker API fixture; it fails on any unexpected denied request.
The Compose contract checks loopback binding, authentication, the SMART bridge,
image digests, and the absence of a Docker socket mount or privileged
capability.

Beszel uses `/var/lib/beszel-agent`, the agent's existing bind mount on the
internal root filesystem, for filesystem metrics. That gives `statfs` the
Lenovo's root filesystem capacity without mounting the host root or nested WD
mounts into the container. Deployment must compare dashboard capacity to
`df -h /` and confirm the source matches `/` before calling C1 complete.

### C2 — Application health and Sentry alerting (historical implementation)

Version-controlled checks read the collector's bounded diagnostics endpoint
instead of running `docker exec`. Separate Sentry monitors cover applications,
data freshness, backups, storage, maintenance state, and host heartbeat. The
monitored signals are:

- collector diagnostics endpoint/process and internal tick;
- latest durable observation;
- latest cloud acknowledgement;
- collector offsite-backup verification and age;
- Home Assistant availability and its last successful verified backup;
- root filesystem free space and internal NVMe/kernel health;
- whether a recorded maintenance window is aborted or exceeds six hours.

The host heartbeat timer sends a check-in directly to Sentry without reading
collector diagnostics or depending on collector, Home Assistant, or Docker.
Scheduled checks use a two-failure issue threshold. The existing Sentry DSN is
passed to the unprivileged service through systemd `LoadCredential`; no Sentry
token or DSN enters Git or a process argument. Do not send real failure
check-ins or alter Sentry routing during implementation. The owner explicitly
authorized one safe maintenance check-in pair for SDK verification; it returned
locally but did not create a monitor because its configuration was unscheduled.
Maintenance is therefore observed through the five-minute health monitor.
Confirm the existing email route before enabling the timers.

Collector backup health comes from the diagnostics snapshot, which is marked
verified only after the existing encrypted R2 copy is downloaded and compared.
Home Assistant backup freshness uses the existing systemd service's successful
exit and its round-trip verification behavior. The checker suppresses the
short HA HTTP outage only while that service is active. Maintenance start
records an in-progress window on the internal SSD. The scheduled maintenance
monitor stays healthy for six hours, then reports an error if the window is
still open; explicit aborts also report an error. Completion runs the same
post-run checks and clears the state only if every check passes. The record
persists across reboot, while the independent heartbeat continues to cover a
host that does not return.

Initial thresholds are collector tick 3 minutes, observation age 10 minutes,
cloud acknowledgement age 15 minutes, backup age 30 hours, and root free space
below 15% or 20 GiB. These must be checked against normal cadence before
enabling alerts.

The C2 SMART probe is a separate, narrowly sandboxed systemd template with a
closed device policy, one read-only device allowlist entry, and `CAP_SYS_ADMIN`
only in that isolated probe. It first resolves `/`'s backing block-device
sysfs path and refuses to call `smartctl` unless the selected controller
matches. The sample baseline records zero media errors, the historical 13,565
error-log entries, and 62 unsafe shutdowns. A deployment must reconcile those
values with the current controller before enabling its timer. Kernel checks
read only the recent journal window filtered to that same controller. If the
privilege or device boundary cannot be kept narrow, defer SMART monitoring and
report the acceptance gap. The general Beszel agent retains `SMART_DEVICES=""`
and receives no SMART capability. A separately reviewed snapshot adapter for
the native Beszel SMART page is described in
[monitoring/beszel-smart.md](monitoring/beszel-smart.md); it retains the
agent's no-device, no-capability boundary.

### Dashboard direction

The supplied screenshots are references for a later integration: a concise
health summary, readable service rows, and a few useful trend views. C1 uses
Beszel's native interface; a custom frontend is future work after C2 defines
stable health fields and thresholds.

At a glance, C1 provides current and historical host CPU, memory, temperature,
filesystem capacity, and network, plus per-container CPU, memory, network, and
state. C2 adds collector tick vs observation freshness vs cloud
acknowledgement, verified backup age, and NVMe/kernel alert state through the
existing Sentry/email route. It does not add a second alert provider.

## Files and IaC boundaries

C1 source is under `ops/home-server/monitoring/`: `compose.yaml`, the
sanitized env example, `docker_socket_proxy.py`, the proxy systemd unit,
`sysusers.d/`, and local/opt-in integration tests.

C2 source is under the same directory:

- `home_server_monitor.py` implements bounded Home Assistant/collector checks,
  timestamp checks, backup freshness, root capacity, Sentry check-ins, and
  maintenance start/completion.
- `nvme_probe.py` checks only the selected root NVMe controller and writes a
  small sanitized status file under `/run`.
- `kernel_health.py` checks the recent journal window filtered to the selected
  controller and emits a sanitized status file.
- `systemd/`, `sysusers.d/`, and `tmpfiles.d/` contain monitor and heartbeat
  services, maintenance commands, and isolated root probes.
- `health.env.example` provides thresholds; `requirements.lock` hash-pins the
  Sentry SDK runtime.
- `tests/` covers threshold behavior, SMART boundaries, timer independence,
  protected files, and a pinned-agent run against a disposable fake Docker API.

No Sentry credential, live token, SMART capture, or diagnostics capture belongs
in Git.

## Work sequence

1. **Read-only baseline captured (2026-11-06).** From the office, used the
   existing Tailscale SSH path with strict host-key verification. Serve mapped
   HTTPS `443` to `127.0.0.1:8123` and TCP `8766` to `127.0.0.1:8765`; there was
   no `8443` route. `systemctl --failed` returned no failed units. Uptime was
   about 14 days, available memory 5.8 GiB, and `/` on internal NVMe had 324 GiB
   available. Container state could not be read because `sudo -n` required
   unlock; privileged inspection stopped there. WD partitions/mounts and the
   hash job were not inspected.
2. **Build the minimal C1 IaC (complete).** Kept a dedicated Compose project
   and proxy service, pinned images, and persisted state only on the internal
   SSD. Did not alter Home Assistant, collector, or Docker configuration.
3. **Validate the C1 API integration locally (complete).** The reviewed local
   suite passed 35 tests, including the opt-in pinned-agent fixture test against
   a local Docker context. The live proxy allowlist checks also passed.
4. **Review the C1 PR and deployment procedure (complete).** The C1
   implementation and procedure were reviewed before production deployment.
5. **Deploy C1 (complete, 2026-11-06).** Created the Beszel account, stored its
   key and token in the root-only env file, and started the Hub, proxy, and
   agent. Authenticated dashboard access and the agent connection were verified.
6. **Coordinate private exposure (complete).** After owner coordination, added
   the tailnet-only `8443` Serve route to the Hub. Existing `443` and `8766`
   routes remained unchanged.
7. **Verify C1 after deployment (passed, 2026-11-06).** Checked allowed and
   rejected proxy requests, host/container metrics, critical services,
   available memory, and `df -h /`. No failed units, unexpected restarts, WD
   access, or migration-impacting conditions were observed.
8. **C2 staged; Sentry acceptance failed.** The root controller and SMART
   baseline are verified, the C2 units pass `systemd-analyze verify`, and the
   read-only health checks pass. Sentry had no available Cron monitor seats;
   its C2 definitions remain disabled with no recorded check-ins, and the
   existing email workflow has no Cron-monitor source. The timers were enabled
   later by owner approval, but the Sentry alerts remain unavailable. The ntfy
   migration plan governs the replacement notification path.

## Explicit exclusions

- No reads, writes, scans, mounts, format changes, SMART queries, or tests on
  either WD partition; do not inspect or interrupt the hash job.
- The C1 rollout did not reboot the Lenovo or restart Docker, Home Assistant,
  Tailscale, or the collector.
- The C1 8443 route was added after owner coordination and remains tailnet-only;
  no public exposure was enabled. Preserve 443 and 8766 and coordinate any
  future shared network change.
- No monitoring data, database, or history on the WD disk while its layout is
  temporary.
- No custom frontend in C1; no privileged SMART access in the Beszel agent.
- C1 is deployed and recorded in the operations README. C2 timers are enabled,
  but Sentry ignores the C2 check-ins. Do not treat C2 as operational; follow
  the ntfy migration plan for replacement alerting and acceptance.

## References

- [Home server product map](../../docs/home-server-product-map.md), Sections C
  and E.
- [Home server operations baseline](README.md) and
  [collector deployment/operations](../../docs/home-collector/README.md).
- [Beszel agent installation](https://beszel.dev/guide/agent-installation),
  [security guidance](https://beszel.dev/guide/security), and
  [environment variables](https://beszel.dev/guide/environment-variables).
- [Beszel SMART monitoring](https://beszel.dev/guide/smart-data) (C2 boundary
  only; SMART stays disabled in the general agent).
- [Sentry Python Cron monitors](https://docs.sentry.io/platforms/python/crons/) and the
  [Sentry Python 2.74.0 release](https://github.com/getsentry/sentry-python/releases/tag/2.74.0).
