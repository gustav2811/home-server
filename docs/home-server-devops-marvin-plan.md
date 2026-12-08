# Marvin: the devops agent as a Slack assistant

> **2026-12-08:** the chat moved from Slack to Telegram (one bot per agent, one long-lived chat each); the Home tab became a pinned dashboard message. Slack-specific parts below are history. Current design: `docs/home-server-devops-chat-plan.md`, "Telegram".

Status: **phases A to D deployed 2026-11-28.** Owner guide updated for Marvin (`docs/home-server-devops-owner-guide.md`). Builds on the deployed chat (phases 1 to 3, `docs/home-server-devops-chat-plan.md`) and the owner guide.

## Goal
Turn the working-but-plain chat into an assistant you want to talk to: a name and a voice, cards with buttons instead of walls of text, live progress while it works, fewer and better-timed messages, and memory that improves over weeks without becoming a way to plant instructions.

## Decisions (owner, 2026-11-28)
| Topic | Decision |
| --- | --- |
| Name | **Marvin** (Home Assistant stays "jarvis") |
| Persona | Friendly house steward: warm and polite, a little personal ("Morning! Quiet night."), still short. Says how sure it is; never alarmist; leads with what you need to do |
| Quiet hours | 22:00 to 07:00 SAST: only UNRESOLVED and root requests come through; the rest waits for the digest. Snooze buttons on top |
| Digest | Daily at 07:30 SAST, skipped when there is nothing to say. The Sunday weekly review stays |

