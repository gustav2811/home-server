#!/bin/sh
# Install a Proton VPN WireGuard config for Gluetun without ever printing it.
# Run as root on the Lenovo:  sudo ./install-proton-wireguard.sh [/tmp/wg0.conf]
# Prints only non-secret facts: endpoint, address, DNS, and a key fingerprint.
set -eu
umask 077

SRC=${1:-/tmp/wg0.conf}
DEST_DIR=/var/lib/media-arr/proton
DEST=$DEST_DIR/wg0.conf

fail() { echo "FAIL: $1" >&2; exit 1; }
ok() { echo "ok:   $1"; }

[ "$(id -u)" -eq 0 ] || fail "run as root"
[ -f "$SRC" ] || fail "$SRC not found"
[ ! -L "$SRC" ] || fail "$SRC is a symlink"
[ "$(stat -c %s "$SRC")" -lt 4096 ] || fail "config is larger than 4 KiB, not a WireGuard peer file"

# Only the invoking sudo user or root may have placed the file.
owner=$(stat -c %U "$SRC")
case "$owner" in
  root|"${SUDO_USER:-root}") ok "source owned by $owner" ;;
  *) fail "source owned by unexpected user $owner" ;;
esac

# Structure checks. grep -q so no matching line is ever echoed.
[ "$(grep -c '^\[Interface\]' "$SRC")" -eq 1 ] || fail "expected exactly one [Interface]"
[ "$(grep -c '^\[Peer\]' "$SRC")" -eq 1 ] || fail "expected exactly one [Peer]"
grep -Eq '^PrivateKey *= *[A-Za-z0-9+/]{43}=$' "$SRC" || fail "PrivateKey missing or malformed"
grep -Eq '^PublicKey *= *[A-Za-z0-9+/]{43}=$' "$SRC" || fail "peer PublicKey missing or malformed"
grep -Eq '^Address *= *[0-9./]+' "$SRC" || fail "Address missing"
grep -Eq '^AllowedIPs *= *0\.0\.0\.0/0' "$SRC" || fail "AllowedIPs must route all IPv4 (0.0.0.0/0)"
grep -Eq '^Endpoint *= *[0-9.]+:[0-9]+$' "$SRC" || fail "Endpoint must be IPv4:port"
ok "WireGuard structure valid"

# Nothing but WireGuard keys. Reject anything that could be a shell or script payload.
if grep -Eqv '^(#.*|\[Interface\]|\[Peer\]|[A-Za-z]+ *= *[^;&|`$<>]*|[[:space:]]*)$' "$SRC"; then
  fail "unexpected line content (possible injection)"
fi
ok "no unexpected line content"

# Proton marks port forwarding in the header comment of the generated file.
if grep -qi 'NAT-PMP.*= *on' "$SRC"; then
  ok "NAT-PMP port forwarding enabled in config"
else
  echo "WARN: NAT-PMP not marked on. Regenerate the config with NAT-PMP ticked, or inbound peers will not work." >&2
fi

# Endpoint must not be a private/LAN address, which would mean a wrong or tampered file.
endpoint=$(sed -n 's/^Endpoint *= *\([0-9.]*\):.*/\1/p' "$SRC")
case "$endpoint" in
  10.*|192.168.*|172.1[6-9].*|172.2?.*|172.3[01].*|127.*|169.254.*) fail "endpoint $endpoint is a private address" ;;
  *) ok "endpoint is public ($endpoint)" ;;
esac

install -d -m 0700 -o root -g root "$DEST_DIR"
install -m 0600 -o root -g root "$SRC" "$DEST"
[ "$(stat -c '%a %U:%G' "$DEST")" = "600 root:root" ] || fail "destination permissions wrong"
ok "installed at $DEST (0600 root:root)"

# Source copy removed so the key lives in one root-only place.
shred -u "$SRC"
[ ! -e "$SRC" ] || fail "source copy still present"
ok "source copy shredded"

# Safe summary: values below are not secret. The fingerprint cannot recover the key.
fp=$(sed -n 's/^PrivateKey *= *//p' "$DEST" | sha256sum | cut -c1-12)
echo
echo "Summary (no secrets):"
echo "  address:     $(sed -n 's/^Address *= *//p' "$DEST")"
echo "  dns:         $(sed -n 's/^DNS *= *//p' "$DEST")"
echo "  endpoint:    $(sed -n 's/^Endpoint *= *//p' "$DEST")"
echo "  allowedips:  $(sed -n 's/^AllowedIPs *= *//p' "$DEST")"
echo "  key sha256:  $fp... (fingerprint only)"
echo
echo "Next: tell the agent it is installed. The agent never needs to read $DEST."
