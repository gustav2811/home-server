# Devops agent: phone chat and emergency elevation

Status: **plan, nothing implemented.** Main decisions taken 2026-11-28 (see the end). Builds on `docs/home-server-devops-agent-plan.md` (stages 1 and 2 deployed 2026-11-27).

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
- It accepts a message only if the sender ID and chat ID match the owner allowlist in `/etc/home-server-devops/chat.json` (root-owned, read-only to the gateway). Everything else is dropped and counted.
- It writes accepted messages as small JSON files to a spool directory. A root systemd path unit runs `devops_run.py chat` for each one. The gateway never starts Claude itself, so a bug in network-facing code does not run as root.
- Deterministic commands answer without the model (cheap, and they still work when the subscription is rate limited):
  | Command | Effect |
  | --- | --- |
  | `/status` | Short `ops status` summary |
  | `/details <id>` | Last report or incident log for that notification, redacted, trimmed to fit |
  | `/stop` | Kill the running session |
  | `/pause` | Kill switch: stage back to 1 and dispatch timer off |
  | `/revoke` | End any active elevation now |
- Any other text goes to the agent as an owner message.

### 2. Conversations
- Each notification gets a short ID (`#a7f3`). Replying to it continues that incident's Claude session (`--resume`), so the agent keeps the context. A new message without a reply starts a new "owner request" session.
- Chat sessions keep their transcript (session persistence on) for 24 hours, then the thread closes.
- Limits: one session at a time (same flock as today), a separate daily cap for chat sessions, 20 minute wall clock per turn.

### 3. Notifications
- Default message: title `[devops] RESOLVED: sabnzbd_unavailable #a7f3` and the two-sentence SUMMARY. No evidence, no logs.
- Reply "details", "logs" or `/details a7f3` to get more.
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
6. The grant ends at expiry, at session end, or on `/revoke`. A systemd timer deletes expired grants.

**Why this shape**
- No sudoers edits at runtime. `ops exec *` is in the static sudoers file and refuses without a grant. Nothing can be left behind as a permanent NOPASSWD rule.
- The approval is bound to one request and one session, and expires. An old link or a replayed tap does nothing.
- Two independent factors: Tailscale device identity (to reach the page) and the passkey on the phone. A stolen messaging account alone cannot elevate.
- Every root command is visible in the chat as it happens, so the owner can `/revoke` mid-way.

**Honest limits**
- Root is root. During a grant the wrapper cannot reliably enforce "never touch the collector spool or secrets". Mitigations are the short time box, live command echo, the full log, and the runbook. If that is too much, use the scoped option below instead.
- If Tailscale itself is the broken thing, the approve page is unreachable. Option: a TOTP code typed in chat as the fallback factor.

**Scoped alternative (smaller blast radius):** instead of `ops exec`, elevation only unlocks extra named `ops` subcommands for the grant period (stage 3 actions, `systemctl restart docker`, `reboot` through the existing gated reboot script, apt security updates). Safer, but it cannot handle a truly unexpected fault.

## Messaging app options
| App | Chat UX | Buttons | Encryption / trust | Effort | Notes |
| --- | --- | --- | --- | --- | --- |
| **Telegram bot** | Good, reply threads | Inline buttons, link buttons | Not end-to-end for bots; Telegram can read messages and in theory forge them | Low: HTTPS long-poll, plain JSON API | Most common choice for homelab bots |
| **Signal** (`signal-cli`) | Good | No buttons (links only) | End-to-end, strongest | Medium-high: Java daemon, needs its own phone number, re-registration pain | Best privacy |
| **ntfy** (already used) | Weak: replies need a second topic and are awkward | HTTP action buttons | Topic token; ntfy.sh can read messages | Lowest | Good for alerts, poor for chat |
| **Home Assistant app** | Actionable notifications, Assist chat | Yes | Your HA login, over Tailscale | Medium | Couples the devops agent to HA, which may be the broken thing |
| **Claude app (Remote Control)** | Best: real Claude chat, native permission prompts | Native approve | Your Anthropic account | Unknown | Needs to be checked: may not work with the `setup-token` credential on a headless server; would change the permission model |

**Recommendation:** Telegram bot for chat and notifications, ntfy kept as fallback, and the tailnet passkey page for elevation. Telegram's weaker trust is acceptable because the chat channel only reaches stage 1 and 2 powers; root always needs the passkey.

