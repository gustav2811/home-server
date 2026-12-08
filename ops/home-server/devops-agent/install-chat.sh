#!/usr/bin/env bash
# Phone chat, event worker and emergency elevation (phases 1 to 3): Telegram gateway, root command handler,
# event inbox, worker, notification IDs, elevation hook, approval page. Runs install.sh first (ops wrapper, sudoers, state directories).
# Run as root from a staged copy of this directory. Idempotent. Never changes the stage
# file, timer enablement or the Claude credential; sudoers comes only from install.sh (visudo-checked). The gateway only starts once both
# /etc/home-server-devops/telegram-marvin-token and chat.json exist (setup: docs/home-server-devops-chat-plan.md, "Telegram setup").
set -euo pipefail
cd "$(dirname "$0")"
(( EUID == 0 )) || { echo "run as root" >&2; exit 2; }
python3 -m py_compile chat_gateway.py chat_root.py devops_run.py devops_events.py ops.py elevation.py elevation_hook.py approve_web.py cards.py claude_auth.py attention.py curator.py curate shelf_covers.py
python3 -c 'import json,sys; json.load(open("agent-settings.json"))'
./install.sh
install -d -m 0755 -o root -g root /opt/home-server-devops/bin
install -m 0644 -o root -g root home-server-devops-chat.sysusers /etc/sysusers.d/home-server-devops-chat.conf
install -m 0644 -o root -g root home-server-devops-chat.tmpfiles /etc/tmpfiles.d/home-server-devops-chat.conf
install -m 0644 -o root -g root home-server-devops-approve.sysusers /etc/sysusers.d/home-server-devops-approve.conf
install -m 0644 -o root -g root home-server-devops-approve.tmpfiles /etc/tmpfiles.d/home-server-devops-approve.conf
install -m 0644 -o root -g root home-server-curator.sysusers /etc/sysusers.d/home-server-curator.conf
install -m 0644 -o root -g root home-server-curator.tmpfiles /etc/tmpfiles.d/home-server-curator.conf
systemd-sysusers /etc/sysusers.d/home-server-devops-chat.conf /etc/sysusers.d/home-server-devops-approve.conf /etc/sysusers.d/home-server-curator.conf
systemd-tmpfiles --create /etc/tmpfiles.d/home-server-devops-chat.conf /etc/tmpfiles.d/home-server-devops-approve.conf /etc/tmpfiles.d/home-server-curator.conf
# Modules first: devops_run.py imports chat_root and devops_events; chat_root imports devops_events.
install -m 0644 -o root -g root devops_events.py /opt/home-server-devops/bin/devops_events.py
install -m 0644 -o root -g root cards.py /opt/home-server-devops/bin/cards.py
install -m 0644 -o root -g root attention.py /opt/home-server-devops/bin/attention.py
install -m 0755 -o root -g root claude_auth.py /opt/home-server-devops/bin/claude_auth.py
rm -f /opt/home-server-devops/bin/slack_socket.py  # Slack gateway retired 2026-12
install -m 0644 -o root -g root elevation.py /opt/home-server-devops/bin/elevation.py
install -m 0755 -o root -g root approve_web.py /opt/home-server-devops/bin/approve_web.py
install -d -m 0755 -o root -g root /opt/home-server-devops/hooks
install -m 0755 -o root -g root elevation_hook.py /opt/home-server-devops/hooks/elevation_hook.py
install -m 0644 -o root -g root agent-settings.json /opt/home-server-devops/agent-settings.json
install -m 0755 -o root -g root curator.py /opt/home-server-devops/bin/curator.py
install -m 0755 -o root -g root curate /opt/home-server-devops/bin/curate
install -m 0644 -o root -g root shelf_covers.py /opt/home-server-devops/bin/shelf_covers.py
python3 -c "import PIL" 2>/dev/null || echo "warning: python3-pil missing; shelf covers will be refused (apt install python3-pil fonts-bebas-neue fonts-league-spartan fonts-ebgaramond)"
visudo -cf 91-home-server-curator
install -m 0440 -o root -g root 91-home-server-curator /etc/sudoers.d/91-home-server-curator
visudo -c >/dev/null
install -m 0644 -o root -g root CURATOR.md /opt/home-server-devops/CURATOR.md
[[ -f /etc/home-server-devops/curator.json ]] || install -m 0644 -o root -g root curator.json.example /etc/home-server-devops/curator.json
install -m 0755 -o root -g root chat_root.py /opt/home-server-devops/bin/chat_root.py
install -m 0755 -o root -g root chat_gateway.py /opt/home-server-devops/bin/chat_gateway.py
install -m 0755 -o root -g root devops_run.py /opt/home-server-devops/bin/devops_run.py
install -m 0644 -o root -g root RUNBOOK.md /opt/home-server-devops/RUNBOOK.md
for u in home-server-devops-chat.service home-server-devops-chat-inbox.service home-server-devops-chat-inbox.path \
         home-server-devops-worker.service home-server-devops-dispatch.service home-server-devops-weekly.service \
         home-server-devops-dispatch.timer home-server-devops-weekly.timer \
         home-server-devops-approve.service home-server-devops-approve-decisions.path home-server-devops-approve-decisions.service \
         home-server-devops-digest.service home-server-devops-digest.timer \
         home-server-curator.service home-server-curator.timer home-server-curator-post.service home-server-curator-post.timer; do
  install -m 0644 -o root -g root "$u" "/etc/systemd/system/$u"
