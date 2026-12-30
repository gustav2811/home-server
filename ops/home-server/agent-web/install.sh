#!/usr/bin/env bash
# The shared browser for agents. Run as root from a staged copy of this directory. Idempotent.
# Keeps an existing web.json and key. The socket only opens once there is a key (set-key).
set -euo pipefail
cd "$(dirname "$0")"
(( EUID == 0 )) || { echo "run as root" >&2; exit 2; }
PYTHONDONTWRITEBYTECODE=1 AGENT_WEB_CONFIG=web.json.example python3 broker.py check-config >/dev/null
python3 -c 'import ast; ast.parse(open("web").read())'
bash -n set-key
install -m 0644 -o root -g root home-server-web.sysusers /etc/sysusers.d/home-server-web.conf
systemd-sysusers /etc/sysusers.d/home-server-web.conf
install -d -m 0755 -o root -g root /opt/home-server-web/bin /etc/home-server-web
install -m 0755 -o root -g root broker.py web set-key /opt/home-server-web/bin/
[[ ! -e /usr/local/bin/web || $(readlink /usr/local/bin/web) == /opt/home-server-web/bin/web ]] || { echo "/usr/local/bin/web already exists" >&2; exit 1; }
ln -sfn /opt/home-server-web/bin/web /usr/local/bin/web
[[ -f /etc/home-server-web/web.json ]] || install -m 0644 -o root -g root web.json.example /etc/home-server-web/web.json
/opt/home-server-web/bin/broker.py check-config
install -m 0644 -o root -g root home-server-web.socket home-server-web.service /etc/systemd/system/
systemctl daemon-reload
if [[ -s /etc/home-server-web/cloudflare-key ]]; then
  chmod 0600 /etc/home-server-web/cloudflare-key; chown root:root /etc/home-server-web/cloudflare-key
  systemctl stop home-server-web.service
  systemctl enable --now home-server-web.socket
  echo "shared browser ready"
else
  echo "installed, not switched on: the owner runs  sudo /opt/home-server-web/bin/set-key"
fi
