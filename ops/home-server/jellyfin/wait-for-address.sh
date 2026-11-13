#!/bin/sh

# Compose publishes Jellyfin on this fixed LAN address and on loopback. Docker
# fails the whole container start if the LAN address is not assigned yet.
set -eu

address='192.168.10.78/'
attempt=0
while [ "$attempt" -lt 30 ]; do
  if /usr/sbin/ip -4 -o address show | /usr/bin/grep -Fq "inet $address"; then
    exit 0
  fi
  attempt=$((attempt + 1))
  /usr/bin/sleep 2
done

printf 'Jellyfin start blocked: host address %s was not assigned after 60 seconds\n' "$address" >&2
exit 1
