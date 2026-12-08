# Devops agent: phone chat and emergency elevation

Status: **phases 1 to 3 deployed 2026-11-28; phase 4 done: owner guide at `docs/home-server-devops-owner-guide.md`.** Main decisions taken 2026-11-28 (see the end). Builds on `docs/home-server-devops-agent-plan.md` (stages 1 and 2 deployed 2026-11-27).

## Goal
1. The agent sends short notifications to the owner's phone (one or two lines, no logs unless asked).
2. The owner can reply from the phone and be treated as a **trusted sysadmin**: ask questions, ask for details, tell it what to do.
3. **Emergency elevation:** the agent can ask for root, and the owner grants it with one tap ("Approve") plus a phone unlock, for a short time only.

## Where we start
- Sessions are one-shot `claude -p` runs started by `devops_run.py` (root) on alert or weekly, with `--no-session-persistence`. The agent can only run `sudo -n /opt/home-server-devops/bin/ops <subcommand>`.
- Notifications go out one way through ntfy.sh (`notify()` in `devops_run.py`). There is no inbound channel.
- The runbook says only the runbook and the launcher header are instructions. Everything else is data. Chat changes this, so it needs a verified identity for the owner.
- Remote access today is Tailscale (Home Assistant and Beszel through Tailscale Serve).

## Design overview
```
phone app  <-- outbound long-poll only, no open port -->  chat gateway (unprivileged user)
                                                              |  validated messages -> spool dir
                                                              v
                                                     devops_run.py chat (root, path unit)
                                                              |  claude -p --resume <thread>
                                                              v
                                                     agent (home-server-devops) -> sudo ops ...
                                                              |  "need root" -> elevation request
                                                              v
                                    approve page on the tailnet (passkey / Face ID) -> grant file
```

### 1. Chat gateway
- New system user `home-server-devops-chat`. It holds the messaging bot token and nothing else. No sudo, no docker, cannot read the OAuth token.
- It long-polls the messaging service (outbound HTTPS only, nothing listens on the server).
- It accepts a message only if it was typed by the owner (Slack user ID) in the configured workspace, per `/etc/home-server-devops/chat.json` (root-owned, read-only to the gateway). Everything else is dropped and counted.
- It writes accepted messages as small JSON files to a spool directory. A root systemd path unit runs `devops_run.py chat` for each one. The gateway never starts Claude itself, so a bug in network-facing code does not run as root.
- Deterministic commands answer without the model (cheap, and they still work when the subscription is rate limited):
  | Command | Effect |
  | --- | --- |
  | `status` | Short `ops status` summary |
  | `details <id>` | Last report or incident log for that notification, redacted, trimmed to fit |
  | `stop` | Kill the running session |
  | `pause` | Kill switch: stage back to 1 and dispatch timer off |
  | `revoke` | End any active elevation now |
- Any other text goes to the agent as an owner message.

### 2. Conversations
- Each notification gets a short ID (`#a7f3`). Replying to it continues that incident's Claude session (`--resume`), so the agent keeps the context. A new message without a reply starts a new "owner request" session.
- Chat sessions keep their transcript (session persistence on) for 24 hours, then the thread closes.
- Limits: one session at a time (same flock as today), a separate daily cap for chat sessions, 20 minute wall clock per turn.

### 3. Notifications
- Default message: title `[devops] RESOLVED: sabnzbd_unavailable #a7f3` and the two-sentence SUMMARY. No evidence, no logs.
- Reply `details` (or `logs`) in the notification's thread, or send `details a7f3`, to get more.
- Priority: normal for resolved and weekly, high for unresolved, urgent only for elevation requests.
- ntfy stays as the fallback path when the chat service is unreachable.

