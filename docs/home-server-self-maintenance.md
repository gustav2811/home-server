# Home server self-maintenance (audit 2026-11-27)

Audit before a three-week absence. Read-only inspection over SSH with `sudo -n`.

## State found
- 23 containers up, 0 restarts, no OOM kills, 20 healthy. No Docker health check: `sabnzbd`, `bookkeep-app`, `flaresolverr`.
- Root SSD 37%, WD 47%. Daily unattended security upgrades work; automatic reboot is off.
- **Reboot pending** for `linux-image-7.0.0-44-generic`.
- `home-server-image-review.service` failed on 22 Nov: it exits 1 only when a registry comparison was unavailable (Sonarr). Changed images alone do not fail it.
- `immich-takeout-import.service` (one-off) failed 22 Nov with an Immich API 400 on `assets/copy`.

## Gaps and fixes
| Gap | Fix | Status |
| --- | --- | --- |
| Immich: `Type=oneshot` unit plus `restart: "no"` meant no crash recovery | `ops/home-server/immich/immich.service` (supervised, mount-guarded) | In repo, not deployed |
| Unbounded `json-file` logs on Immich, sabnzbd, bookkeep, ebooks | `immich/docker-compose.logging.yml`; sabnzbd, bookkeep, ebooks compose files still to capture | Immich in repo |
| Immich, sabnzbd, bookkeep, ebooks not in the health signal | Probes added to `media_application_checks` | In repo, not deployed |
| Mutable `:latest` tags (sabnzbd, media-arr images) | Pin by digest during a reviewed change | Open |
| Stacks missing from repo (sabnzbd, bookkeep, ebooks, gluetun) | Capture sanitized compose and units | Open |

## Devops agent design (last-resort responder)
- Separate non-root Linux user, SSH key restricted to Tailscale, not `gustav`.
- Sudoers allowlist: `docker compose` for `/opt/*/` projects, `systemctl restart|status` and `journalctl` for named units. No shell, no edits to sudoers or SSH, no reads of `/etc/home-server-*` credentials.
- Trigger: Healthchecks.io failure webhook or a timer. It follows `AGENTS.md`: never touch the collector spool, secrets or source assignments, and stop and notify the owner on anything irreversible.
