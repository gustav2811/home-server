#!/bin/bash
# Home side of the tv.klingbiel.org relay (ops/home-server/jellyfin/relay/).
# Run as root on home-server from a copy of the reviewed commit:
#
#   jellyfin-relay-home.sh prepare <src>      open the relay entrance; DNS and the
#                                             direct path stay as they are
#   jellyfin-relay-home.sh switch <relay ip>  point tv.klingbiel.org at the relay
#   jellyfin-relay-home.sh back               point it at the home address again
#   jellyfin-relay-home.sh remove             back, and close the relay entrance
#
# Backs up what it replaces to /var/backups/jellyfin-relay/. The relay's address
# is an argument and is kept in /etc/jellyfin-edge/relay.env, never in the repo.
set -euo pipefail

LIVE=/etc/jellyfin-edge/Caddyfile
COMPOSE=/opt/jellyfin-edge/compose.yaml
RELAY_ENV=/etc/jellyfin-edge/relay.env
BANS=/var/lib/jellyfin-edge/bans
BK=/var/backups/jellyfin-relay
TS=$(date +%Y%m%d-%H%M%S)
HOST=tv.klingbiel.org
BASE=${BASE:-0a69728}  # commit the live files must match before they are replaced

die() { echo "STOP: $*" >&2; exit 1; }
[ "$(id -u)" = 0 ] || die "run as root"
install -d -m 0700 "$BK"

code() {  # code <METHOD> <path> [curl args]: HTTP status from the edge
  local m=$1 p=$2; shift 2
  curl -s -o /dev/null -w '%{http_code}' --max-time 10 -X "$m" "$@" "https://$HOST:${PORT:-443}$p" || true
}
direct() { PORT=8920 code "$@" --resolve "$HOST:8920:192.168.10.78"; }
relayed() { PORT=8921 code "$@" --haproxy-protocol --resolve "$HOST:8921:127.0.0.1"; }

restart_edge() {
  systemctl restart jellyfin-edge
  for _ in $(seq 30); do [ "$(direct GET /web/)" = 200 ] && return; sleep 2; done
  die "edge not serving after restart; see journalctl -u jellyfin-edge"
}

verify() {  # verify <direct|relayed>
  local via=$1 p c
  for p in /web/ /tv/ /QuickConnect/Enabled; do
    c=$("$via" GET "$p"); [ "$c" = 200 ] || die "$via $p returned $c, expected 200"
  done
  for p in /Users/AuthenticateByName /Users/AuthenticateByName%20 /emby/Users/AuthenticateByName%09 /Startup/Configuration; do
    c=$("$via" POST "$p"); [ "$c" = 403 ] || die "$via $p returned $c, expected 403"
  done
  echo "CHECK: $via path serves Jellyfin, password paths 403"
}

verify_ban() {  # a ban made by fail2ban must stop that visitor on the relay path
  local ip=192.0.2.77 c  # documentation address, never a real visitor
  fail2ban-client set jellyfin-edge banip "$ip" >/dev/null
  sleep 1
  c=$(relayed GET /web/ --haproxy-clientip "$ip")
  fail2ban-client set jellyfin-edge unbanip "$ip" >/dev/null
  [ "$c" = 000 ] || die "a banned address still got $c through the relay entrance"
  c=$(relayed GET /web/ --haproxy-clientip "$ip")
  [ "$c" = 200 ] || die "the address is still refused after the unban ($c)"
  echo "CHECK: a fail2ban ban stops that visitor, an unban lets them back"
}

wait_dns() {  # wait_dns <ip>: Cloudflare answers with the new address
  for _ in $(seq 24); do
    [ "$(dig +short "$HOST" @1.1.1.1 | tail -1)" = "$1" ] && { echo "CHECK: $HOST -> $1"; return; }
    sleep 5
  done
  die "$HOST still resolves elsewhere; see 'updating DNS record' in journalctl CONTAINER_TAG=jellyfin-edge"
}

