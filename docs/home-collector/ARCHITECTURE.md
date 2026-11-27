# Home Collector — architecture cheat sheet

> **Current deployment snapshot: 2026-10-22.** This is Markdown with a native Mermaid diagram; it is not an image. For full commands, safety notes and source locations see [`README.md`](./README.md).

## End-to-end data flow

```mermaid
flowchart LR
    subgraph LAN["Home LAN - Tapo devices"]
        P110["Bianca P110"]
        B1["L530 bulb 1"]
        B2["L530 bulb 2"]
    end

    subgraph HOST["Lenovo home-server - Ubuntu 26.04.1 LTS"]
        COL["Docker collector<br/>lenovo-home-server-01"]
        DB[("SQLite durable spool<br/>/var/lib/home-collector/collector.sqlite3")]
        TIMER["systemd timers<br/>watchdog / time sync / 06:00 backup"]
        BK["Online SQLite snapshot<br/>tar + age encrypt"]
        COL --> DB
        TIMER -.-> COL
        TIMER -.-> BK
        DB --> BK
    end

    subgraph CLOUD["Cloud telemetry"]
        CF["Cloudflare Worker<br/>investments-telemetry-mac-acceptance"]
        SB[("Supabase finance-data<br/>consumption schema")]
        CAN["public.canonical_daily_energy_v1"]
        DASH["Household utilities dashboard"]
        CF -->|"ingest_tapo_batch_v1"| SB
        SB --> CAN --> DASH
    end

    subgraph RECOVERY["Off-site recovery"]
        R2[("Cloudflare R2 private bucket<br/>home-collector-backups")]
        MAC["Mac<br/>private age identity<br/>SQLite restore test"]
        R2 -->|"download + decrypt"| MAC
    end

    P110 -->|"read-only Tapo LAN API"| COL
    B1 -->|"device usage"| COL
    B2 -->|"device usage"| COL
    COL -->|"signed HMAC/HTTPS batches"| CF
    BK -->|"encrypted archive via rclone"| R2
```

## Five facts to remember

1. **Collector host**: Lenovo at `192.168.10.78` (`home-server`), Tailscale `100.65.165.88`; Docker collector runs as UID `10001` and has no published ports.
2. **Spool**: `/var/lib/home-collector/collector.sqlite3`; do not delete it to fix telemetry or restore problems.
3. **Cloud chain**: `Cloudflare mac-acceptance Worker` (legacy name, now used for Lenovo) → Supabase `finance-data` → `public.canonical_daily_energy_v1` → dashboard.
4. **Bianca cutover**: Tuya history canonical until 2026-10-16; 2026-10-17 partial transition not canonical; Tapo P110 canonical from **2026-10-18 00:00 SAST**. Both bulbs are enrolled and uploading, not newly declared canonical.
5. **Backups**: `backup-r2.sh` snapshots and encrypts with **age public recipient**, uploads to private R2 bucket at about **06:00 SAST daily**. Only Mac has the private age key; a real archive was decrypted and passed SQLite integrity check on 2026-10-22.

**Collector releases:** agents must use the tested `tapo-v*` GHCR workflow and deploy
`ghcr.io/gustav2811/tapo-collector@sha256:<published digest>`. Never transfer local
images to the Lenovo. See [release policy](./README.md#collector-image-releases-ghcr-required).

## Where to look

| Area | Entry point |
|---|---|
| Host Compose and image | `/opt/home-collector/compose.yaml`, `release.env` |
| Host Tapo/upload configuration | `/etc/home-collector/config.json` (never publish related secret files) |
| Data spool | `/var/lib/home-collector/collector.sqlite3` |
| Backup script | `/opt/home-collector/backup-r2.sh` (**host-only**) |
| Backup config | `/etc/home-collector/backup.env` |
| Scheduled host services | `/etc/systemd/system/home-collector-{watchdog,time-sync,backup}.{service,timer}` |
| R2 client credentials | `/root/.config/rclone/rclone.conf` (**secret, mode 0600**) |
| Mac recovery identity | `~/.config/home-collector/identity.txt` (**private**) |
| Collector source | `apps/tapo-collector/` |
| Worker source | `personal-finance:apps/telemetry-cloudflare/` |
| Database schema changes | `personal-finance:supabase/migrations/20261018*_tapo_*.sql` |
| Utilities frontend | `personal-finance:apps/dashboard/features/utilities/` |

## Quick checks (Lenovo, any directory)

```bash
sudo docker compose -f /opt/home-collector/compose.yaml --env-file /opt/home-collector/release.env ps
sudo docker compose -f /opt/home-collector/compose.yaml --env-file /opt/home-collector/release.env exec -T collector collector status --json
systemctl list-timers --all | grep home-collector
systemctl show home-collector-backup.service --property=Result --value
sudo rclone lsl r2backup:home-collector-backups
```

## Operations decision tree

```mermaid
flowchart TD
    START["Telemetry seems stale"] --> CON{Collector container healthy?}
    CON -->|No| LOG["Check Docker status, internal loop logs and watchdog"]
    CON -->|Yes| AGE{Recent durable observation?}
    AGE -->|No| LAN["Check device LAN IPs, Tapo auth, local clock"]
    AGE -->|Yes| PEND{Pending batches increasing?}
    PEND -->|Yes| CLOUD["Check Cloudflare receiver, HMAC, WAN, last cloud ACK; retain SQLite"]
    PEND -->|No| READ["Check Supabase ingested records, canonical assignment and dashboard query"]
    LOG --> SAFE["Avoid deleting spool or blind collector-id reset"]
    LAN --> SAFE
    CLOUD --> SAFE
```

**Not yet automated:** R2 retention pruning, regular full host-restore exercise, optional local network isolation. These are deliberately deferred for a small home server, not unknown prerequisites for keeping telemetry running.
