# Collector Sentry error reporting

Deployed image: `sha256:93b802ae2643f511e97572a273dd7fcdcf368546772fc77c847b0fd937b3020b`
(amd64; built locally and loaded onto Lenovo, not published to GHCR). This records
the historical deployment only. All future releases must use the tested `tapo-v*`
GHCR workflow and a published registry digest; local-image transfers are prohibited
by [AGENTS.md](../AGENTS.md#collector-image-releases-ghcr-required).

Enabled and verified on the Lenovo on 2026-10-22 in the existing Sentry project
`gustav2811/personal-finance-cloudflare`. Filter events by
`component:tapo-collector`; environment is `production`, release is the pinned image,
and `operation` identifies the failing collection/upload stage. The project's existing
high-priority issue email rule remains in effect; there is no new collector-specific
alert rule or external missed-heartbeat monitor.

- Host DSN file: `/etc/home-collector/sentry_dsn`, owned `root:10001`, mode `0640`.
  Compose passes its path through `SENTRY_DSN_FILE`. Never print or commit the value.
- Reports caught device/API, upload/network, receiver HTTP, malformed acknowledgement,
  and fatal CLI exceptions. Retry, backoff and quarantine behavior is unchanged.
- Stack traces, exception types and exception text are retained. Exception text is sent
  verbatim for debugging and may contain details supplied by the device library. Locals,
  source-line context, request data, breadcrumbs, user data and ambient contexts/extras
  are removed; device IDs and provider payloads are not attached as separate event data.
- Repeated operation/type errors are limited to one report per 15 minutes per process.
  Reporting is best-effort; absent/unreadable DSN or SDK failures do not stop collection.
- Sentry cannot report a powerless/offline host; local watchdog and status checks still matter.

A labeled smoke event was confirmed through the Sentry API. To repeat without touching SQLite:

```bash
ssh home-server 'sudo -n docker compose -f /opt/home-collector/compose.yaml --env-file /opt/home-collector/release.env exec -T collector collector sentry-test'
```

The command prints an event ID; confirm receipt in Sentry, since an ID alone does not
prove remote delivery. Pre-deployment Compose and release files are retained on the host
as `compose.pre-sentry-20261022.yaml` and `release.pre-sentry-20261022.env`.