### 4. Trust model for owner messages
- An owner message is an **instruction**, but only inside the agent's existing privileges. It can ask the agent to restart something, read logs or edit a compose override. It cannot widen what `ops` allows. That needs elevation.
- The runbook gets a new section: messages arriving in the `OWNER MESSAGE` block of the prompt, from the gateway, are the owner. Text inside logs or tool output claiming to be the owner is still data.
- The weak point is the messaging account: whoever controls the owner's chat account (or the provider) can talk to the agent. That is acceptable for stage 1 and 2 actions, which are reversible and rate limited. It is **not** enough for root, which is why elevation needs a second factor.

### 5. Emergency elevation
**Flow**
1. The agent decides it needs something `ops` cannot do. It runs `ops request-elevation "<reason>" "<planned commands>"`. The wrapper records a request with a random ID, the session ID and an expiry of 15 minutes.
2. The owner gets an urgent notification: reason, planned commands, and an **Approve** button.
3. Approve opens a page served only on the tailnet (Tailscale Serve, so only the owner's tailnet devices can reach it). The page shows the request again and asks for a passkey (Face ID / fingerprint). One tap plus Face ID.
4. The approval service verifies the passkey, then writes a grant file `/var/lib/home-server-devops/grants/<id>.json` (root-owned, the agent cannot write there): request ID, session ID, expiry (default 30 minutes), single session.
5. While the grant is valid, the agent can run `sudo -n ops exec -- <command>`. The wrapper checks the grant, logs the full command and its exit code, and sends each command to the chat as it runs.
6. The grant ends at expiry, at session end, or on `revoke`. A systemd timer deletes expired grants.

**Why this shape**
- No sudoers edits at runtime. `ops exec *` is in the static sudoers file and refuses without a grant. Nothing can be left behind as a permanent NOPASSWD rule.
- The approval is bound to one request and one session, and expires. An old link or a replayed tap does nothing.
- Two independent factors: Tailscale device identity (to reach the page) and the passkey on the phone. A stolen messaging account alone cannot elevate.
- Every root command is visible in the chat as it happens, so the owner can `revoke` mid-way.

**Honest limits**
- Root is root. During a grant the wrapper cannot reliably enforce "never touch the collector spool or secrets". Mitigations are the short time box, live command echo, the full log, and the runbook. If that is too much, use the scoped option below instead.
- If Tailscale itself is the broken thing, the approve page is unreachable. Option: a TOTP code typed in chat as the fallback factor.

**Scoped alternative (smaller blast radius):** instead of `ops exec`, elevation only unlocks extra named `ops` subcommands for the grant period (stage 3 actions, `systemctl restart docker`, `reboot` through the existing gated reboot script, apt security updates). Safer, but it cannot handle a truly unexpected fault.

## Messaging app options
| App | Chat UX | Buttons | Encryption / trust | Effort | Notes |
| --- | --- | --- | --- | --- | --- |
| **Slack** (chosen) | Good, a thread per notification | Link buttons (no interactivity needed) | Not end-to-end; Slack can read messages | Low: Web API over HTTPS, the server polls the DM | Free personal workspace, email sign-up |
| **Telegram bot** (first choice, dropped) | Good, reply threads | Inline buttons, link buttons | Not end-to-end for bots; Telegram can read messages and in theory forge them | Low: HTTPS long-poll, plain JSON API | Most common choice for homelab bots |
| **Signal** (`signal-cli`) | Good | No buttons (links only) | End-to-end, strongest | Medium-high: Java daemon, needs its own phone number, re-registration pain | Best privacy |
| **ntfy** (already used) | Weak: replies need a second topic and are awkward | HTTP action buttons | Topic token; ntfy.sh can read messages | Lowest | Good for alerts, poor for chat |
| **Home Assistant app** | Actionable notifications, Assist chat | Yes | Your HA login, over Tailscale | Medium | Couples the devops agent to HA, which may be the broken thing |
| **Claude app (Remote Control)** | Best: real Claude chat, native permission prompts | Native approve | Your Anthropic account | Unknown | Needs to be checked: may not work with the `setup-token` credential on a headless server; would change the permission model |

**Choice:** Slack (a free personal workspace, not the work one) for chat and notifications, ntfy kept as fallback, and the tailnet passkey page for elevation. Telegram was the first choice, but its sign-up SMS never arrived. Slack is not end-to-end encrypted, which is acceptable because the chat channel only reaches stage 1 and 2 powers; root always needs the passkey.

## Revisions after "Building always-on agents" (2026-11-28)
Source: [Building always-on agents](https://claude.com/resources/articles/building-always-on-agents) (Anthropic, 2026-11-13), and the Claude Code hooks docs on [deferring a tool call](https://code.claude.com/docs/en/hooks#defer-a-tool-call-for-later). The article describes an always-on agent as one that sleeps and wakes for short **runs**. Each run is driven by five parts: an **event inbox**, **timers**, **memory**, **permissions** and an **outbox**. Phase 1 already matches the outbox side: the agent never holds the Slack token, and the gateway works like the article's credential proxy. These changes reshape phases 2 and 3.

### R1. One event inbox for everything (phase 2)
The article warns against letting each event source start the agent directly: events collide and a crash loses them. Today two paths start sessions (`dispatch` and `weekly`), and chat would add a third.
- One durable inbox: a SQLite table at `/var/lib/home-server-devops/events.db` with id, source, dedup key, payload, status (`pending`, `running`, `done`, `failed`) and session ID. Producers only write to it:
  - the health probe: an alert event once a failure has persisted, deduplicated on the failure set
  - the weekly schedule
  - agent follow-ups (R2)
  - owner messages from the chat inbox
  - approval answers (R4)
- One worker, the existing session flock, drains it. A crash leaves the event `running`, and the next worker retries it once, then marks it failed and notifies.
- **Batching:** several owner messages sent close together become one run, so the agent replies once.
- **Resume or new:** an owner reply to `#a7f3`, or an approval answer, resumes that notification's session (`--resume`). This means alert sessions must keep their transcript, so `--no-session-persistence` goes. Everything else starts a new session.
- **New event during a run:** queue it for the next run, except `stop` and `pause`, which interrupt (as now).
- Today's limits (daily cap, cooldown, 20 minute timeout) move into the worker and apply per event source.

### R2. Follow-up timers (phase 2)
- New `ops follow-up <minutes> "<reason>"` (allowed range 10 to 240 minutes, at most 3 pending). It stores a timer, not a session. The dispatch timer, which already runs every 5 minutes, becomes the scheduler: due timers become inbox events that resume the original session.
- Use: after a restart the agent can say "check sabnzbd again in 30 minutes" instead of waiting inside a run or forgetting. The weekly review becomes an ordinary schedule in the same store.

### R3. Memory, guarded against poisoning (phase 2)
The article's layout fits: files loaded on every run plus files read on demand, stored outside the session. Ours would live in `/var/lib/home-server-devops-agent/memory/`:
| File | Loaded | Written by |
| --- | --- | --- |
| `owner-notes.md` | every run | only runs started by an owner message ("don't restart Home Assistant after 18:00") |
| `reported.md` | every run | the launcher: last 20 notifications as one line each, so the agent does not repeat itself |
| `progress/<incident>.md` | on demand | the agent, while an incident is open; deleted when the incident closes |

**Our risk the article does not stress:** memory makes prompt injection *durable*. A hostile log line copied into memory would steer every later run. So:
- Alert-triggered runs cannot write `owner-notes.md`. The launcher picks which memory paths the Write permission rule covers per run.
- Each memory change is echoed to chat as one line.
- Files have a size cap. `forget` clears owner notes.

### R4. Elevation through a deferred tool call (replaces the grant-first design in phase 3)
Claude Code `PreToolUse` hooks can return `permissionDecision: "defer"` in `claude -p` mode. The tool call does not run. The run ends with `stop_reason: "tool_deferred"` and a `deferred_tool_use` field (id, name, input). The session is saved, and `claude -p --resume <session>` fires the same call through the hook again. That is the approval loop we were going to build by hand, so:
1. The agent calls `sudo -n /opt/home-server-devops/bin/ops exec -- <command>` on its own in a turn. The docs say defer only works when the turn makes a single tool call.
2. A root-owned hook, loaded with `--settings` from `/opt/home-server-devops/`, checks for a valid grant for this session. With no grant, it records an approval request and returns `defer`.
3. The worker sees `tool_deferred`, marks the event `waiting-approval`, and releases the lock, so other events can run while you decide. It sends the approval message to Slack: reason, exact command, and an Approve link to the tailnet page. Deny is a reply in the thread.
4. Approve: the passkey page (or the TOTP fallback) writes the 30 minute grant and an `approval` inbox event. The worker resumes the session with **no prompt**, which the docs require, or the call is dropped. The hook now returns `allow`, and the command runs. Later `ops exec` calls inside the grant window are allowed straight away, each echoed to chat.
5. Deny or timeout: the hook returns `deny`, and the agent gets the refusal as its tool result and reports.
6. `ops exec` checks the grant on its own as well, so the hook is not the only gate.

What this gives over the original design: the agent asks for **this exact command** in context, waits without holding a session or the lock, and continues exactly where it stopped. It also reuses the same mechanism for a general "ask the owner" step later.

**Before relying on it:** the server has Claude Code 2.1.218. The hooks docs cite version notes up to 2.1.319 around this feature and give no minimum version for `defer`. Phase 3 starts by upgrading the pinned binary (root-owned, auto-update off) and drilling defer, resume and deny on the server. Also verify how `--permission-mode` behaves on resume (the docs say it is not restored and must be passed again).

### R5. Start quiet
The article's advice is to "start quiet and then earn more of the user's attention over time". Changes:
- A weekly review with `NO-ACTION-NEEDED` sends nothing. Instead, a one-line Sunday digest lists anything that happened that week.
- `reported.md` lets the agent skip repeat notifications for the same ongoing problem.
- High priority stays reserved for UNRESOLVED and approvals.

### Considered, not adopted (yet)
- **Auto mode** (classifier review of risky actions) as an extra layer during root grants: worth testing once phase 3 exists, if it works with the subscription token. It would add to the human approval, not replace it.
- **MCP Apps approval cards:** not needed. A Slack link and the tailnet page cover it.
- **A memory service such as mem0:** not adopted. It extracts "facts" from conversations automatically, which is exactly the path by which injected log text would become lasting memory. It also needs an LLM and embedding provider for that extraction (a billed API, against the subscription-only decision) or a hosted service holding server details. Our memory is at most 30 owner-approved lines, which fit in the prompt, so retrieval adds nothing. If searchable history is wanted later, a read-only `ops history <words>` over the incident logs (SQLite full-text search) gives it without an LLM writing memory.

## Phases
1. **Notifications with IDs and `details`** (gateway, allowlist, deterministic commands, ntfy fallback). No model involvement in inbound messages yet. **Deployed 2026-11-28** with Slack (see "Phase 1 setup" below). Verified on the server: gateway running in its sandbox and polling; a weekly review notification (`#db8e`) delivered to Slack and mapped to its incident log; owner `status` and thread `details` answered; with the gateway stopped and its heartbeat stale, a test notification went to ntfy instead, and nothing was left in the outbox. The deploy also carried PR #3's report-only dispatch change, already running on the server, because the branch was rebased onto main first.
2. **Event inbox and chat sessions** (R1 to R3, R5). **Deployed 2026-11-28** (see "Phase 2 as built"): one SQLite inbox and worker, owner messages to the agent, `--resume` per thread, follow-up timers, guarded memory, runbook section for owner messages, limits. Drills: injection text in a log claiming to be the owner is ignored; an alert run cannot write owner notes; a crashed run is retried once.
3. **Elevation** (R4). **Deployed 2026-11-28** (see "Phase 3 as built"; no upgrade was needed): prove `defer` and resume on the server, then the hook, approval page, passkey enrolment, grants, `ops exec`, live echo, `revoke`. Drills: expired grant refused, replayed approval refused, grant for another session refused, `revoke` mid-command.
4. **Owner guide** (done 2026-11-28, `docs/home-server-devops-owner-guide.md`): one page on the phone setup, kill switches and what to do if the phone is lost (revoke passkey, revoke the Slack token, `pause` from another device or SSH).

## Phase 2 as built (2026-11-28)
Code: `devops_events.py` (new), `devops_run.py`, `chat_root.py`, `chat_gateway.py`, `ops.py`, `RUNBOOK.md`, `90-home-server-devops`, `home-server-devops-worker.service`, `install-chat.sh`, tests in `test_events.py` and `test_chat.py`.

**Flow**
| Producer | Event | Run |
| --- | --- | --- |
| `dispatch` (every 5 min) | `alert` once a failure persists and the existing budget allows it (dedup on the failure set). It also fires due follow-up timers | New session, report format, notification with an ID |
| `weekly` (Sunday 08:30) | `weekly` (dedup per ISO week) | New session. An all-clear week sends one low-priority line with the week's counts |
| `chat_root` (owner free text) | `owner` with the Slack thread and the replied-to notification ID | Resumes the replied-to notification's session (if under 24 h old). A top-level message continues the last chat if it is under 30 minutes old, otherwise starts a new one. Several quick messages to one conversation are batched into one run. Plain-text answer posted in the same thread |
| `ops follow-up` (agent) | timer, then `followup` when due | Resumes the session that scheduled it and posts its report in the thread of that session's notification |

- One worker (`devops_run.py work`, `home-server-devops-worker.service`) drains up to 6 events per start under the existing session lock. Producers start it with `systemctl start --no-block`; leftovers wait for the next dispatch tick (at most 5 minutes). A row left `running` by a crashed worker is retried once, then marked failed and notified. A model error is not retried (it was already reported).
- Session IDs are chosen by the launcher (`--session-id`) and resumed with `--resume`. `--no-session-persistence` is gone, so transcripts stay in the agent's home for Claude Code's default 30 days. A failed resume starts a fresh session, and the thread is re-pointed to it.
- `pause` now also cancels queued events. `forget` clears all owner notes. The daily owner-chat cap is 40 runs. Alert limits are unchanged.

**Memory as built (differs from R3).** Owner notes are a root-owned file (`/var/lib/home-server-devops/owner-notes.md`, at most 30 lines of 200 characters). The agent changes them only through `ops remember` and `ops forget-note`. Those refuse unless the run in progress (recorded by the worker in `current-run.json`) was started by an owner message, so an alert or follow-up run cannot plant a note however it is prompted. Every change is appended to the owner's reply by the launcher, not the model. Notes and the last 8 notifications go into every prompt as data. Per-incident progress files were dropped: resuming the session already carries the context.

**Found during the build:** Claude Code's own auto memory was on for the agent account. It loads a memory folder into every session and would have been a second, unguarded memory. Both folders were empty, so nothing had been planted. The launcher now sets `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1` and `CLAUDE_CODE_DISABLE_CLAUDE_MDS=1`.

**Verified on the server 2026-11-28:** `--session-id` and `--resume` work with `claude -p` on 2.1.218; dispatch tick clean; `ops remember` and `ops follow-up` refused through the real sudoers path when no owner run is active; an owner drill (`owner-now`) answered in 5 s and saved a note, with the `Noted:` line in Slack; a second message continued the same session and scheduled a 10-minute follow-up through `ops follow-up`. The timer fired on the next dispatch tick (10:52), the worker resumed that session, and it re-checked sabnzbd (healthy, `NO-ACTION-NEEDED`) and posted the report in the thread of the notification that scheduled it. Three owner messages sent from the phone were answered in the same session. No delivery or worker errors, and the outbox was empty afterwards.

## Phase 3 as built (2026-11-28)
Code: `elevation.py` (root side), `elevation_hook.py` (PreToolUse hook), `approve_web.py` (page), `agent-settings.json`, `ops exec` in `ops.py`, worker changes in `devops_run.py`, `approve`/`deny`/`revoke` in the chat, the `home-server-devops-approve*` units, and `test_elevation.py`. The server keeps `/etc/home-server-devops/elevation.json` (rp_id, origin, base URL, owner's Tailscale login; see `elevation.json.example`), `passkeys.json` and `totp-secret` (root, 0600).

**Flow**
1. The agent calls `sudo -n /opt/home-server-devops/bin/ops exec '<command>'` alone in a turn. The hook, loaded with `--settings` from root-owned `/opt/home-server-devops/agent-settings.json`, returns `defer` when no grant exists. The run ends with `stop_reason: tool_deferred`.
2. The worker records an approval (random token, one-time WebAuthn challenge, 15 minute expiry) and sends `[devops] ROOT REQUESTED` with the exact command, the Bash description, the link, and the `approve <code>` / `deny` options. The event waits; the lock is released.
3. **Passkey:** the page (user `home-server-devops-approve`, 127.0.0.1:8787, published with `tailscale serve --bg --https=8460 http://127.0.0.1:8787`, tailnet only) runs the WebAuthn ceremony and relays the response to a spool. Root (`elevation.py decisions`, path unit) re-verifies everything: the signature against the stored key, the challenge, the origin, the RP ID hash, user presence and verification (Face ID), a counter that must not go backwards, the Tailscale login, and the expiry. **Code:** `approve 123456` in Slack is checked with RFC 6238. A code (or any older one) can only be used once, and five failures lock it for 15 minutes.
4. The decision is applied exactly once. Approve writes `/var/lib/home-server-devops-grants/<session>.json` (30 minutes); deny, expiry, revoke or pause write a deny marker. A `resume` event continues the same session with **no prompt**. The hook now allows or denies, and `ops exec` independently checks that the grant matches an approved record for the run in progress.
5. Every root command is logged to `ops.log` and echoed to Slack before and after (with its exit code). Output is marked untrusted and redacted. The grant ends when the run ends; `revoke` kills running root commands by process group.

**Verified on the server 2026-11-28:** Claude Code 2.1.218 honoured `defer` and a promptless `--resume` (so no upgrade); passkey registered from an iPhone; drill 1 approved with Face ID, `systemctl is-active docker containerd` ran as root (exit 0) and the grant was gone after the run; drill 2 approved with an authenticator code, `sleep 90` revoked mid-run (SIGTERM, exit -15), and the agent reported it without retrying; drill 3 denied in Slack, the command never ran, and `revoke` answered through Slack; drill 4 expiry through the dispatcher code path, the command never ran, the agent reported the refusal, and replayed (used) links got 404. 96 tests pass on the Mac and on the server.

**Found during deployment:** two `ReadWritePaths` entries become two bind mounts, so the page's rename from `tmp/` to `decisions/` failed with EXDEV during the first passkey registration. The unit now mounts the whole spool once (the root-owned spool root and `pending/` still keep the page out). Spool files are now named by nanosecond so Slack messages keep their order.

**Kill switches:** send `revoke` (ends grants, kills root commands, denies pending requests) or `pause` (also revokes). On the server: `sudo /usr/bin/python3 /opt/home-server-devops/bin/elevation.py revoke`. To take the page off the tailnet: `sudo tailscale serve --https=8460 off`. To disable elevation entirely, remove the `ops exec` line from the sudoers file. Lost phone: delete its passkey entry from `passkeys.json` (or the file), run `elevation.py totp-enrol --force`, and revoke the Slack token as in phase 1.

## Telegram (replaced Slack, 2026-12-08)
The owner found Slack's threads clumsy for talking to agents and wanted one long-lived chat per agent. Telegram (first choice in November, dropped only because its sign-up SMS never arrived) gives exactly that: **each agent is its own bot**, and a bot is its own private chat. So the phone shows two chats, **Marvin** and **Curator**, each one continuous conversation.

**What changed**
| Piece | Now |
| --- | --- |
| `chat_gateway.py` | Telegram gateway: long polls `getUpdates` for each bot (outbound HTTPS to `api.telegram.org` only; no webhook, no port). Accepts only messages and button taps from the owner's numeric user ID in their private chat with that bot, not older than 10 minutes. Inbox requests are tagged with the agent whose chat they came from; outbox items carry the bot that sends them. |
| Cards | `cards.py` still builds Block Kit-style dicts (one format for every sender); the gateway renders them as Telegram HTML plus an inline keyboard. All text is HTML-escaped first; links survive only to the approval host (`link_host`). Too-long cards (over 4,096 characters) go as plain text. |
| Buttons | `callback_data` is `action|value` (at most 64 bytes), mapped to the same fixed command set and validated again by `chat_root.py`. Telegram has no confirm dialog, so a destructive button (curator **Delete files**) first posts "Delete for good?" with its own **Delete** / **Cancel** buttons. Every tap is answered (a short toast); 👍/👎 is thanked there, with no extra message. |
| Home tab | Becomes a **dashboard message pinned** at the top of Marvin's chat, edited in place after every run; `/home` refreshes it. |
| Threads | A swipe-reply to a notification continues that incident's session, and the answer quotes your message. A plain message continues Marvin's **main chat session** (`/var/lib/home-server-devops/main_session.json`), which Claude Code compacts as it grows. After 7 days or 60 messages a fresh session starts, and its first prompt carries the last six exchanges as a recap (so each message stays cheap on API billing). |
| Curator chat | Anything typed there is curator feedback (`curator.record_feedback`); only `help` is answered locally. Marvin's commands (`pause`, `stop` and so on) do nothing there, and the root handler refuses any other command tagged `curator`. Its cards (and the morning programme) go there; with no curator token they fall back to Marvin's chat. |
| Removed | `slack_socket.py`, `slack-app-manifest.yaml`, the Slack tokens. |

Trust is unchanged: Telegram bot chats are not end-to-end encrypted, as Slack was not. Chat reaches stage 1 and 2 powers only; root always needs the passkey (or a TOTP code).

## Telegram setup
Code: `ops/home-server/devops-agent/` (`chat_gateway.py`, `chat_root.py`, `install-chat.sh`, the `home-server-devops-chat*` units, `test_chat.py`, `test_marvin.py`).

*A. Bots (phone, about 5 minutes)*
1. In Telegram, set a **two-step verification password** (Settings, Privacy and Security). Whoever controls this account can talk to the agents.
2. Open **@BotFather**, send `/newbot`, name it `Marvin`, pick a username ending in `bot`. Copy the token it gives you (`123456789:AA...`). Do the same for `Curator`.
3. Optional, per bot in BotFather: `/setuserpic`, and `/setjoingroups` → Disable (the gateway ignores groups anyway).
4. Open each new bot and send it `hi` (so `discover` can see your user ID).

*B. Server (Mac terminal)*
1. Store each token root-only. Paste it in the editor, never on a command line:
   ```bash
   ssh -t home-server 'sudo install -m 0600 -o root -g root /dev/null /etc/home-server-devops/telegram-marvin-token && sudoedit /etc/home-server-devops/telegram-marvin-token'
   ```
   ```bash
   ssh -t home-server 'sudo install -m 0600 -o root -g root /dev/null /etc/home-server-devops/telegram-curator-token && sudoedit /etc/home-server-devops/telegram-curator-token'
   ```
2. Copy this directory to the server. From that staged copy, find your numeric user ID:
   ```bash
   sudo python3 ./chat_gateway.py discover /etc/home-server-devops/telegram-marvin-token
   ```
   It prints `owner_user_id candidate: 123456789 (@you, ...)`.
3. Replace `/etc/home-server-devops/chat.json` (root, 0644) with `{"owner_user_id": 123456789, "link_host": "<approval host>"}` (keep the `link_host` value from the old file). Do this before installing: the new gateway refuses the old Slack-shaped file.
4. Run `sudo ./install-chat.sh` from the staged copy. It should print `gateway enabled and (re)started`. Then remove the old Slack tokens: `sudo rm /etc/home-server-devops/slack-token /etc/home-server-devops/slack-app-token`, and delete the Slack app at api.slack.com/apps.

*C. Check*
1. Send `/status` to Marvin: the summary should arrive within a few seconds. Send `/home`: the dashboard should appear and be pinned.
2. `sudo /usr/bin/python3 /opt/home-server-devops/bin/devops_run.py weekly`: the card arrives with an ID. Swipe-reply `details` to it.
3. Send Marvin a question, then another an hour later: the second answer should know the first.
4. Send the curator `less neon please`: it should answer that it is reworking the programme.
5. Fallback drill: `sudo systemctl stop home-server-devops-chat`, wait 3 minutes, run the weekly review again; it arrives via ntfy. Start the gateway again.

**Lost phone or leaked token:** terminate the phone's session from another device (Settings, Devices). For a leaked token, `/revoke` in @BotFather, which disconnects the gateway at once, then store the new token and restart the gateway. Notifications fall back to ntfy meanwhile.

## Claude billing: Console API key (2026-12-08)
The agents now run on the owner's Console API credits (US$120 a month) instead of the Claude Code subscription. `claude_auth.py` picks the credential for every run: `/etc/home-server-devops/anthropic-api-key` (root, 0600, `sk-ant-api...` or `sk-ant-usr...`; an OAuth or admin key is refused) when it exists, else the old subscription token. Exactly one credential reaches the agent; the other Anthropic variables are stripped, and a stray one in root's environment still refuses the run. `check-auth.sh` and `test-permissions.sh` go through the same module.

Estimate from the session transcripts (28 Nov to 8 Dec, Sonnet 5.5 at API prices): about US$0.06 per Marvin run and US$0.27 per curator run, so roughly **US$15 to 25 a month**. Set a monthly spend limit in the Console (start at US$60) so a runaway loop cannot use more.

Setup:
1. In the Console (personal organisation), create an API key named `home-server-agents`.
2. Store it root-only:
   ```bash
   ssh -t home-server 'sudo install -m 0600 -o root -g root /dev/null /etc/home-server-devops/anthropic-api-key && sudoedit /etc/home-server-devops/anthropic-api-key'
   ```
3. Check: `sudo ./check-auth.sh` from the staged directory. It prints `credential: Console API key`, the auth status and `AUTH CHECK PASSED` with the call's cost.

## Decisions (owner, 2026-11-28)
| Topic | Decision |
| --- | --- |
| Messaging app | Slack, a free personal workspace (changed from Telegram the same day, because its sign-up SMS never arrived). ntfy stays as the fallback path. **Changed 2026-12-08 to Telegram, one bot per agent** (see "Telegram" above). |
| Elevation scope | Full root for 30 minutes through `ops exec`, every command echoed to chat, `revoke` at any time. |
| Second factor | Passkey on the tailnet approve page; a TOTP code typed in chat is the fallback when Tailscale is down. |
| Autonomy on alerts | Unchanged: act within stage limits, then report. The owner can reply to steer. |

## Still to settle during build
- Where the TOTP secret and passkey credential live (root-only, outside the agent's reach) and how to re-enrol after a lost phone.
- Whether the approve page runs as its own small service or inside the gateway (it must not run as the gateway user, which holds the bot token).
- Daily cap for chat sessions, so chatting does not eat into the alert budget or subscription limits.