## Revisions after "Building always-on agents" (2026-11-28)
Source: [Building always-on agents](https://claude.com/resources/articles/building-always-on-agents) (Anthropic, 2026-11-13), and the Claude Code hooks docs on [deferring a tool call](https://code.claude.com/docs/en/hooks#defer-a-tool-call-for-later). The article describes an always-on agent as one that sleeps and wakes for short **runs**. Each run is driven by five parts: an **event inbox**, **timers**, **memory**, **permissions** and an **outbox**. Phase 1 already matches the outbox side: the agent never holds the Telegram token, and the gateway works like the article's credential proxy. These changes reshape phases 2 and 3.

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
- **New event during a run:** queue it for the next run, except `/stop` and `/pause`, which interrupt (as now).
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
- Files have a size cap. `/forget` clears owner notes.

### R4. Elevation through a deferred tool call (replaces the grant-first design in phase 3)
Claude Code `PreToolUse` hooks can return `permissionDecision: "defer"` in `claude -p` mode. The tool call does not run. The run ends with `stop_reason: "tool_deferred"` and a `deferred_tool_use` field (id, name, input). The session is saved, and `claude -p --resume <session>` fires the same call through the hook again. That is the approval loop we were going to build by hand, so:
1. The agent calls `sudo -n /opt/home-server-devops/bin/ops exec -- <command>` on its own in a turn. The docs say defer only works when the turn makes a single tool call.
2. A root-owned hook, loaded with `--settings` from `/opt/home-server-devops/`, checks for a valid grant for this session. With no grant, it records an approval request and returns `defer`.
3. The worker sees `tool_deferred`, marks the event `waiting-approval`, and releases the lock, so other events can run while you decide. It sends the urgent Telegram message: reason, exact command, Approve and Deny.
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
- **MCP Apps approval cards:** not needed. Telegram buttons and the tailnet page cover it.

## Phases
1. **Notifications with IDs and `/details`** (gateway, allowlist, deterministic commands, ntfy fallback). No model involvement in inbound messages yet. **Code written 2026-11-28, not deployed** (see "Phase 1 setup" below).
2. **Event inbox and chat sessions** (R1 to R3, R5): one SQLite inbox and worker, owner messages to the agent, `--resume` per thread, follow-up timers, guarded memory, runbook section for owner messages, limits. Drills: injection text in a log claiming to be the owner is ignored; an alert run cannot write owner notes; a crashed run is retried once.
3. **Elevation** (R4): upgrade Claude Code and prove `defer` and resume on the server, then the hook, approval page, passkey enrolment, grants, `ops exec`, live echo, `/revoke`. Drills: expired grant refused, replayed approval refused, grant for another session refused, `/revoke` mid-command.
4. **Owner guide:** one page on the phone setup, kill switches and what to do if the phone is lost (revoke passkey, rotate bot token, `/pause` from another device or SSH).

## Phase 1 setup
Code: `ops/home-server/devops-agent/` (`chat_gateway.py`, `chat_root.py`, `install-chat.sh`, the `home-server-devops-chat*` units, `test_chat.py`).

**What runs**
| Piece | Runs as | Does |
| --- | --- | --- |
| `home-server-devops-chat.service` (`chat_gateway.py run`) | `home-server-devops-chat`, heavily sandboxed, token via `LoadCredential` | Long-polls Telegram, drops anything not from the owner allowlist or older than 10 minutes, answers `/help` itself, writes command requests to `/var/spool/home-server-devops-chat/inbox`, sends whatever appears in `outbox`, touches a heartbeat after each successful poll |
| `home-server-devops-chat-inbox.path` + `.service` (`chat_root.py inbox`) | root | Reads each inbox file only if it is a regular file owned by the gateway user, under 4 KB, with a command from a fixed set; always deletes it; runs the command; queues the reply |
| `devops_run.py` (changed) | root | Each session notification gets an ID (`#a7f3`), indexed to its incident log. Sent through Telegram when `chat.json` exists and the gateway heartbeat is under 3 minutes old; otherwise through ntfy as before |

Free text is answered with the command list; nothing reaches the model in phase 1. `/pause` writes stage 1 and disables the dispatch timer; raising the stage again stays an SSH task. Every command is logged to `/var/log/home-server-devops/chat.log`.

**One-time setup**
1. On the phone, open Telegram, message `@BotFather`, send `/newbot`, and copy the token.
2. On the server, store it root-only (paste into the editor, do not put it on the command line):
   ```bash
   sudo install -m 0600 -o root -g root /dev/null /etc/home-server-devops/telegram-token
   ```
   ```bash
   sudoedit /etc/home-server-devops/telegram-token
   ```
3. Stage this directory on the server and run `sudo ./install-chat.sh`. It installs the gateway, the root handler and the updated `devops_run.py`, enables the inbox path unit, and leaves the gateway stopped until `chat.json` exists.
4. Send the new bot any message from the phone, then read your IDs (the gateway must not be running yet):
   ```bash
   sudo python3 /opt/home-server-devops/bin/chat_gateway.py discover /etc/home-server-devops/telegram-token
   ```
   Put them in `/etc/home-server-devops/chat.json` (root, 0644): `{"owner_user_id": 123, "owner_chat_id": 123}`. In a private chat both are the same number. Then run `sudo ./install-chat.sh` again to start the gateway.
5. Check: send `/status`, then `sudo /usr/bin/python3 /opt/home-server-devops/bin/devops_run.py weekly` and confirm the summary arrives in Telegram with an ID, and that replying `details` to it returns the report.
6. Fallback drill: `sudo systemctl stop home-server-devops-chat`, wait 3 minutes, run the weekly review again, confirm it arrives via ntfy, then start the gateway again.

**Lost phone or leaked token:** revoke the token in `@BotFather` (`/revoke`), which disconnects the gateway at once, and stop the gateway with `sudo systemctl disable --now home-server-devops-chat`. Notifications fall back to ntfy automatically.

## Decisions (owner, 2026-11-28)
| Topic | Decision |
| --- | --- |
| Messaging app | Telegram bot. ntfy stays as the fallback path. |
| Elevation scope | Full root for 30 minutes through `ops exec`, every command echoed to chat, `/revoke` at any time. |
| Second factor | Passkey on the tailnet approve page; a TOTP code typed in chat is the fallback when Tailscale is down. |
| Autonomy on alerts | Unchanged: act within stage limits, then report. The owner can reply to steer. |

## Still to settle during build
- Where the TOTP secret and passkey credential live (root-only, outside the agent's reach) and how to re-enrol after a lost phone.
- Whether the approve page runs as its own small service or inside the gateway (it must not run as the gateway user, which holds the bot token).
- Daily cap for chat sessions, so chatting does not eat into the alert budget or subscription limits.
