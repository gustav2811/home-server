# Home collector read-only diagnostics

Status: proposed feature spec. No host or collector changes are included here.

## Outcome

Allow an authorized Codex environment to read a small, current operational
summary from `home-server` over its existing Tailscale connection. This should
answer whether the collector is alive, collecting, backing up and delivering
telemetry without granting shell, Docker, SQLite or device-control access.

The current environment can make HTTP/HTTPS requests to the exact Tailscale IP
`100.65.165.88` through its egress proxy. Its TCP access grants are empty, so
SSH and other raw TCP connections are out of scope. The address is configuration,
not a permanent identity; update the environment allowlist if the Tailscale IP
changes. The environment does not use Tailscale MagicDNS, so the first version
must have a tested numeric-IP request path.

## Existing behavior and boundaries

- `collector status --json` already reads the local SQLite outbox and reports
  collection freshness, cloud acknowledgements, queue/quarantine counts, disk
  use, time synchronization and off-device backup state.
- The collector runs as UID/GID `10001:10001` with a read-only root filesystem;
  its SQLite spool is mounted at `/data`.
- The collector currently publishes no ports. Keep it that way. Do not mount
  the Docker socket or give the collector or observer a Docker-group-equivalent
  privilege.
- Sentry already carries sanitized exception types and stack traces. This
  feature does not expose raw Docker logs, exception messages, request data or
  local device addresses.
- Tailscale remains management-only. Collection, uploads and local recovery
  must continue when Tailscale or this diagnostics feature is unavailable.
- This feature does not change Tuya/ISMRT authority, collection schedules,
  uploads, the SQLite spool, device behavior or production cutover state.

## Proposed design

Add a host-side, unprivileged diagnostics service that serves an allowlisted
status snapshot over HTTP. The collector creates a reduced snapshot atomically
in a dedicated host directory; the service reads only that snapshot. Expose the
service to the tailnet through Tailscale Serve (or an equivalent private
Tailscale HTTP proxy), with no public listener. The Codex environment reaches
the numeric Tailscale IP through its HTTP proxy and the exact-IP egress allowlist.

Suggested components:

1. **Snapshot producer:** the collector derives a versioned, secret-free
   diagnostic snapshot from the same `Outbox.status()` data used by
   `collector status --json`. Write by temporary file plus atomic rename at
   most once per minute and after a collection/upload state transition.
2. **Snapshot directory:** create `/run/home-collector/diagnostics` at boot
   with owner UID `10001`, a dedicated read-only observer group, setgid
   inheritance and least-privilege modes. Mount only this directory into the
   collector. The observer must not be able to traverse `/data`, read the
   SQLite database, or access `/etc/home-collector`.
3. **HTTP service:** run a small host service as a dedicated unprivileged user.
   Bind it to loopback only (suggested local port `8765`). It reads only the
   snapshot file; it has no shell execution, Docker socket, SQLite access,
   secrets, or collector configuration access.
4. **Tailnet exposure:** publish only this HTTP service over Tailscale. The
   Tailscale policy must allow the Codex environment device to reach
   `home-server` on this diagnostics service only. Do not grant the whole
   tailnet, subnet routes, SSH, Cockpit, or other host ports for this feature.

The exact Tailscale Serve command and URL form must be verified against the
installed Tailscale version. Do not assume MagicDNS resolution in the Codex
environment. The environment-side HTTP allowlist already contains
`100.65.165.88`; that rule allows HTTP/HTTPS requests to this one host, not SSH.

## HTTP contract

The service exposes only these read-only routes:

| Method | Path | Behavior |
| --- | --- | --- |
| `GET` | `/healthz` | Returns a small liveness response for the diagnostics service. This does not claim that the collector is healthy. |
| `GET` | `/v1/status` | Returns the latest valid collector snapshot and its freshness. |

All other paths return `404`; non-GET methods return `405`. Disable directory
listing, CORS, request bodies, debug pages and server version banners. Return
`Cache-Control: no-store`; cap the response at 16 KiB. The endpoint must not
support restart, retry, reconciliation, configuration, log download, SQL,
device query or any other mutation/command operation.

Example response shape (field names may be adjusted during implementation, but
the allowlist and semantics are required). V1 is host-level; do not include
per-device rows, even with aliases. `last_internal_tick`, durable observation
time and cloud acknowledgement time are separate signals and must not be
collapsed into one overall `healthy` flag.

