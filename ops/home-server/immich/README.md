# Immich supervision

Live stack: `/opt/immich` (`docker-compose.yml` from the upstream release, a host-specific `docker-compose.override.yml` and a secret `.env`; neither is tracked here).

Previously `immich.service` was `Type=oneshot` running `compose up -d` while all containers used `restart: "no"`. A crashed Immich container was never restarted. `immich.service` now follows the `media-arr` pattern: foreground compose, `--abort-on-container-exit`, `Restart=always`, and a WD mount guard.

## Deploy (owner-approved, sudo required)

```bash
sudo install -m 0644 ops/home-server/immich/docker-compose.logging.yml /opt/immich/
sudo cp /etc/systemd/system/immich.service /var/backups/immich.service.$(date +%s)
sudo install -m 0644 ops/home-server/immich/immich.service /etc/systemd/system/
sudo docker compose -f /opt/immich/docker-compose.yml -f /opt/immich/docker-compose.override.yml -f /opt/immich/docker-compose.logging.yml config -q
sudo systemctl daemon-reload && sudo systemctl restart immich.service
```

Verify: `curl -fsS http://127.0.0.1:2283/api/server/ping`, `docker ps` shows healthy, then `sudo docker kill immich_server` and confirm systemd restarts the project within about 30 seconds.

Rollback: restore the saved unit, `daemon-reload`, restart. Photo data and the database are not touched. Restarting briefly interrupts Immich.
