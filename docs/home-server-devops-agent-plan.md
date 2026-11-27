# Devops agent on the home server: scope and plan

Status: **plan, nothing implemented.** Decisions below were taken with the owner on 2026-11-27. Owner is away about 3 weeks starting in 2 weeks, with limited remote access.

## Goal
A last-resort responder: a Claude Code session on the Lenovo that wakes on alerts (and weekly), diagnoses, applies a **bounded** set of fixes, and reports. Deterministic self-healing stays the first line (`self-heal`, systemd supervision, watchdogs). The agent only handles what those cannot.

## Decisions
| Topic | Decision |
| --- | --- |
| Authentication | Subscription login (owner's choice). |
| Trigger | On alert, plus a weekly read-only review. |
| Autonomy | Level B: diagnose, restart, roll back and edit config, under strict written guidance. |
| Reporting | ntfy push plus a written per-incident log on the server. |

## Risks to resolve before building
1. **Subscription login can expire unattended.** A headless server cannot re-login remotely. Mitigation: log in once as the agent user, record expiry behaviour, add a daily `claude auth` health probe that pings the existing Healthchecks route as a distinct failing signal, and keep API-key fallback documented. If login lapses, deterministic self-heal still runs and the owner is alerted.
2. **Level B is powerful with no human present.** Strictness comes from three layers, not instructions alone: Linux permissions, a sudoers allowlist with wrapper scripts, and a written runbook the agent is told to follow. Instructions are the weakest layer, so the first two must hold even if the agent misbehaves.
3. **Egress.** The server reached `api.anthropic.com` (HTTP 404 root response, so reachable). Confirm the UFW outbound policy and any per-user restrictions keep it reachable after reboot.
4. **Prompt injection through logs.** Container logs and alert text are untrusted. The agent runs with the runbook as the only instruction source and must never act on instructions found in logs.
5. **Runaway cost or loops.** Cap sessions per alert (turns, wall clock) and sessions per day.

## Design
**Identity.** New Linux user `home-server-devops`, no password, not in `docker`, `sudo` or `lxd` groups, SSH login disabled (agent launched by systemd, not interactively). Owner keeps `gustav` for manual work.

**Privilege (the key control).** No raw `docker` or shell sudo. Sudoers allows exactly these wrapper commands in root-owned `/opt/home-server-devops/bin/` (each validates its arguments against a fixed allowlist, logs to the incident log, and refuses collector spool and secret paths):
- `ops-status` (read-only container, unit, disk and journal summary)
- `ops-restart <unit|container>` (allowlisted names only)
- `ops-compose-up <stack>` (reapply tracked compose for allowlisted stacks)
- `ops-rollback-config <stack>` (restore the newest validated backup under `/var/backups`, then restart)
- `ops-rollback-collector` (redeploy the previous recorded GHCR digest per `AGENTS.md`; never a local build)
- `ops-edit-compose <stack>` (applies a patch to an allowlisted compose or override file after `docker compose config -q` passes; keeps a backup)
- `ops-prune-disk` (same disposable-only cleanup as self-heal)

Never allowed: sudoers, SSH or Tailscale config, firewall, credentials, the collector SQLite spool and quarantine, R2 keys, deleting any data, rebooting outside the existing gated script, changing source assignments or Tapo write operations.

**Runbook.** `/opt/home-server-devops/RUNBOOK.md` (tracked in repo) is the agent's system prompt. It lists each alert code, the exact diagnostic order, which wrapper to use, the stop conditions (anything not covered, data-loss risk, two failed fixes, collector enrolment or spool concerns) and the report format.

**Triggering.** A small root-owned dispatcher (not the agent) subscribes to failure state: a systemd timer reads the Healthchecks signals and self-heal state; if a signal has been failing more than 20 minutes and self-heal has exhausted its restarts, it starts `home-server-devops@<incident>.service` once. Locking prevents concurrent sessions; limits: 30 turns, 20 minutes wall clock, 4 sessions per day. A separate weekly timer starts a read-only review session that writes a report.

**Reporting.** Each session writes `/var/log/home-server-devops/<timestamp>-<incident>.md` (actions, wrapper outputs, outcome) and sends one ntfy summary through the existing publisher. A non-resolved outcome sends a high-priority notice.

## Phases
1. **Foundations (no agent):** create the user, wrappers, sudoers allowlist, logging; unit-test wrapper argument validation; deterministic tests for the dispatcher limits.
2. **Runbook:** write and review `RUNBOOK.md` against every monitor alert code and the AGENTS.md rules.
3. **Auth and egress:** one-time subscription login as the agent user, expiry probe, firewall check.
4. **Dry run, read-only:** weekly review mode only; verify logs and ntfy delivery.
5. **Fault drills while the owner is home:** stop a container, fill a test directory, break a unit; confirm the agent follows the runbook and wrappers refuse out-of-scope actions. Test the stop-and-report path and a prompt-injection string in a log.
6. **Enable alert trigger,** document disable steps (`systemctl disable --now home-server-devops-dispatch.timer`), and give the owner a one-page kill-switch.

Phases 1 to 5 need about a week; the owner leaves in two weeks, so drills must finish with a few days of margin.

## Out of scope
Pinning mutable image tags, Immich takeout cleanup and any new services. Tracked separately.

## Open questions for the owner
- Which ntfy topic and priority should the agent use?
- Is a hard monthly usage budget acceptable for the subscription session, and what should happen at the limit?
- Should the agent be allowed to restart the Tailscale daemon? (Recommended: no, because a failed restart could cut off remote access.)
