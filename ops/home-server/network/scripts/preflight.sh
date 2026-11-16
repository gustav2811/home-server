#!/usr/bin/env bash
set -Eeuo pipefail

readonly interface=enx00e04c295520
readonly address=192.168.10.78
readonly nft=/usr/sbin/nft

for attempt in {1..120}; do
  if /usr/sbin/ip -4 -o address show dev "$interface" | /usr/bin/grep -Fq " $address/"; then
    break
  fi
  if (( attempt == 120 )); then
    echo 'home_server_network_lan_address_unavailable' >&2
    exit 1
  fi
  /usr/bin/sleep 1
done

if ! "$nft" list table inet home_server_network >/dev/null 2>&1; then
  echo 'home_server_network_firewall_unavailable' >&2
  exit 1
fi

if ! /usr/bin/docker info >/dev/null 2>&1; then
  echo 'home_server_network_docker_unavailable' >&2
  exit 1
fi
