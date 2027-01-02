#!/bin/bash
# Set up the tv.klingbiel.org relay on a fresh Ubuntu 26.04 or 24.04 server.
# Safe to run again. Holds no secrets and asks for none.
#
# From the Mac, in the repo root:
#   git archive HEAD ops/home-server | ssh root@<relay> 'mkdir -p /root/home-server && tar x -C /root/home-server'
#   ssh -t root@<relay> /root/home-server/ops/home-server/jellyfin/relay/setup.sh
#
#   setup.sh             install everything, then join Tailscale (prints a link
#                        that the tailnet owner opens and approves)
#   setup.sh --lock-ssh  close SSH to the internet; run it over Tailscale
#   setup.sh --check     report the state, change nothing
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
OPS=$(cd "$HERE/../.." && pwd)
HOME_EDGE=100.65.165.88
HOME_PORT=8921
TAG=tag:media-edge

say() { printf '\n== %s\n' "$*"; }
die() { printf 'STOP: %s\n' "$*" >&2; exit 1; }
warn() { printf '!!!!  %s\n' "$@" >&2; }
# True when this SSH session came in over the tailnet.
over_tailnet() { case "$(echo "${SSH_CONNECTION:-}" | cut -d' ' -f3)" in 100.*) ;; *) return 1 ;; esac; }

[ "$(id -u)" = 0 ] || die "run as root"

check() {
  local failed=0 n p
  report() {  # report <0 if fine> <text if fine> <text if not>
    if [ "$1" = 0 ]; then printf 'ok    %s\n' "$2"; else printf 'FAIL  %s\n' "$3"; failed=1; fi
  }
  yes() { if "$@" >/dev/null 2>&1; then echo 0; else echo 1; fi; }
  input() { nft list chain inet jellyfin_edge input 2>/dev/null || true; }
  reaches() { timeout "$2" bash -c "exec 3<>/dev/tcp/$HOME_EDGE/$1"; }

  report "$(input | yes grep 'policy drop')" "firewall loaded, default drop" "firewall not loaded"
  # Count ranges in the live set, not the cached file.
  n=$({ nft list set inet jellyfin_edge za_v4 2>/dev/null || true; } | { grep -o '[0-9.]*/[0-9]*\|[0-9.]*-[0-9.]*' || true; } | wc -l)
  report "$(yes test "$n" -gt 100)" "South Africa list loaded ($n ranges)" "South Africa list empty: 443 is closed to everyone"
  report "$(yes systemctl is-active jellyfin-edge-geo-update.timer)" "weekly list refresh on" "list refresh timer off"
  report "$(yes systemctl is-active haproxy)" "haproxy running" "haproxy not running"
  if input | grep -q setup-ssh; then n=1; else n=0; fi
  report "$n" "no setup rule: SSH is closed to the internet" "SSH still open to the internet (run --lock-ssh over Tailscale)"
  report "$(tailscale status --json 2>/dev/null | yes grep "\"$TAG\"")" "on the tailnet as $TAG" "not on the tailnet as $TAG"
  report "$(yes reaches "$HOME_PORT" 8)" "home edge port $HOME_PORT reachable" "home edge port $HOME_PORT not reachable"
  # The tailnet policy must stop everything else on the home server.
  for p in 22 443 8096 8444 8920; do
    if [ "$(yes reaches "$p" 3)" = 0 ]; then report 1 "" "home port $p is reachable and must not be"; fi
  done
  # "via <address>" is a direct path; "via DERP" goes through Tailscale's relays.
  { tailscale ping --c 5 --until-direct "$HOME_EDGE" 2>&1 || true; } | tail -1
  return "$failed"
}

lock_ssh() {
  # Proof that SSH over the tailnet works: this session must be using it.
  over_tailnet || die "connect over Tailscale first (ssh root@<the relay's 100.x address>), then run this again"
  systemctl restart jellyfin-edge-firewall.service
  say "SSH is now open on the tailnet only"
}

case "${1:-}" in
  --check) check; exit ;;
  --lock-ssh) lock_ssh; exit ;;
  "") ;;
  *) die "unknown option $1" ;;
esac

# shellcheck source=/dev/null
. /etc/os-release
[ "$ID" = ubuntu ] || die "written for Ubuntu, this is $ID"
[ -s /root/.ssh/authorized_keys ] || die "no SSH key for root; add one before password login is turned off"
for f in "$HERE/haproxy.cfg" "$HERE/jellyfin-edge.nft" "$HERE/jellyfin-edge-firewall.service" \
  "$OPS/jellyfin/edge/jellyfin-edge-geo-update" \
  "$OPS/systemd/jellyfin-edge-geo-update.service" "$OPS/systemd/jellyfin-edge-geo-update.timer"; do
  [ -f "$f" ] || die "missing $f (copy the whole ops/home-server folder)"
done