## What we take from the sources
- **[Building always-on agents](https://claude.com/resources/articles/building-always-on-agents)** (already applied in phase 2): one inbox, one worker, timers, outbox; start quiet and earn attention.
- **[Components of agent memory](https://www.anthropic.com/research/components-of-agent-memory)**: memory as layers. Transcripts are the ground truth and searchable. Short memory notes sit above them, a tiny index is injected into every run, and offline "dreaming" checks notes against transcripts, merges and prunes. Keep the injected part small (long instruction files lower adherence). Store what the environment cannot show (verified rules and their basis), not state a command can read. Record whether a fact is confirmed. Its main warning: a wrong note is trusted in every later session.
- **[OpenAI dots](https://openai.com/index/introducing-dots/)**: a named assistant you make your own. Messages are progress, questions or decisions. Background work is read-only; consequential actions are drafted, then approved; some actions always stay with the human. There is an activity view, a pause switch, rules for act-alone, ask and block, and continuity across channels. Quiet hours, snooze and feedback are not in it; we add them.
- **[Slack Block Kit](https://docs.slack.dev/reference/block-kit/blocks/) and Socket Mode**: buttons need either a public Request URL or **Socket Mode**. Socket Mode is an outbound websocket (app-level `xapp-` token, `apps.connections.open`, envelopes acknowledged by `envelope_id`). It carries `block_actions`, slash commands, `app_home_opened` and message events, so the server still listens on nothing and polling goes away. Useful blocks: header, section (fields, accessory button), context, actions (up to 25 elements), markdown (for model output, 12,000 characters per message), table (100 rows), plan and task cards. Agent extras (`assistant.threads.setStatus`, `chat.startStream` with task timelines, suggested prompts) exist, but the newer "agent sessions" API is replacing parts of them, so they come last and are optional.

## Design
### A. Marvin in Slack (Socket Mode, cards, buttons, App Home)
- **Transport:** the gateway switches from polling to a Socket Mode websocket (stdlib client: TLS, upgrade, frames, ping, reconnect on `disconnect`). It still runs as the unprivileged gateway user, holds both tokens (`xoxb-` bot, `xapp-` app-level) via `LoadCredential`, and still only connects outward. Every event is checked for the owner's user ID before anything happens, and each envelope is acknowledged at once. Polling stays as a fallback if the socket cannot connect.
- **Cards:** every notification is a Block Kit card. A header shows a status emoji and a title, fields show the alert, stage, duration and ID, a section holds the summary, and a context line shows time and session. Buttons are context-dependent:
  - incident: **Details**, **Snooze 1h**, **Stop** (only while running)
  - root request: **Approve with Face ID** (a link button to the tailnet page; Slack cannot do the passkey), **Deny**
  - root command: one message that updates in place, from "running" to "exit 0" (instead of two messages)
  - note proposal: **Keep**, **Discard** (part D)
  Button clicks become the same inbox commands as typed words, so the root handler and its checks stay the single place where things happen.
- **Agent replies** use a markdown block (model output renders properly). Links in model output are reduced to their text unless they point at our own tailnet host, so a log line cannot become a clickable phishing link.
- **App Home** (Marvin's Home tab): a live dashboard, republished after every run. It shows the server summary (the `status` table), open incidents, a pending root request with its buttons, recent activity, saved notes, quiet-hours and digest settings with toggles, and pause and resume.
- **Slash command** `/marvin` (`/marvin status`, `/marvin pause`, ...) alongside the plain words, which keep working.
- **Persona:** a short "Voice" section at the top of the runbook: who Marvin is (the house steward of the Lenovo), how it speaks, and what it never does (no alarmism, no jokes about outages in progress, no hostnames or secrets). Replies stay a few lines. The persona never changes the rules.

### B. Live progress while Marvin works
- Run Claude with `--output-format stream-json` and turn tool calls into a progress card in the incident's thread, updated with `chat.update` at most every few seconds. Example: "Checking status... ✓, reading sabnzbd logs... ✓, restarting sabnzbd...". The card ends with the outcome. This uses only stable APIs.
- Optional later: Slack's `chat.startStream` task timeline and `assistant.threads.setStatus` ("Marvin is reading logs...") once the agent-sessions API settles.

### C. Attention: quiet hours, snooze, digest, feedback
- Each outgoing message gets a class: **decision** (root request, a question that blocks work), **problem** (UNRESOLVED), **progress** (RESOLVED, follow-ups, chat replies), **digest**.
- During quiet hours (22:00 to 07:00 SAST) and while snoozed, only decisions and problems are sent; the rest is held and summarised in the 07:30 digest. Snooze: buttons for 1 hour or until the morning, `snooze` and `unsnooze` words, and a toggle on App Home.
- **Morning digest** at 07:30: one card listing what happened since the last digest (auto-fixes, chats, anything held) and anything still open. It is not sent when there is nothing to report.
- **Feedback:** 👍/👎 buttons on Marvin's replies, recorded with the run. Dreaming reads them (D).

### D. Memory that improves without becoming a backdoor
Layers, following the memory article:
| Layer | What | Written by | In every prompt? |
| --- | --- | --- | --- |
| Transcripts | Incident logs and Claude session files (already kept) | automatic | no; searched with a new read-only `ops history <words>` (full-text search over incident logs) |
| Owner notes | Your preferences (already built) | Marvin, only in runs you started, when you ask | yes |
| House notes | Verified facts about this server ("flaresolverr has no healthcheck; expected"), each with its basis and confirmed or unconfirmed status | **proposed** by Marvin (`ops propose-note`), kept only when you tap **Keep** | yes, as a short index |
| Incidents | An incident record (open, resolved, linked notifications, sessions, follow-ups) | the worker | open ones, as one line each |
| Index | The header above: notes, house notes, open incidents, last notifications | the launcher | yes, kept under about 2 KB |
- **Dreaming:** a weekly read-only consolidation run (Sunday, after the review). It reads the week's transcripts and feedback, checks house notes against them, and proposes merges, corrections and removals as **Keep/Discard** cards. Nothing changes without a tap.
- **Why proposals:** the memory article's main failure is a wrong note trusted forever, and ours adds a hostile one. Making every house-note change an owner tap keeps both out, at almost no cost, because a button is one tap.
- **Sessions:** incident threads keep resuming their own session (Claude Code compacts long sessions by itself). The "continue the last chat for 30 minutes" rule stays, but continuity comes mainly from the index and `ops history`, so a fresh session still knows the house.

## Phases
1. **A**: Socket Mode, cards and buttons, App Home, `/marvin`, persona. **Deployed 2026-11-28.** Code: `slack_socket.py` (stdlib websocket client), `cards.py` (root-side Block Kit builders), gateway Socket Mode, buttons, slash command and Home publishing, `slack-app-manifest.yaml`, and the runbook "Voice" section; tests in `test_marvin.py` (115 tests pass on the Mac and the server). The app-level token is at `/etc/home-server-devops/slack-app-token` (root, 0600; an empty file keeps the gateway on polling). Verified: one long-lived outbound websocket to Slack's edge with no fallback in the log; a weekly card and the Home tab published; the owner checked the status card (instant), `/marvin help`, the Home tab and Refresh, a free-text reply in the new voice and the card layout. Found while reviewing: a failed Home publish (before the manifest update) would have blocked the outbox, so Home updates are now disposable.
2. **B**: live progress card. **Deployed 2026-11-28.** Claude runs with `--output-format stream-json --verbose` (verified on the server: `tool_use` and `tool_result` events with IDs, and a final `result` event with the same fields as before, including `stop_reason: tool_deferred` and `deferred_tool_use`). `Progress` in `devops_run.py` updates one card in place at most every 2.5 s. Step names come only from allowlisted `ops` subcommands and validated names. A good alert outcome replaces the card; one that needs the owner collapses it and posts a new, buzzing message; chats turn "On it…" into the answer; a root request shows "waiting for your approval" and the same card continues after the decision. Final cards carry a "What I did" line, and the weekly review stays quiet. Tests in `test_progress.py` (123 pass on the Mac and the server). Live drill: an unknown alert code produced a progress card that became "All good" in place, with no errors.
3. **C**: quiet hours, snooze, digest, feedback. **Deployed 2026-11-28.** `attention.py` classifies messages: root requests, problems and the owner's own conversations always go out; "fixed it" and "all good" are held during quiet hours (22:00 to 07:00 SAST, `MARVIN_QUIET_HOURS`) or a snooze, with no live card. `devops_run.py digest` (timer at 07:30) sends one card only when there is something to say, and waits while snoozed. A snooze that ends, or `unsnooze`, releases what was held on the next dispatch tick. Snooze words and buttons (cards, Home tab), and 👍/👎 recorded to `feedback.jsonl` with an ephemeral thanks. Tests in `test_attention.py` (139 pass). Drill: snoozed from Slack, an all-good drill alert was held with nothing sent, `unsnooze`, and the "While you were snoozed" card arrived on the next tick. **Bug found in the drill:** two buttons in one block shared an `action_id`, so Slack rejected the Home view (`invalid_arguments`); the thumbs pair had the same flaw. Each button now has its own ID, and a test checks every card and view.
4. **D**: house notes with Keep/Discard, incidents, `ops history`, weekly dreaming, the index. **Deployed 2026-11-28.** Incidents and house notes live in `events.db`; `ops history`, `ops propose-note` and `ops retire-note` are new sudoers entries; the weekly timer also queues a `dream` run; weekly and dream runs are read-only in `ops` itself. Tests in `test_memory.py` (154 pass on the Mac and the server). Drills: in a weekly run `restart` and `exec` were refused through the real sudoers path while `history` worked; asked to check flaresolverr, Marvin proposed house note #1 with the `ops status` evidence as basis, the owner tapped Keep, and the note appeared in the prompt index.
Each phase is deployed and drilled before the next, as before.

## Risks
- **Socket Mode adds a long-lived websocket client** written on the standard library. Mitigations: small and tested; an automatic polling fallback; ntfy as the last fallback.
- **Buttons are a new input path.** Each click is checked for the owner's user ID, mapped to the same fixed command set, and validated again by the root handler. Root still needs the passkey or a code; Slack buttons can never approve root on their own.
- **Persona drift.** The voice lives in one short runbook section, and the rules always win.
