#!/usr/bin/env bash
set -Eeuo pipefail

if (( $# != 2 )); then
  echo 'Usage: verify-recovery.sh AGE_IDENTITY_FILE ENCRYPTED_ARCHIVE' >&2
  exit 2
fi

readonly identity_file=$1
archive_path="$(cd -- "$(/usr/bin/dirname -- "$2")" && /bin/pwd -P)/$(/usr/bin/basename -- "$2")"
readonly archive_name=${archive_path##*/}
readonly archive_dir=${archive_path%/*}
readonly adguard_image=docker.io/adguard/adguardhome@sha256:e2e1b48c832f7705be915873f95de0d5114de573736441d7f2923a8a6293027c
readonly caddy_image=docker.io/library/caddy@sha256:0bbb055bda6793c999bde78b1b5ce3e89f829fb031af2cf50056ea1246559fee
docker_command=$(command -v docker) || { echo 'docker_command_unavailable' >&2; exit 1; }

[[ -r "$identity_file" ]] || { echo 'age_identity_unavailable' >&2; exit 1; }
[[ -r "$archive_path" && -r "$archive_path.sha256" ]] || { echo 'network_recovery_archive_unavailable' >&2; exit 1; }
(
  cd "$archive_dir"
  /usr/bin/shasum -a 256 -c "$archive_name.sha256"
)

age_command=$(command -v age) || { echo 'age_command_unavailable' >&2; exit 1; }
restore_dir=$(/usr/bin/mktemp -d "${TMPDIR:-/tmp}/home-server-network-restore.XXXXXXXX")
/bin/chmod 0700 "$restore_dir"
cleanup() {
  /bin/rm -rf -- "$restore_dir"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

/bin/mkdir -p "$restore_dir/var/lib/home-server-network/adguard/work"
"$age_command" --decrypt --identity "$identity_file" "$archive_path" \
  | /usr/bin/tar -xzf - -C "$restore_dir"

readonly adguard_config="$restore_dir/var/lib/home-server-network/adguard/conf/AdGuardHome.yaml"
readonly caddyfile="$restore_dir/etc/home-server-network/Caddyfile"
readonly compose_file="$restore_dir/opt/home-server-network/compose.yaml"
readonly caddy_data="$restore_dir/var/lib/home-server-network/caddy/data"
readonly root_cert="$caddy_data/caddy/pki/authorities/local/root.crt"
[[ -r "$adguard_config" && -r "$caddyfile" && -r "$compose_file" && -r "$root_cert" ]] || {
  echo 'network_recovery_contents_incomplete' >&2
  exit 1
}

for expected in \
  'https://cloudflare-dns.com/dns-query' \
  '1.1.1.1' \
  '1.0.0.1' \
  'ha.home.arpa' \
  'beszel.home.arpa' \
  'home-server-network-probe.invalid' \
  'blocking_mode: null_ip' \
  '192.168.10.78'; do
  /usr/bin/grep -Fq -- "$expected" "$adguard_config" || {
    echo 'network_recovery_adguard_policy_incomplete' >&2
    exit 1
  }
done
/usr/bin/grep -Eq '^[[:space:]]+password:' "$adguard_config" || {
  echo 'network_recovery_adguard_authentication_missing' >&2
  exit 1
}

"$docker_command" run --rm --network none --cap-drop ALL --cap-add NET_BIND_SERVICE --security-opt no-new-privileges \
  --volume "$restore_dir/var/lib/home-server-network/adguard/conf:/opt/adguardhome/conf:ro" \
  --volume "$restore_dir/var/lib/home-server-network/adguard/work:/opt/adguardhome/work" \
  --entrypoint /opt/adguardhome/AdGuardHome "$adguard_image" \
  --check-config -c /opt/adguardhome/conf/AdGuardHome.yaml -w /opt/adguardhome/work

"$docker_command" compose --project-name home-server-network --file "$compose_file" config --quiet

"$docker_command" run --rm --network none --cap-drop ALL --security-opt no-new-privileges \
  --tmpfs /config:rw,nosuid,size=16m \
  --volume "$caddyfile:/etc/caddy/Caddyfile:ro" \
  --volume "$caddy_data:/data" \
  --entrypoint caddy "$caddy_image" \
  validate --config /etc/caddy/Caddyfile --adapter caddyfile

for hostname in ha.home.arpa beszel.home.arpa; do
  certificate="$caddy_data/caddy/certificates/local/$hostname/$hostname.crt"
  [[ -r "$certificate" ]] || { echo 'network_recovery_tls_certificate_missing' >&2; exit 1; }
  /usr/bin/openssl verify -CAfile "$root_cert" -untrusted "$certificate" \
    -purpose sslserver "$certificate" >/dev/null
  /usr/bin/openssl x509 -in "$certificate" -noout -text \
    | /usr/bin/awk -v expected="DNS:$hostname" '
        /X509v3 Subject Alternative Name:/ {
          getline
          count = split($0, names, ",")
          for (i = 1; i <= count; i++) {
            gsub(/^[[:space:]]+|[[:space:]]+$/, "", names[i])
            if (names[i] == expected) matched = 1
          }
        }
        END { exit !matched }
      ' || {
      echo 'network_recovery_tls_hostname_invalid' >&2
      exit 1
    }
done

printf 'Verified AdGuard configuration, Caddy configuration, and both restored TLS chains from %s\n' "$archive_name"
