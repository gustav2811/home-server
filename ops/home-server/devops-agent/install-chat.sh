#!/usr/bin/env bash
# Phase 1 of the phone chat: Telegram gateway, root command handler, notification IDs.
# Run as root from a staged copy of this directory. Idempotent. Does not touch the stage
# file, sudoers or the OAuth token. The gateway only starts once both
# /etc/home-server-devops/telegram-token and chat.json exist (setup: docs/home-server-devops-chat-plan.md, "Phase 1 setup").
set -euo pipefail
cd "$(dirname "$0")"
(( EUID == 0 )) || { echo "run as root" >&2; exit 2; }
python3 -m py_compile chat_gateway.py chat_root.py devops_run.py
install -d -m 0755 -o root -g root /opt/home-server-devops/bin
install -m 0644 -o root -g root home-server-devops-chat.sysusers /etc/sysusers.d/home-server-devops-chat.conf
install -m 0644 -o root -g root home-server-devops-chat.tmpfiles /etc/tmpfiles.d/home-server-devops-chat.conf
systemd-sysusers /etc/sysusers.d/home-server-devops-chat.conf
systemd-tmpfiles --create /etc/tmpfiles.d/home-server-devops-chat.conf
# chat_root.py must land before devops_run.py, which imports it.
install -m 0755 -o root -g root chat_root.py /opt/home-server-devops/bin/chat_root.py
install -m 0755 -o root -g root chat_gateway.py /opt/home-server-devops/bin/chat_gateway.py
install -m 0755 -o root -g root devops_run.py /opt/home-server-devops/bin/devops_run.py
for u in home-server-devops-chat.service home-server-devops-chat-inbox.service home-server-devops-chat-inbox.path; do
  install -m 0644 -o root -g root "$u" "/etc/systemd/system/$u"
done
systemctl daemon-reload
systemctl enable --now home-server-devops-chat-inbox.path
if [[ -f /etc/home-server-devops/telegram-token && -f /etc/home-server-devops/chat.json ]]; then
  chmod 0600 /etc/home-server-devops/telegram-token
  chown root:root /etc/home-server-devops/telegram-token
  chmod 0644 /etc/home-server-devops/chat.json
  systemctl enable home-server-devops-chat.service
  systemctl restart home-server-devops-chat.service
  echo "gateway enabled and (re)started"
else
  echo "gateway installed but not started: create telegram-token and chat.json first"
fi