```json
{
  "schema_version": 1,
  "generated_at": "2026-10-23T05:30:00Z",
  "freshness": "current",
  "collector": {
    "version": "published-image-digest-or-version",
    "last_internal_tick": "ok",
    "latest_durable_observation_at": "2026-10-23T05:29:00Z",
    "last_cloud_acknowledgement_at": "2026-10-23T05:29:01Z"
  },
  "delivery": {
    "pending_batches": 0,
    "quarantined_batches": 0,
    "oldest_pending_age_seconds": 0
  },
  "storage": {
    "spool_bytes": 1234,
    "spool_utilization": 0.01,
    "disk_free_bytes": 123456789
  },
  "host_checks": {
    "time_sync": "synchronized",
    "offdevice_backup": "verified",
    "offdevice_backup_age_seconds": 3600
  }
}
```

### Freshness and failure semantics

- A snapshot no older than 180 seconds is `current`. Reject timestamps too far
  in the future as invalid rather than treating them as fresh.
- An older snapshot is returned with `freshness: "stale"`; do not present it
  as current collector health.
- Missing, malformed or unsupported snapshots return `503` from `/v1/status`
  with a fixed, non-sensitive error code. Do not fall back to reading SQLite
  or running a command in response to a request.
- `GET /healthz` reports only whether the HTTP process is alive. It may return
  `200` while `/v1/status` reports stale or unavailable data.
- Preserve explicit `unknown` values for time sync and backup status. Unknown
  is not success. A current collector tick is separate from fresh device data
  and successful cloud acknowledgement.

## Data allowlist and privacy

Include only the fields in the example response. Do not return enrolled device
IDs, LAN IPs, credentials, DSNs, config contents, SQLite rows, raw
observations, user data, exception messages, request URLs, stack traces or raw
logs. Use Sentry for exception detail.

If a diagnostic value can contain arbitrary text (for example
`offdevice_backup_error`), map it to a fixed error category or omit it. Never
reflect request headers, query parameters or caller-provided strings into the
response. Do not add an application bearer token unless it can be stored and
sent securely over verified HTTPS; Tailscale reachability alone is not a reason
to put a token in the URL or expose it through an HTTP proxy.

## Access and threat model

- Network boundary: Tailscale policy allows only the Codex environment device
  to reach the diagnostics service on `home-server`. Match the device or a
  dedicated tag, not every device owned by the user's account.
- Service boundary: bind the HTTP process to loopback; expose it only through
  private Tailscale Serve. Do not use Funnel, router port forwarding, public
  DNS, or a listener on all host interfaces.
- Privilege boundary: the HTTP process runs non-root and can read only the
  snapshot directory. It cannot invoke a shell, use Docker, inspect config or
  access the spool.
- Failure boundary: stopping Tailscale, the HTTP service or snapshot writer
  cannot stop or alter collection and uploads.
- The existing host SSH/Cockpit owner-management policy remains unchanged.
  This endpoint is not a host login and cannot administer or restart the host
  or collector.

## Acceptance criteria

1. The collector writes a valid atomic snapshot while running; concurrent reads
   never see partial JSON. Snapshot production failure does not interrupt
   collection or uploading.
2. A request from the authorized Codex environment reaches
   `http://100.65.165.88:<configured-port>/healthz` and `/v1/status` through the
   inherited HTTP proxy with TLS/proxy verification unchanged. Record the actual
   port/path only after testing it; the numeric-IP route must work without
   MagicDNS.
3. A non-authorized tailnet device cannot reach the service. No route is
   available from the public Internet or ordinary LAN interfaces.
4. Verify `GET` behavior, `404`/`405` behavior, response-size limit, no-store
   cache header, stale snapshot reporting and the `503` missing/corrupt snapshot
   response.
5. Review a captured response and confirm it contains no secrets, device IDs,
   device IPs, raw exception text, payloads or raw logs.
6. Prove the service has no Docker socket, SQLite or configuration mount and
   cannot restart or mutate the collector. Stop the diagnostics service and
   confirm collection/upload behavior is unaffected.
7. Reboot the host and verify snapshot production, Tailscale exposure and
   freshness recovery without interactive login. Verify these operations
   separately; Tailscale `Connected` alone is not endpoint readiness.
8. Keep host commissioning gates from `docs/home-collector-prd.md` and
   `apps/tapo-collector/README-operations.md`; this feature does not qualify
   unattended host operation or production authority.

## Implementation and deployment notes

This may require a collector change to produce the snapshot and a host unit to
serve it. If collector code or its image changes, follow the repository's
GHCR-only release workflow and deploy the published image by digest. Do not
deploy a local image or change the collector's enrollment, SQLite spool,
secrets, source assignments or authoritative source configuration.

Document the host service, snapshot directory ownership/modes, Tailscale Serve
configuration, exact environment URL, ACL, rollback and verification in the
home-collector operations runbook. Keep any API port, host IP and path
configurable; the example IP is the current tailnet address, not a permanent
constant.

Related docs: [Home collector PRD](home-collector-prd.md),
[collector operations](../apps/tapo-collector/README-operations.md),
[collector Sentry reporting](home-collector-sentry.md).
