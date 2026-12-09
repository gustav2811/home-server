# Marvin: owner guide

One page for running **Marvin**, the home server's devops agent, from your phone. Design and drill records: `docs/home-server-devops-chat-plan.md` and `docs/home-server-devops-marvin-plan.md`.

## What it does
- Watches the server. When a failure lasts 20 minutes, it diagnoses it, fixes what the runbook allows, and tells you in a short card in its Telegram chat (you can watch it work: the card ticks off steps live).
- Answers you in Telegram: ask questions, give instructions, ask for details. The chat is one long conversation, so it remembers what you talked about.
- Asks you before it does anything as root. You approve one command with Face ID (or an authenticator code), for one run, at most 30 minutes.
- Keeps quiet at night (22:00 to 07:00): only problems and root requests get through; the rest comes in a 07:30 digest, which is skipped when there is nothing to say.
- Remembers only house facts you choose to keep, and searches its past incidents before guessing.
- **Dashboard** (pinned at the top of Marvin's chat, or send `/home`): status, anything waiting for you, open incidents, what it knows about the house, your preferences, and Pause / Snooze / Revoke buttons.
- The **curator** has its own chat: its cards (clear-outs, requests, tonight's programme) arrive there, and anything you type there is feedback for it.

## Before you leave: phone checklist
- [ ] **Telegram** signed in, with notifications on for the **Marvin** and **Curator** chats. Two-step verification (a Telegram password) on: whoever controls this account can talk to the agents.
- [ ] **Tailscale** app signed in and connected. The approval page only opens on the tailnet.
- [ ] **Passkey** registered (done 2026-11-28, "iPhone"). Test: any root request link should offer Face ID.
- [ ] **Authenticator** entry `home-server-devops` added. Test: the code changes every 30 seconds.
- [ ] **ntfy** app still subscribed. It is the fallback when Telegram or the gateway is down.

## Messages you will get
Cards with buttons. **Details** shows the full report, **Snooze 1h** silences progress messages, and 👍/👎 tells Marvin how it did (it uses this in its weekly tidy-up).
| Card | Means | Do |
| --- | --- | --- |
| 👀 `Looking into <alert>` | Working on it now (steps tick off) | Nothing; it turns into the result |
| ✅ `Fixed: <alert>` | It fixed something | Nothing. Swipe to reply if curious |
| ⚠️ `Needs you: <alert>` | It could not fix it, or it is not allowed to | Read "What I need from you". Swipe to reply to ask or steer |
| 👀 `All good` | Looked, nothing to do | Nothing |
| 🔐 `May I use root?` | It wants to run one command as root | See "Approving root" below |
| 🔐 `root running…` / `done ✓` | A root command you approved (one message, updated) | Watch. **Revoke root** stops it |
| 📝 `Noted: <fact>` | It verified a fact about the house and kept it (no approval needed) | Nothing. **Forget** if it's wrong; /memory lists everything it keeps |
| ☀️ `Morning!` / 🔔 `While you were snoozed` | What happened while it was being quiet | Read; reply for details |
| 🗓️ `Weekly check` / tidy-up | Sunday review and memory tidy-up (both read-only) | Nothing, unless it proposes notes |
| 🧹 `Clear out <series>?` | The curator suggests deleting a series nobody watches | **Delete files** (permanent: a second message asks you to confirm) or **Keep**. Arrives in the curator's chat |
| 🎟️ `Popular now: <film>` | A trending film you don't have | **Request** (Radarr searches) or **Skip**. Curator's chat |
| 🎬 `Tonight's programme` | What the curator changed overnight (sent at 07:35) | **Revert** any cover you don't like; write in the curator's chat to ask for changes. See `docs/home-server-curator.md` |
| `[Marvin] FAILED: <kind> event` | The worker itself broke | Check over SSH when you can |

## Talking to it
- **Any text** goes to the agent. It answers in a few lines.
- **One long conversation:** a plain message continues your ongoing chat with Marvin, however long ago it was. After 7 days (or 60 messages) it quietly starts a fresh session with a short recap of your last exchanges, so each message stays cheap.
- **Swipe to reply to a notification** to continue that incident with its own context instead.
- It **searches past incidents** before guessing, and keeps **facts** it verified (with how it knows) in its memory. No approval needed: each new one is posted with **Forget**, they fade after 90 days unless it sees them again, and /memory lists them all. Your preferences live there too, until you forget them.
- Ask it to **remember** a preference ("don't restart Home Assistant after 18:00"). You will see `Noted:` under its reply, and it follows the note on every later run.
- It can schedule its own **follow-ups** (for example "check again in 30 minutes"). The result comes back as a reply to the original notification.
- It can do what the runbook allows (restarts, logs, disk prune, compose override fixes at stage 2) when you ask. It cannot widen its own powers. Anything more goes through a root request.

## Commands (send the word on its own, with or without `/`; the menu button lists them)
| Command | Effect |
| --- | --- |
| `status` | Five-line server summary (answered without the agent) |
| `details` / `details a7f3` | Full report for a notification (or swipe-reply `details` to it) |
| `stop` | Kill the running agent session |
| `pause` | **Kill switch:** stage 1, alert dispatch off, queued work cancelled, root revoked |
| `resume` | Alert dispatch back on (the stage stays 1 until you raise it over SSH) |
| `forget` | Clear all your saved preferences |
| `snooze` / `snooze 3h` / `snooze morning` | Only problems and root requests for a while; the rest is summarised after |
| `unsnooze` | Back to normal; what was held arrives within 5 minutes |
| `approve 123456` | Approve the pending root request with your authenticator code |
| `deny` | Refuse the pending root request |
| `revoke` | End root now, kill running root commands, deny pending requests |
| `help` | This list |

## Approving root
1. Open the `ROOT REQUESTED` message. Read the **Command** and **Why** lines. They are exactly what will run.
2. **Approve only if** the command matches the reason, you understand it, and it does not read secrets, delete data, touch the collector spool, change sudoers, SSH, Tailscale or the firewall, install packages or reboot. When unsure: `deny`, then swipe-reply to ask what it is trying to do.
3. Tap **Approve with Face ID** (needs Tailscale on). If the page will not open, reply `approve <code>` from your authenticator app instead.
4. Watch the `root:` messages. Send `revoke` at any time. Root ends by itself when that run finishes, or after 30 minutes.
5. If you do nothing, the request expires after 15 minutes and counts as denied.

## When something is down
| Down | What still works |
| --- | --- |
| Telegram or the gateway | Notifications arrive in **ntfy** instead (after about 3 minutes). Commands need SSH |
| Tailscale on the phone | Approve root with `approve <code>` in Marvin's chat |
| Claude (credits used up, spend limit hit, or auth) | Self-heal and watchdogs keep running; you get `UNRESOLVED` or nothing. `status` and `details` still work |
| The server | Nothing here helps. Healthchecks alerts tell you it is offline |

## Kill switches
- **Telegram:** `revoke` (root only) or `pause` (everything automatic), in Marvin's chat.
- **SSH** (from `~` on the Mac; away from home add `-o HostName=home-server.tail26188d.ts.net -o HostKeyAlias=192.168.10.78`):
  ```bash
  ssh home-server 'sudo /usr/bin/python3 /opt/home-server-devops/bin/elevation.py revoke'
  ```
  ```bash
  ssh home-server 'sudo systemctl disable --now home-server-devops-dispatch.timer home-server-devops-weekly.timer'
  ```
  ```bash
  ssh home-server 'sudo tailscale serve --https=8460 off'
  ```
  The first ends root. The second stops all automatic runs (`enable --now` starts them again). The third takes the approval page off the tailnet.
- **Raise the stage again after `pause`** (stage 2 allows compose override edits):
  ```bash
  ssh -t home-server 'echo 2 | sudo tee /etc/home-server-devops/stage'
  ```

## Lost phone or leaked access
1. **Telegram:** from another device, Settings, Devices, terminate the lost phone's session. If a bot token may have leaked, message @BotFather, `/revoke` and pick the bot (Marvin, Curator), then put the new token on the server (see the chat plan, "Telegram setup"). Notifications fall back to ntfy meanwhile.
2. **Root approval:** from the Mac, `ssh -t home-server 'sudo /usr/bin/python3 /opt/home-server-devops/bin/elevation.py revoke'`, then remove the passkey with `ssh -t home-server 'sudoedit /etc/home-server-devops/passkeys.json'` (delete the entry, or replace the contents with `[]`).
3. **Authenticator:** create a new secret and scan it on the new phone. Unlock sudo first with `ssh -tt home-server 'sudo -v'`, because the pipe below cannot prompt:
   ```bash
   ssh home-server 'sudo -n /usr/bin/python3 /opt/home-server-devops/bin/elevation.py totp-enrol --force' | tail -1 | tr -d '\r' | qrencode -t ansiutf8
   ```
4. **New passkey:** `ssh -t home-server 'sudo /usr/bin/python3 /opt/home-server-devops/bin/elevation.py passkey-enrol'`, then open the printed link on the new phone within 10 minutes.
5. **Tailscale:** remove the lost device in the Tailscale admin console.

## Limits worth knowing
- Alert sessions: at most 4 a day, 30 minutes apart, 20 minutes each; the same failure set is handled at most once per 3 hours.
- Chat: 40 agent runs a day. Root: one run, 30 minutes; requests expire after 15 minutes; five wrong codes lock code approval for 15 minutes.
- Claude runs bill to your **Console API credits** (key in `/etc/home-server-devops/anthropic-api-key`). Keep a monthly spend limit set in the Console; when it is reached, runs fail until next month or until you raise it. Estimated use is about US$15 to 25 a month. If the key file is removed, the agents fall back to the old subscription token (expires about 2027-11-27). Check either with `sudo ./check-auth.sh`.

## Where things are on the server
- Incident and chat logs: `/var/log/home-server-devops/incidents/` (one file per run). Commands: `ops.log`. Chat commands: `chat.log`.
- Root approvals and grants: `sudo /usr/bin/python3 /opt/home-server-devops/bin/elevation.py status`.
- Saved notes: `/var/lib/home-server-devops/owner-notes.md`.