done
systemctl daemon-reload
systemctl enable --now home-server-devops-chat-inbox.path home-server-devops-approve-decisions.path
# The digest timer is enabled once; if the owner disables it later, a reinstall leaves it off.
if [[ ! -f /var/lib/home-server-devops/digest-timer-enabled-once ]]; then
  systemctl enable --now home-server-devops-digest.timer
  touch /var/lib/home-server-devops/digest-timer-enabled-once
fi
# Curator: the timers start only once its Jellyfin key exists (setup: docs/home-server-curator.md).
if [[ -s /etc/home-server-devops/curator/jellyfin.token ]]; then
  chmod 0600 /etc/home-server-devops/curator/*.token
  systemctl enable --now home-server-curator.timer home-server-curator-post.timer
  echo "curator timers enabled"
else
  echo "curator installed but not scheduled: write /etc/home-server-devops/curator/jellyfin.token first"
fi
# Approval page: only with a config (elevation.json, from elevation.json.example). Publishing it on the
# tailnet is a separate, explicit step: tailscale serve --bg --https=8460 http://127.0.0.1:8787
if [[ -f /etc/home-server-devops/elevation.json ]]; then
  chmod 0644 /etc/home-server-devops/elevation.json
  systemctl enable home-server-devops-approve.service
  systemctl restart home-server-devops-approve.service
fi
# Claude credential: the Console API key, when present, replaces the subscription token (claude_auth.py).
if [[ -f /etc/home-server-devops/anthropic-api-key ]]; then
  chmod 0600 /etc/home-server-devops/anthropic-api-key
  chown root:root /etc/home-server-devops/anthropic-api-key
fi
if [[ -f /etc/home-server-devops/telegram-marvin-token && -f /etc/home-server-devops/chat.json ]]; then
  # The curator's bot is optional: an empty file sends its cards to Marvin's chat.
  [[ -f /etc/home-server-devops/telegram-curator-token ]] || install -m 0600 -o root -g root /dev/null /etc/home-server-devops/telegram-curator-token
  for f in telegram-marvin-token telegram-curator-token; do
    chmod 0600 "/etc/home-server-devops/$f"
    chown root:root "/etc/home-server-devops/$f"
  done
  chmod 0644 /etc/home-server-devops/chat.json
  systemctl enable home-server-devops-chat.service
  systemctl restart home-server-devops-chat.service
  echo "gateway enabled and (re)started"
else
  echo "gateway installed but not started: create telegram-marvin-token and chat.json first"
fi