case "${1:-}" in
prepare)
  SRC=${2:?source dir}
  E=$SRC/ops/home-server/jellyfin/edge
  [ -f "$E/Caddyfile" ] || die "$SRC is not the repo"
  # The live files must be the version this change was written against.
  for pair in "edge/Caddyfile $LIVE" "edge/compose.yaml $COMPOSE" \
    "edge/fail2ban/action.d/jellyfin-edge-nft.conf /etc/fail2ban/action.d/jellyfin-edge-nft.conf" \
    "edge/fail2ban/jail.d/jellyfin-edge.local /etc/fail2ban/jail.d/jellyfin-edge.local"; do
    read -r rel live <<<"$pair"
    cmp -s "$live" "$E/../$rel" && continue
    [ -f "$SRC/base/$rel" ] || die "missing $SRC/base/$rel (files at commit $BASE)"
    cmp -s "$live" "$SRC/base/$rel" || die "$live differs from the repo at $BASE; reconcile first"
  done
  echo "CHECK: live files match the repo"

  install -d -m 0755 "$BANS"
  image=$(awk '/image:/ {print $2; exit}' "$E/compose.yaml")
  for src in "" "ip_source static 192.0.2.1"; do
    docker run --rm --network none -e CF_API_TOKEN=x -e EDGE_DNS_SOURCE="$src" \
      -v "$E/Caddyfile:/etc/caddy/Caddyfile:ro" "$image" caddy adapt --config /etc/caddy/Caddyfile >/dev/null
  done
  echo "CHECK: new Caddyfile loads with and without a relay address"

  mkdir "$BK/$TS"
  cp -a "$LIVE" "$COMPOSE" /etc/fail2ban/action.d/jellyfin-edge-nft.conf /etc/fail2ban/jail.d/jellyfin-edge.local "$BK/$TS/"
  tailscale serve status --json > "$BK/$TS/serve.json"
  echo "If anything below fails: copy the files in $BK/$TS back, tailscale serve --tcp=8921 off, restart jellyfin-edge and fail2ban"
  install -m 0644 "$E/Caddyfile" "$LIVE"
  install -m 0644 "$E/compose.yaml" "$COMPOSE"
  install -m 0644 "$E/fail2ban/action.d/jellyfin-edge-nft.conf" /etc/fail2ban/action.d/
  install -m 0644 "$E/fail2ban/jail.d/jellyfin-edge.local" /etc/fail2ban/jail.d/
  restart_edge
  systemctl restart fail2ban
  tailscale serve --bg --tcp=8921 tcp://127.0.0.1:8921
  verify direct
  verify relayed
  for _ in $(seq 20); do fail2ban-client status jellyfin-edge >/dev/null 2>&1 && break; sleep 1; done
  verify_ban
  ;;
switch)
  ip=${2:?relay address}
  [[ $ip =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]] || die "$ip is not an IPv4 address"
  # Prove the whole relay path before anyone is sent to it. This leaves through
  # the home line and comes back in through the relay, like a visitor.
  c=$(code GET /web/ --resolve "$HOST:443:$ip"); [ "$c" = 200 ] || die "the relay at $ip returned $c, expected 200; DNS not touched"
  c=$(code POST /Users/AuthenticateByName --resolve "$HOST:443:$ip"); [ "$c" = 403 ] || die "password login through the relay returned $c, expected 403; DNS not touched"
  echo "CHECK: the relay serves Jellyfin and refuses password login"
  printf 'EDGE_DNS_SOURCE=ip_source static %s\n' "$ip" > "$RELAY_ENV"
  chmod 0600 "$RELAY_ENV"
  restart_edge
  wait_dns "$ip"
  echo "Undo: $0 back"
  ;;
back|remove)
  rm -f "$RELAY_ENV"
  restart_edge
  echo "$HOST follows the home's own public address again (within 5 minutes)"
  if [ "$1" = remove ]; then
    tailscale serve --tcp=8921 off
    echo "Relay entrance closed. Now delete the server at the provider, the machine in Tailscale, and the policy rule."
  fi
  ;;
*) sed -n '2,15p' "$0"; exit 2 ;;
esac
