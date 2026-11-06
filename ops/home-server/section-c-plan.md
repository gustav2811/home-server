# Section C — Monitoring and actionable alerts

**Status:** C1 implementation prepared on a fresh feature branch from current
`origin/master` (`1d0a11406ffe619ce1271da8b3011e9ecccbade8`). No Lenovo
deployment, systemd change, Docker change, or Tailscale route change has been
made. C2 remains a separately staged follow-up.

## Delivery split

### C1 — Beszel observability (first)

Deliver the smallest useful monitoring deployment first: Beszel Hub and agent,
host and per-container metrics, persistent state on the internal SSD, and a
bounded Docker API proxy. Use Beszel's native authenticated dashboard. The
Hub listens only on `127.0.0.1:8090`; its planned private URL is
`https://home-server.tail26188d.ts.net:8443` after a separately coordinated
Tailscale Serve change.

The Hub and host-network agent run in a dedicated Compose project. The agent
connects outbound to `http://127.0.0.1:8090` over Beszel's authenticated
WebSocket and has `DISABLE_SSH=true`. The agent has no inbound listener, no
Docker socket, no privileged mode, no `CAP_SYS_ADMIN`, and SMART probing is
disabled. Hub password authentication stays enabled and container details/logs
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
- `GET /containers/json` with no query string
- `GET /containers/{12-64 hex ID}/stats?stream=0&one-shot=1`

Every other path and every non-GET method is rejected before the Docker socket
is contacted. Container inspect, logs, archives, exec, events, and lifecycle
endpoints are blocked. Tests run the proxy against a fake Unix socket, assert
that only the allowlisted requests reach it, and verify the rejected requests
never do. The C1 compose contract test also checks loopback binding,
authentication, disabled SMART, image digests, and the absence of a Docker
socket mount or privileged capability.

### C2 — Application health and Sentry alerting (follow-up)

Add version-controlled read-only host checks and Sentry Cron monitors. Read the
collector's bounded diagnostics endpoint instead of running `docker exec`.
Keep these statuses separate:

- collector diagnostics endpoint/process and internal tick;
- latest durable observation;
- latest cloud acknowledgement;
- collector offsite-backup verification and age;
- Home Assistant availability and its last successful verified backup;
- root filesystem free space and internal NVMe health.

A separate host heartbeat timer reports directly to the existing Sentry/email
route. It does not read collector diagnostics or depend on collector
availability. Backup success is reported only after the existing encrypted R2
round-trip verification completes. Maintenance success is reported only after
the job's post-run or post-reboot checks pass.

Initial thresholds for review are: collector internal tick 3 minutes,
observation age 10 minutes, cloud acknowledgement age 15 minutes, backup age 30
hours, and root free space below 15% or 20 GiB. Use a two-failure threshold for
transient checks. Confirm these against observed normal cadence before enabling
the monitors. Any NVMe probe is a separate, restricted systemd unit targeting
only the explicitly identified internal NVMe device. It must baseline the
existing error-log counter and unsafe-shutdown count; never alert on the known
historical values alone. If the privilege/device boundary cannot be kept
narrow, defer SMART monitoring and report the acceptance gap.

## Dashboard direction

The supplied screenshots are references for a later integration: a concise
health summary, readable service state rows, and a few useful trend views. They
are not a request to reproduce a dense all-in-one dashboard. C1 uses the native
Beszel interface. A custom status page or broader household dashboard is future
work after C2 defines stable health fields and thresholds.

At a glance in C1, Beszel provides current and historical host CPU, memory,
temperature, filesystem capacity, network, and per-container CPU, memory,
network, and status. C2 adds the distinctions Beszel cannot infer from process
metrics alone: collector tick vs observation freshness vs cloud acknowledgement,
verified backup age, and NVMe/kernel alert state. C2 reports these through the
existing Sentry/email route; it does not add a second alert provider.

## Files and IaC boundaries

C1 source is under `ops/home-server/monitoring/`:

- `compose.yaml` defines the isolated Hub and agent.
- `env/monitoring.env.example` is a sanitized template for the root-only host
  environment file.
- `docker_socket_proxy.py` and its systemd unit expose the narrow GET-only
  Docker API.
- `sysusers.d/` creates the proxy service account.
- `tests/` exercises the actual proxy method/path allowlist and checks the C1
  Compose contract and protected-file isolation.

C2 will add its health scripts, Sentry monitor definitions/sync procedure,
systemd units/timers, root-only secret-file instructions, and alert/recovery
checks in a follow-up. No Sentry credential or live token belongs in Git.

## Work sequence

1. **Read-only baseline captured (2026-11-06).** From the office, used the
   existing Tailscale SSH path with strict host-key verification. Serve mapped
   HTTPS `443` to `127.0.0.1:8123` and TCP `8766` to `127.0.0.1:8765`; there was
   no `8443` route. `systemctl --failed` returned no failed units. Uptime was
   about 14 days, available memory 5.8 GiB, and `/` on internal NVMe had 324 GiB
   available. Container state could not be read because `sudo -n` required
   unlock; privileged inspection stopped there. WD partitions/mounts and the
   hash job were not inspected.
2. **Build C1 in Git.** Keep its own Compose project and proxy service. Do not
   alter Home Assistant, collector, Docker, or Tailscale configuration. Pin
   reviewed images and persist only on the internal SSD.
3. **Validate and review the implementation PR.** Run the lightweight local
   proxy and Compose contract tests plus the protected-file regression check.
   Review the exact deployment and rollback commands. No service is deployed
   before both the PR and deployment procedure are reviewed.
4. **Coordinate private exposure.** If the `8443` Tailscale Serve route is
   still absent, coordinate that shared network change separately. Preserve the
   existing `443` and `8766` routes exactly; do not change them as part of C1.
5. **Deploy C1 only after review.** Install the proxy service, create the
   internal-SSD data directories, and start only the dedicated
   `home-server-monitoring` Compose project. Do not restart Docker, Home
   Assistant, Tailscale, or the collector.
6. **Verify after C1 deployment.** Check the new Hub and agent, validate an
   allowed proxy GET and rejected proxy routes, confirm current host/container
   metrics, re-check existing routes and critical services, and inspect root
   health with non-intensive read-only commands. Report anything that could
   affect the WD migration in the task chat.
7. **Implement and review C2 separately.** C2 must use the documented
   diagnostics interface and Sentry/email route, keep host heartbeat independent
   from the collector, and add bounded checks with state-transition alerting.

## Explicit exclusions

- No reads, writes, scans, mounts, format changes, SMART queries, or tests on
  either WD partition; do not inspect or interrupt the hash job.
- No reboot and no restart or configuration change to Docker, Home Assistant,
  Tailscale, or the collector as part of this implementation PR.
- No Tailscale Serve change before review and coordination; no public exposure.
- No monitoring data, database, or history on the WD disk while its layout is
  temporary.
- No custom frontend in C1; no privileged SMART access in the Beszel agent.
- No production deployment as part of this PR.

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
- [Sentry Cron monitors](https://docs.sentry.io/product/crons/) (C2).
