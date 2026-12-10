#!/bin/bash
# Deploy the TV launcher (/tv/ on the edge, docs/family-tv-client-plan.md).
# Run as root from a copy of the reviewed commit:
#
#   sudo tv-launcher-2026-12-10.sh <src>
#
# Refuses to run if the live Caddyfile differs from the new one by anything
# other than added lines (that would mean live drift this would overwrite).
# Backs up what it replaces to /var/backups/tv-launcher-2026-12-10/.
set -euo pipefail

SRC=${1:?source dir}
E=$SRC/ops/home-server/jellyfin/edge
BK=/var/backups/tv-launcher-2026-12-10
TS=$(date +%Y%m%d-%H%M%S)
LIVE=/etc/jellyfin-edge/Caddyfile
WWW=/etc/jellyfin-edge/www

[ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 1; }
[ -f "$E/tv/index.html" ] || { echo "$SRC is not the repo" >&2; exit 1; }
install -d -m 0700 "$BK"

edge_code() {  # HTTP status for a request to the edge, from the host (LAN source, never banned)
  curl -sk -o /dev/null -w '%{http_code}' --max-time 10 --resolve tv.klingbiel.org:8920:192.168.10.78 \
    -X "$1" "https://tv.klingbiel.org:8920$2"
}

# 1. The live config must be the repo's previous version: only additions allowed.
if diff "$LIVE" "$E/Caddyfile" | grep -E '^<' ; then
  echo "live Caddyfile has lines the new one drops (shown above); reconcile first" >&2; exit 1
fi
echo "CHECK: live Caddyfile only gains lines"

# 2. Validate with the deployed image.
image=$(awk '/image:/ {print $2; exit}' "$E/compose.yaml")
docker run --rm --network none -v "$E/Caddyfile:/etc/caddy/Caddyfile:ro" "$image" \
  caddy adapt --config /etc/caddy/Caddyfile >/dev/null
echo "CHECK: new Caddyfile adapts with $image"

# 3. Install: launcher files, then config, then restart.
cp -a "$LIVE" "$BK/Caddyfile.$TS"
[ -d "$WWW/tv" ] && cp -a "$WWW/tv" "$BK/tv.$TS"
install -d -m 0755 "$WWW/tv"
install -m 0644 "$E/tv/index.html" "$E/tv/tv.js" "$E/tv/tv.css" "$WWW/tv/"
install -m 0644 "$E/Caddyfile" "$LIVE"
systemctl restart jellyfin-edge
for _ in $(seq 30); do [ "$(edge_code GET /web/)" = 200 ] && break; sleep 2; done

# 4. Checks: Jellyfin still served, launcher served, probe answers, password block intact.
[ "$(edge_code GET /web/)" = 200 ] || { echo "edge /web/ not 200 after restart" >&2; exit 1; }
[ "$(edge_code GET /tv/)" = 200 ] || { echo "/tv/ not 200" >&2; exit 1; }
[ "$(edge_code GET /tv/tv.js)" = 200 ] || { echo "/tv/tv.js not 200" >&2; exit 1; }
[ "$(edge_code GET '/tv/probe?d=e30')" = 204 ] || { echo "/tv/probe not 204" >&2; exit 1; }
for p in /Users/AuthenticateByName /Users/AuthenticateByName%20 /emby/Users/AuthenticateByName%09 \
         /tv/../Users/AuthenticateByName /Startup/Configuration; do
  c=$(edge_code POST "$p"); [ "$c" = 403 ] || { echo "$p returned $c, expected 403" >&2; exit 1; }
done
[ "$(edge_code GET /QuickConnect/Enabled)" = 200 ] || { echo "QuickConnect not 200" >&2; exit 1; }
echo "CHECK: /web/, /tv/, probe and Quick Connect served; password paths 403"
echo "Rollback: cp $BK/Caddyfile.$TS $LIVE && rm -r $WWW/tv && systemctl restart jellyfin-edge"
