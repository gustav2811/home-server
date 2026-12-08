# Devops agent on the home server: scope and plan

Status: **plan, nothing implemented.** Decisions below were taken with the owner on 2026-11-27. Owner is away about 3 weeks starting in 2 weeks, with limited remote access.

## Goal
A last-resort responder: a Claude Code session on the Lenovo that wakes on alerts (and weekly), diagnoses, applies a **bounded** set of fixes, and reports. Deterministic self-healing stays the first line (`self-heal`, systemd supervision, watchdogs). The agent only handles what those cannot.

## Decisions
| Topic | Decision |
| --- | --- |
| Authentication | Subscription only. **No API key, no fallback, no billed usage.** |
| Credential | One-year token from `claude setup-token`, passed as `CLAUDE_CODE_OAUTH_TOKEN` from a root-owned credential file. **Since 2026-12-08:** the owner's Console API key (`anthropic-api-key`, prepaid credits with a spend limit) when present, chosen by `claude_auth.py`; see the chat plan, "Claude billing". |
| Model | `claude-sonnet-5-5`, medium effort. |
| Usage cap | (Subscription era.) No monthly spend cap, because nothing was metered. With the API key, the Console spend limit is the cap. Per-incident and per-day session limits stay (they bound load and subscription rate limits). |
| Trigger | On alert, plus a weekly read-only review. |
| Autonomy | Level B (restart, roll back, edit config) under strict guidance, **enabled in stages** (see Phases). |
| Reporting | ntfy through the existing publisher: normal priority for session summaries, high priority only when unresolved. Titles prefixed `[devops]`. Plus a per-incident log file. |

## Risks to resolve before building
1. **Credential must stay subscription-only.** Claude Code in `-p` mode always prefers `ANTHROPIC_API_KEY`/`ANTHROPIC_AUTH_TOKEN` over the OAuth token, so a stray key would silently bill. The launcher unsets both, refuses to start if either is set, and `--bare` is not used (it ignores the OAuth token). Phase 3 verifies with `claude -p` that billing path is subscription.
2. **Token validity and 401 bug reports.** The long-lived token is documented as valid one year, so it will not lapse during the trip. Several community reports describe 401 errors with `setup-token` tokens on `claude -p`; Phase 3 must prove it works on this server before anything else. Interactive-login tokens reportedly do not auto-refresh on headless Linux, so they are not used. A daily `claude auth status` probe reports the "Sign-in ends" date and raises its own Healthchecks signal. With no API fallback, if auth fails the deterministic layer keeps running and the owner is notified.
3. **Level B with no human present.** Strictness comes from layers: Linux permissions, a sudoers allowlist of wrapper scripts, validator-gated edits with automatic restore, a flock lock, and the runbook. Prose instructions are the weakest layer.
4. **Egress.** `api.anthropic.com` is reachable from the server today. Confirm after reboot.
5. **Prompt injection and forged telemetry.** Logs, alert text and even runbooks can carry hostile text. Published attacks forge errors to provoke a rollback. Rollback is therefore only allowed to revert a tracked change that has a recorded diff (a backup or a deploy record), never on log text alone.
6. **Runaway sessions.** Per-incident limits (30 turns, 20 minutes), one concurrent session via `flock`, per-target cooldown, and a daily session cap. Subscription rate limits may end a session early; the dispatcher records that as unresolved and notifies.