say "Packages and automatic updates"
export DEBIAN_FRONTEND=noninteractive
timedatectl set-timezone Africa/Johannesburg
apt-get update -q
apt-get -y -q -o Dpkg::Options::=--force-confold full-upgrade
apt-get -y -q install haproxy nftables curl ca-certificates unattended-upgrades
cat > /etc/apt/apt.conf.d/20auto-upgrades <<'EOF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
EOF
cat > /etc/apt/apt.conf.d/52media-relay <<'EOF'
// Nobody logs in here to restart it, so it restarts itself when a fix needs it.
Unattended-Upgrade::Automatic-Reboot "true";
Unattended-Upgrade::Automatic-Reboot-Time "04:30";
EOF

say "Tailscale"
if ! command -v tailscale >/dev/null; then
  curl -fsSL "https://pkgs.tailscale.com/stable/ubuntu/$VERSION_CODENAME.noarmor.gpg" \
    -o /usr/share/keyrings/tailscale-archive-keyring.gpg
  curl -fsSL "https://pkgs.tailscale.com/stable/ubuntu/$VERSION_CODENAME.tailscale-keyring.list" \
    -o /etc/apt/sources.list.d/tailscale.list
  apt-get update -q
  apt-get -y -q install tailscale
fi
systemctl enable --now tailscaled

say "SSH: keys only"
cat > /etc/ssh/sshd_config.d/10-media-relay.conf <<'EOF'
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin prohibit-password
EOF
sshd -t
systemctl try-reload-or-restart ssh  # Ubuntu starts it on demand, so it may not be running

say "Firewall"
# Some provider images ship with ufw on, which would drop 443 on its own.
if command -v ufw >/dev/null; then ufw --force disable; fi
install -d -m 0755 /etc/nftables.d /usr/local/libexec
nft -c -f "$HERE/jellyfin-edge.nft"
install -m 0644 "$HERE/jellyfin-edge.nft" /etc/nftables.d/jellyfin-edge.nft
install -m 0755 "$OPS/jellyfin/edge/jellyfin-edge-geo-update" /usr/local/libexec/jellyfin-edge-geo-update
install -m 0644 "$HERE/jellyfin-edge-firewall.service" /etc/systemd/system/
install -m 0644 "$OPS/systemd/jellyfin-edge-geo-update.service" "$OPS/systemd/jellyfin-edge-geo-update.timer" /etc/systemd/system/
systemctl daemon-reload
systemctl enable jellyfin-edge-firewall.service
# The firewall drops everything it doesn't know, and this machine may not be on
# the tailnet yet. So the setup rule for SSH goes in right behind it, before
# anything that can fail. It is never saved: --lock-ssh or a reboot removes it.
trap '' HUP  # a dropped connection must not stop the script between these two
systemctl restart jellyfin-edge-firewall.service
if ! over_tailnet; then
  nft insert rule inet jellyfin_edge input tcp dport 22 accept comment '"setup-ssh"' || {
    nft delete table inet jellyfin_edge
    die "could not keep SSH open, so the firewall was taken down again"
  }
fi
trap - HUP
systemctl enable --now jellyfin-edge-geo-update.timer

geo=ok
systemctl start jellyfin-edge-geo-update.service || geo=failed
if [ "$geo" = failed ]; then
  warn "The South Africa list did not load. Setup goes on." \
    "SSH stays open to every country for now (keys only)."
elif ! over_tailnet; then
  # Narrow SSH to South Africa, but only if that still lets this session back in.
  client=${SSH_CONNECTION:-}
  client=${client%% *}
  if [ -z "$client" ] || nft get element inet jellyfin_edge za_v4 "{ $client }" >/dev/null 2>&1; then
    handle=$(nft -a list chain inet jellyfin_edge input | sed -n 's/.*setup-ssh.*# handle //p')
    printf '%s\n' \
      'insert rule inet jellyfin_edge input ip saddr @za_v4 tcp dport 22 accept comment "setup-ssh"' \
      "delete rule inet jellyfin_edge input handle $handle" | nft -f -
  else
    warn "You are connected from outside the South Africa list, so SSH stays open to" \
      "every country (keys only) until --lock-ssh."
  fi
fi

say "HAProxy"
haproxy -c -f "$HERE/haproxy.cfg"
install -m 0644 "$HERE/haproxy.cfg" /etc/haproxy/haproxy.cfg
systemctl enable haproxy
systemctl restart haproxy

say "Join the tailnet as $TAG"
if tailscale status --json 2>/dev/null | grep -q "\"$TAG\""; then
  echo "already joined"
else
  echo "The tailnet owner opens the link below and approves this machine."
  tailscale up --advertise-tags="$TAG" --hostname=media-relay --accept-dns=false
fi
tailscale set --auto-update

say "State (SSH is still open to the internet until you run --lock-ssh)"
check || true
if [ "$geo" = failed ]; then
  warn "The South Africa list was not refreshed. If it is empty above, NOBODY can" \
    "reach port 443. Try again: systemctl start jellyfin-edge-geo-update.service"
fi
echo
echo "Next: ssh root@$(tailscale ip -4) $HERE/setup.sh --lock-ssh"
