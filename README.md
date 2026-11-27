# home-server

Lenovo Ubuntu home server and the Tapo energy collector that runs on it.

- `apps/tapo-collector`: read-only Tapo collector (Python), released as `ghcr.io/gustav2811/tapo-collector` via `.github/workflows/tapo.yml` (`tapo-v*` tags).
- `ops/home-server`, `ops/homeassistant`: host configuration, systemd units, backups, media stack, monitoring.
- `docs/home-collector/`: deployed status, access and operations. Start with `README.md` and `ARCHITECTURE.md`.

## Finance repo contract

The cloud side lives in the finance repo (`gustav2811/investments`, formerly the monorepo): the Cloudflare receiver `apps/telemetry-cloudflare`, `libs/source-rpc`, the `tapo_*` Supabase migrations and the dashboard utilities pages. Paths in these docs prefixed `personal-finance:` refer to that repo. The collector talks to the receiver only through the signed HTTP batch protocol; keep any protocol change versioned and coordinated across both repos.
