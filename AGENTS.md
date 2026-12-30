# Agent map

Lenovo home server and Tapo collector. Read `docs/home-collector/README.md` and `ARCHITECTURE.md` before changing anything. The receiver, `source-rpc`, Supabase migrations and dashboard live in the finance repo; do not duplicate them here.

## Collector image releases: GHCR required

- Every agent must publish production collector images through the repository's `.github/workflows/tapo.yml` release workflow. Commit and push the source, create a unique `tapo-v*` release tag on that commit, and wait for the workflow's tests and linux/amd64 image publication to succeed.
- Deploy only `ghcr.io/gustav2811/tapo-collector@sha256:<published digest>`, using the digest recorded by the successful workflow. Pull that exact reference on the Lenovo before replacing the container. Record the source commit, workflow run, registry digest and previous release for rollback.
- Never deploy a local build, bare `sha256:` image ID, mutable tag or `latest`. Never transfer images with `docker save`/`docker load`, SCP, SSH streams or tar archives. Local builds are for testing only. A previous local-image deployment is historical state, not permission to repeat it.
- If GHCR publication, authentication or pulling fails, stop the deployment and report the blocker. Do not bypass GHCR. An exception requires an explicit user instruction authorizing that specific alternative.
- Preserve the existing collector identity, SQLite spool, secrets and source assignments. Follow the current backup/watchdog runbook, then verify container health, fresh durable observations and cloud acknowledgements after replacement; verify Sentry receipt when changing reporting.

## Tapo rollout

- For current deployed status, access instructions, canonical source assignments, and operations, read `docs/home-collector/README.md` and `docs/home-collector/ARCHITECTURE.md` first. These deployment records supersede older commissioning/status statements in the PRDs and delivery notes.
- Do not infer new source authority from code, migrations, or deployments; any further Tapo authority change requires an explicit qualified cutover.
- Tapo collection is read-only: no relay, bulb, reset, reboot or schedule setters.
- Never commit credentials, enrolled hardware IDs, SQLite spools or diagnostic captures.
- Treat the active Lenovo collector and its canonical assignments as production state; inspect before changing collector enrollment, receiver configuration, or source assignments.

## Home telemetry infrastructure

For the deployed Lenovo/Tapo collector, cloud ingest, host access, canonical cutover, systemd timers, encrypted R2 backups, operations, and recovery, read [`docs/home-collector/README.md`](docs/home-collector/README.md) and [`docs/home-collector/ARCHITECTURE.md`](docs/home-collector/ARCHITECTURE.md) before making changes. Never read or commit production secrets.

### Remote agent access

The Lenovo Ubuntu server is reachable from the owner's Mac using the existing SSH configuration:

- Run every `ssh home-server` command from the user's home directory (`cd ~`), not from the repository directory, so the user-level SSH configuration applies.
- Connect with `ssh home-server` as Linux user `gustav`, authenticated by the existing SSH key. This is the direct route and works on the home LAN. Try it first.
- If the direct route fails (timeout, no route, host unreachable), the owner is away from home. Retry through Tailscale by adding the options below to the same command. Use the direct route again whenever it works.
- A direct-route `No route to host` while the owner is at home can be macOS Local Network permission not yet granted to the app running the agent. Ask the owner to allow it (System Settings > Privacy & Security > Local Network) before assuming they are away.
- Work as the unprivileged user by default; do not connect as root.
- The host uses classic `sudo.ws` with a global per-user sudo timestamp and a 10-minute inactivity timeout. Successful privileged commands refresh the timestamp, which is shared across SSH sessions for `gustav`.

The owner may unlock sudo in a separate Mac terminal by running:

```bash
ssh -tt home-server 'sudo -v'
```

When the owner is away from home, they unlock sudo through Tailscale instead:

```bash
ssh -tt -o HostName=home-server.tail26188d.ts.net -o HostKeyAlias=192.168.10.78 home-server 'sudo -v'
```

The same `-o HostName=... -o HostKeyAlias=...` options apply to every agent command, for example:

```bash
ssh -o HostName=home-server.tail26188d.ts.net -o HostKeyAlias=192.168.10.78 home-server 'sudo -n systemctl list-timers --all'
```

Run both from `~`. The owner enters the Linux password directly. **Always use `sudo -n` for privileged commands from an agent.** If it fails, stop privileged work and tell the owner to unlock sudo; do not retry repeatedly, request or handle the password, or work around the authentication. To revoke the cached elevation, the owner can run `ssh home-server 'sudo -K'` (or its Tailscale form).

Agents may perform ordinary, in-scope server administration while the owner's temporary sudo session is active. Use least privilege and inspect before modifying. Do not change sudoers or SSH authentication to bypass an expired session. Do not wipe disks, replace the OS, revoke remote access, or perform irreversible recovery unless the task explicitly calls for it. The repository's remote-access policy does not change local Codex sandbox or command-approval settings.

Use absolute paths for Docker Compose operations because `/opt/home-collector` is not accessible to the ordinary user. The deployment README has the full operations runbook; these are common checks:

```bash
ssh home-server 'sudo -n docker compose -f /opt/home-collector/compose.yaml --env-file /opt/home-collector/release.env ps'
ssh home-server 'sudo -n docker compose -f /opt/home-collector/compose.yaml --env-file /opt/home-collector/release.env exec -T collector collector status --json'
ssh home-server 'sudo -n systemctl list-timers --all'
```

Preserve the SQLite database, pending batches, and quarantined batches. Never print or copy Tapo passwords, HMAC signing keys, R2 credentials, or private encryption keys into logs, chat, or repository files. After authorized service or configuration changes, verify collector health, durable observations, and cloud acknowledgements. This SSH workflow can be shared by agents running on the owner's Mac; do not create separate Linux accounts just for agents.

## Web access for agents on the server

Agents on the server open web pages only through the shared browser (`web`, or `web mcp`). Don't give an agent its own browser, Cloudflare key or scraper. How to add an agent, and how to choose its sites: [`docs/home-server-agent-web.md`](docs/home-server-agent-web.md).

## Finance repo contract

- The receiver (`apps/telemetry-cloudflare`), `libs/source-rpc`, the `tapo_*` Supabase migrations and the dashboard utilities pages live in `gustav2811/personal-finance` (`~/code/personal/investments`). Paths to them in these docs refer to that repo.
- The wire protocol is guarded by `apps/tapo-collector/tests/test_wire_contract.py` and its golden fixture, which must stay byte-identical to `apps/telemetry-cloudflare/fixtures/native-collector-v1.signed.json` in the finance repo. Change both in the same coordinated pair of PRs.
- The finance-data backup script moved to the finance repo (`tools/finance-data/backup-mac.py`). It writes to this server's `home-collector-backups` R2 bucket, so keep that bucket and the shared R2 budget guard in mind when changing either side.
