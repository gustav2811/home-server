#!/bin/bash
# Fetch the Harry Potter (HBO, 2026) key art for the home-page countdown into the edge's static files,
# served at https://tv.klingbiel.org/tv/event/. Run as root on the server. Idempotent.
#
# The images come from TMDB (tv/224377) and are not kept in this public repo. Once the series is on
# the server, Jellyfin has its own artwork and the billboard uses that instead.
# See docs/family-tv-client-plan.md and home/klingbiel-home.js (EVENT).
set -euo pipefail

OUT=/etc/jellyfin-edge/www/tv/event
TMDB=https://image.tmdb.org/t/p
declare -A ART=(
  [hp-backdrop.jpg]=original/8wWi0uWbHlsp2L304PnRI4CgeHY.jpg   # cast in the Great Hall at Christmas, textless, 3840x2160
  [hp-logo.png]=w780/jNY0VjlbNwBmPmzNVFMSVqSpIl.png   # "HBO Original · Harry Potter and the Philosopher's Stone", gold
)

[ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 1; }
install -d -m 0755 "$OUT"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
for name in "${!ART[@]}"; do
  curl -fsS --max-time 60 -o "$tmp/$name" "$TMDB/${ART[$name]}"
  case $name in
    *.jpg) file -b --mime-type "$tmp/$name" | grep -qx image/jpeg ;;
    *.png) file -b --mime-type "$tmp/$name" | grep -qx image/png ;;
  esac || { echo "$name is not the expected image type" >&2; exit 1; }
  install -m 0644 "$tmp/$name" "$OUT/$name"
  echo "$name: $(stat -c %s "$OUT/$name") bytes"
done