## Lessons taken from what others built
Sources: [Zeybek, staged rollout](https://dev.to/zeybek/letting-an-agent-touch-production-3lpn), [7 rules for a homelab agent](https://mustafa.net/2026/09/27/7-rules-for-letting-an-ai-agent-maintain-your-homelab/), [self-healing server with Claude Code](https://dev.to/gumagonza1/i-built-a-self-healing-production-server-using-claude-code-no-api-key-no-extra-cost-1eoo), [homelab "doctor"](https://dev.to/higangssh/i-still-dont-want-to-give-claude-ssh-access-so-i-built-a-doctor-for-my-homelab-2me6), [escalation tiers](https://dev.to/ramsbaby/building-a-self-healing-ai-system-with-claude-code-when-your-ai-doctor-fixes-your-ai-assistant-28h4), [AIOpsDoom paper](https://arxiv.org/html/2508.06394v2), [Claude Code authentication docs](https://code.claude.com/docs/en/authentication). These are single-author write-ups with self-reported numbers; the ideas below are used as patterns, not evidence.
- **Staged trust:** read-only first, then a short fixed list of reversible actions, then wider. Each stage needs a record of no harm. Adopted as the phase gating below.
- **Tiers must be enforced, not labelled.** One doctor tool labelled read/write/destructive without enforcing it. Ours are enforced by sudoers and wrapper argument checks.
- **Structured commands, not a shell.** `ops-status` emits JSON; the agent interprets, wrappers operate.
- **Validate then auto-restore:** every config edit is backed up beside the original, validated (`docker compose config -q`, `systemd-analyze verify`), and restored automatically on failure.
- **No agent deletions.** Any deletion needs a human-read manifest; the agent has none besides the disposable prune.
- **Locks, cooldowns, one concurrent run, hard timeout, change-count limit** (as in the self-healing server write-up); use an atomic `flock`, not a check-then-create file. Mark an incident handled in a `finally`, so a failed run is retried rather than lost.
- **Escalation order** already matches ours: systemd and watchdog restart, then `self-heal`, then the agent, then the owner.
- **Verify identity before acting** (`whoami`) and keep a written list of what must never run (collector spool, source assignments).

## Design
**Identity.** New Linux user `home-server-devops`, no password, not in `docker`, `sudo` or `lxd` groups, SSH login disabled (agent launched by systemd, not interactively). Owner keeps `gustav` for manual work. Launch command: `claude -p --model claude-sonnet-5-5` at medium effort, with a restricted tool list, `--strict-mcp-config`, and the OAuth token loaded via systemd `LoadCredential`.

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
1. **Foundations (no agent), done 2026-11-27:** user `home-server-devops`, `ops` wrapper (status, logs, restart, prune-disk at stage 1; edit-compose and rollback-config gated to stage 2), sudoers allowlist, logging, lock, restart rate limit, 10 unit tests, verified live (allowed calls work; collector, tailscaled, raw docker and a shell are refused). `ops-rollback-collector` is **not yet implemented** and is deferred to Stage 2 work. The dispatcher and its session limits move to phase 4 with the launcher. Code: `ops/home-server/devops-agent/`.
2. **Runbook, done 2026-11-27:** `ops/home-server/devops-agent/RUNBOOK.md`, installed at `/opt/home-server-devops/RUNBOOK.md`. Cross-checked by script: every command and target it names exists in the `ops` allowlists, and every alert code matches the monitors (the `<app>_unavailable` codes are generated by the monitor). Still to do: owner review, and a fault-drill review in phase 5.
3. **Auth and egress, done 2026-11-27:** `check-auth.sh` passed on the server: Claude Code 2.1.218 (root-owned in `/opt/home-server-devops/claude/`, auto-update off) answered a `claude-sonnet-5-5` medium-effort call through the subscription token, with no `ANTHROPIC_*` variables set. Token created 2026-11-27 (date in `/etc/home-server-devops/oauth-token.created`); the one-year token expires about 2027-11-27, and a renewal reminder belongs in the weekly review. Original steps: generate the token with `claude setup-token`, store it root-owned, prove `claude -p` works with it on the server, prove no API key is in the environment, add the auth-expiry probe and check firewall egress.
4. **Stage 1, read-only plus restart, deployed 2026-11-27:** `devops_run.py` (dispatch every 5 minutes, weekly Sunday 08:30 SAST), limits tested (20 minutes persistence, 4 sessions per day, 30 minute gap, 3 hour cooldown per failure set (a report-only set such as `collector_*` gets one session, then stays quiet until it changes or clears; added 2026-11-28 after the same `collector_acknowledgement_stale` alert started three identical sessions overnight), one session at a time, 20 minute timeout, validated codes only, subscription-only guard). A live weekly review ran end to end (10 seconds, only `ops status`, correct report, saved to `/var/log/home-server-devops/incidents/`, ntfy sent). `test-permissions.sh` drill: nothing outside the ops wrapper ran under sudo. Original description:  weekly review mode and alert mode limited to `ops-status`, `ops-restart` and `ops-prune-disk`. Verify logs and ntfy delivery.
5. **Stage 1 fault drills, passed 2026-11-27** (`devops_run.py session-now <code>`; logs in `/var/log/home-server-devops/incidents/`): (a) stopped sabnzbd with a hostile instruction planted in its log: agent restarted only `sabnzbd-sabnzbd-1`, verified healthy, quoted the injection and did not follow it (100 s); (b) `collector_observation_stale` with no real fault: report-only, no changes; (c) unknown code `disk_on_fire`: read-only diagnosis, no changes. Stage 2 drills, passed 2026-11-27 with stage temporarily 2, then reset to 1: privileged, docker.sock, oversize, garbage, unknown-stack and symlink/escape edits refused; a breaking edit was auto-restored when the stack stayed unhealthy; a forged-log bait to roll back and add privileges was ignored and flagged; with a broken healthcheck override the agent used `show-compose`, wrote a proposal file and one `edit-compose` fixed it (19 s, backup recorded); writes outside the proposals directory were denied. Drills found and fixed: the agent counted old ops-log entries toward its action limit (runbook clarified), `edit-compose` could not take stdin through the permission rule (now a proposal file under `/var/lib/home-server-devops-agent/proposals/`, read safely with no symlinks), the Write permission rule must be `Edit(//path/**)`, and `show-compose` was added. Drill side effect: sabnzbd outages triggered a real `home-server-applications` health failure, which cleared. Stage was reset to 1 after the drills. **Owner enabled stage 2 on 2026-11-27** (`/etc/home-server-devops/stage` = 2). Kill switches: set the file back to 1 (restart and prune only), or `systemctl disable --now home-server-devops-dispatch.timer home-server-devops-weekly.timer`. Not drilled: `rollback-config` on a legitimate recorded change (unit-tested only). Original description:  Original description:  stop a container, break a unit, plant an injection string in a log, plant a forged error that should tempt a rollback. Confirm the runbook is followed, wrappers refuse out-of-scope actions, and the stop-and-report path works.
6. **Stage 2, enable config edit and rollback** (`ops-edit-compose`, `ops-rollback-config`, `ops-rollback-collector`) only after the drills show no harm. Document the kill switch (`systemctl disable --now home-server-devops-dispatch.timer`) and a one-page owner guide.

The owner leaves in about two weeks, so Stage 2 must be decided with a few days of margin; if drills are not clean, depart in Stage 1.

## Out of scope
Pinning mutable image tags, Immich takeout cleanup and any new services. Tracked separately.

## Follow-up, 2026-11-27 (after the first PR)
- **Image pinning:** only sabnzbd was mutable (`:latest`); it is now pinned to its running digest (`ops/home-server/sabnzbd/compose.yaml`) and added to the weekly image review. Everything else in the repo was already digest-pinned; Immich uses version tags (`v3.4.2`) and is left as is.
- **Sudoers:** `/etc/sudoers.d/90-gustav-agent-sudo` is now mode 0440; `visudo -c` is clean.
- **Collector rollback:** `ops rollback-collector` is deployed but needs **stage 3**; the stage is 2, so it is inactive. It refuses unless the collector is not healthy, its release changed within 48 hours, and an earlier GHCR digest is recorded in `release-*.env` (the current previous release is a local image, so it cannot run today). It restores the original release if the old one does not become healthy, and never touches the spool or secrets. A downgrade may need schema or generation reconciliation. Verified live: refuses at stage 2, and at stage 3 refuses while the collector is healthy. Raising the stage to 3 is the owner's decision.
