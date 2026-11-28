# Devops agent: owner guide

One page for running the home-server devops agent from your phone. The design and drill records are in `docs/home-server-devops-chat-plan.md`.

## What it does
- Watches the server. When a failure lasts 20 minutes, it diagnoses it, fixes what the runbook allows, and sends you a short Slack message.
- Answers you in Slack: ask questions, give instructions, ask for details.
- Asks you before it does anything as root. You approve one command with Face ID (or an authenticator code), for one run, at most 30 minutes.

## Before you leave: phone checklist
- [ ] **Slack** app signed in to your personal devops workspace (not the work one), with notifications on. Two-factor authentication on for that account.
- [ ] **Tailscale** app signed in and connected. The approval page only opens on the tailnet.
- [ ] **Passkey** registered (done 2026-11-28, "iPhone"). Test: any root request link should offer Face ID.
- [ ] **Authenticator** entry `home-server-devops` added. Test: the code changes every 30 seconds.
- [ ] **ntfy** app still subscribed. It is the fallback when Slack or the gateway is down.

## Messages you will get
| Title | Means | Do |
| --- | --- | --- |
| `RESOLVED: <alert> #a7f3` | It fixed something | Nothing. Reply `details` in the thread if curious |
| `UNRESOLVED: <alert> #a7f3` | It could not fix it, or it is not allowed to | Read "Owner action". Reply in the thread to ask or steer |
| `NO-ACTION-NEEDED` | Looked, nothing to do | Nothing |
| `weekly: all clear` | Sunday review, quiet week | Nothing |
| `ROOT REQUESTED #a7f3` | It wants to run one command as root | See "Approving root" below |
| `root: <command>` / `root exit N` | A root command you approved is running or has finished | Watch. Send `revoke` to stop it |
| `FAILED: <kind> event` | The worker itself broke | Check over SSH when you can |

## Talking to it
- **Any text** goes to the agent. It answers in a few lines.
- **Reply in a notification's thread** to continue that incident with full context.
- **A new message** continues your last chat if it was under 30 minutes ago; otherwise it starts fresh.
- Ask it to **remember** a preference ("don't restart Home Assistant after 18:00"). You will see `Noted:` under its reply, and it follows the note on every later run.
- It can schedule its own **follow-ups** (for example "check again in 30 minutes"). The result comes back in the same thread.
- It can do what the runbook allows (restarts, logs, disk prune, compose override fixes at stage 2) when you ask. It cannot widen its own powers. Anything more goes through a root request.

## Commands (send the word on its own)
| Command | Effect |
| --- | --- |
| `status` | Five-line server summary (answered without the agent) |
| `details` / `details a7f3` | Full report for a notification (or reply `details` in its thread) |
| `stop` | Kill the running agent session |
| `pause` | **Kill switch:** stage 1, alert dispatch off, queued work cancelled, root revoked |
| `resume` | Alert dispatch back on (the stage stays 1 until you raise it over SSH) |
| `forget` | Clear all saved notes |
| `approve 123456` | Approve the pending root request with your authenticator code |
| `deny` | Refuse the pending root request |
| `revoke` | End root now, kill running root commands, deny pending requests |
| `help` | This list |

## Approving root
1. Open the `ROOT REQUESTED` message. Read the **Command** and **Why** lines. They are exactly what will run.
2. **Approve only if** the command matches the reason, you understand it, and it does not read secrets, delete data, touch the collector spool, change sudoers, SSH, Tailscale or the firewall, install packages or reboot. When unsure: `deny`, then ask it in the thread what it is trying to do.
3. Tap **Approve with Face ID** (needs Tailscale on). If the page will not open, reply `approve <code>` from your authenticator app instead.
4. Watch the `root:` messages. Send `revoke` at any time. Root ends by itself when that run finishes, or after 30 minutes.
5. If you do nothing, the request expires after 15 minutes and counts as denied.

## When something is down
| Down | What still works |
| --- | --- |
| Slack or the gateway | Notifications arrive in **ntfy** instead (after about 3 minutes). Commands need SSH |
| Tailscale on the phone | Approve root with `approve <code>` in Slack |
| Claude (rate limit or auth) | Self-heal and watchdogs keep running; you get `UNRESOLVED` or nothing. `status` and `details` still work |
| The server | Nothing here helps. Healthchecks alerts tell you it is offline |

## Kill switches
- **Slack:** `revoke` (root only) or `pause` (everything automatic).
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
1. **Slack:** at api.slack.com/apps, open Home Server Ops, go to OAuth & Permissions, and revoke the token. In Slack account settings, sign the phone out. Notifications fall back to ntfy.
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
- The agent's Claude token expires about **2027-11-27**. Renew it before then (`claude setup-token`, then `check-auth.sh`; see the agent plan, phase 3).

## Where things are on the server
- Incident and chat logs: `/var/log/home-server-devops/incidents/` (one file per run). Commands: `ops.log`. Chat commands: `chat.log`.
- Root approvals and grants: `sudo /usr/bin/python3 /opt/home-server-devops/bin/elevation.py status`.
- Saved notes: `/var/lib/home-server-devops/owner-notes.md`.
