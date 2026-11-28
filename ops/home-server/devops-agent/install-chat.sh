#!/usr/bin/env bash
# Phone chat and event worker (phases 1 and 2): Slack gateway, root command handler, event inbox,
# worker, notification IDs. Runs install.sh first (ops wrapper, sudoers, state directories).
# Run as root from a staged copy of this directory. Idempotent. Never changes the stage
# file, timer enablement or the OAuth token; sudoers comes only from install.sh (visudo-checked). The gateway only starts once both
# /etc/home-server-devops/slack-token and chat.json exist (setup: docs/home-server-devops-chat-plan.md, "Phase 1 setup").
set -euo pipefail
cd "$(dirname "$0")"
(( EUID == 0 )) || { echo "run as root" >&2; exit 2; }
python3 -m py_compile chat_gateway.py chat_root.py devops_run.py devops_events.py ops.py
./install.sh
install -d -m 0755 -o root -g root /opt/home-server-devops/bin
install -m 0644 -o root -g root home-server-devops-chat.sysusers /etc/sysusers.d/home-server-devops-chat.conf
install -m 0644 -o root -g root home-server-devops-chat.tmpfiles /etc/tmpfiles.d/home-server-devops-chat.conf
systemd-sysusers /etc/sysusers.d/home-server-devops-chat.conf
systemd-tmpfiles --create /etc/tmpfiles.d/home-server-devops-chat.conf
# Modules first: devops_run.py imports chat_root and devops_events; chat_root imports devops_events.
install -m 0644 -o root -g root devops_events.py /opt/home-server-devops/bin/devops_events.py
install -m 0755 -o root -g root chat_root.py /opt/home-server-devops/bin/chat_root.py
install -m 0755 -o root -g root chat_gateway.py /opt/home-server-devops/bin/chat_gateway.py
install -m 0755 -o root -g root devops_run.py /opt/home-server-devops/bin/devops_run.py
install -m 0644 -o root -g root RUNBOOK.md /opt/home-server-devops/RUNBOOK.md
for u in home-server-devops-chat.service home-server-devops-chat-inbox.service home-server-devops-chat-inbox.path \
         home-server-devops-worker.service home-server-devops-dispatch.service home-server-devops-weekly.service \
         home-server-devops-dispatch.timer home-server-devops-weekly.timer; do
  install -m 0644 -o root -g root "$u" "/etc/systemd/system/$u"
done
systemctl daemon-reload
systemctl enable --now home-server-devops-chat-inbox.path
if [[ -f /etc/home-server-devops/slack-token && -f /etc/home-server-devops/chat.json ]]; then
  chmod 0600 /etc/home-server-devops/slack-token
  chown root:root /etc/home-server-devops/slack-token
  chmod 0644 /etc/home-server-devops/chat.json
  systemctl enable home-server-devops-chat.service
  systemctl restart home-server-devops-chat.service
  echo "gateway enabled and (re)started"
else
  echo "gateway installed but not started: create slack-token and chat.json first"
fi
