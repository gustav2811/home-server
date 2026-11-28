#!/usr/bin/env bash
# Run as root from a staged copy of this directory. Idempotent. Never changes
# an existing stage file, SSH config, or other sudoers files.
set -euo pipefail
cd "$(dirname "$0")"
visudo -cf 90-home-server-devops
python3 -m py_compile ops.py
install -d -m 0755 -o root -g root /opt/home-server-devops /opt/home-server-devops/bin
install -m 0755 -o root -g root ops.py /opt/home-server-devops/bin/ops
install -m 0644 -o root -g root home-server-devops.sysusers /etc/sysusers.d/home-server-devops.conf
install -m 0644 -o root -g root home-server-devops.tmpfiles /etc/tmpfiles.d/home-server-devops.conf
systemd-sysusers /etc/sysusers.d/home-server-devops.conf
systemd-tmpfiles --create /etc/tmpfiles.d/home-server-devops.conf
# Read-only cloud access: non-secret settings only. Tokens go in /etc/home-server-devops/cloud/<provider>.token
# (root, 0600), written by the owner; this script never creates or prints them.
[[ -f /etc/home-server-devops/cloud.json ]] || install -m 0644 -o root -g root cloud.json.example /etc/home-server-devops/cloud.json
[[ -f /etc/home-server-devops/stage ]] || { echo 1 > /etc/home-server-devops/stage; chmod 0644 /etc/home-server-devops/stage; }
install -m 0440 -o root -g root 90-home-server-devops /etc/sudoers.d/90-home-server-devops
visudo -c
echo "installed; stage=$(cat /etc/home-server-devops/stage)"
