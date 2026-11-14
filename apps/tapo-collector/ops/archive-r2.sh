#!/usr/bin/env bash
set -euo pipefail

compose_file=${COMPOSE_FILE:-/opt/home-collector/compose.yaml}
env_file=${ENV_FILE:-/opt/home-collector/release.env}
host_archive_root=${ARCHIVE_ROOT:-/var/lib/home-collector/archive-staging}
container_archive_root=/data/archive-staging
r2_remote=${R2_REMOTE:-r2backup}
r2_prefix=${R2_PREFIX:-home-collector-tapo-archive/v1}
before=${ARCHIVE_BEFORE:?Set ARCHIVE_BEFORE to an RFC3339 cutoff}
generation_args=()
if [[ -n "${ARCHIVE_GENERATION:-}" ]]; then
  generation_args=(--collector-generation "$ARCHIVE_GENERATION")
fi

sudo -n mkdir -p "$host_archive_root"

export_json=$(
  sudo -n docker compose \
    -f "$compose_file" \
    --env-file "$env_file" \
    exec -T collector collector archive-export \
    --before "$before" \
    "${generation_args[@]}" \
    --output-dir "$container_archive_root"
)
archive_path=$(printf '%s' "$export_json" | jq -er '.archive')
manifest_path=$(printf '%s' "$export_json" | jq -er '.manifest')
archive_sha256=$(printf '%s' "$export_json" | jq -er '.archive_sha256')
archive_name=$(basename "$archive_path")
manifest_name=$(basename "$manifest_path")

archive_host_path="$host_archive_root/$archive_name"
manifest_host_path="$host_archive_root/$manifest_name"

sudo -n rclone copyto \
  "$archive_host_path" \
  "$r2_remote:$r2_prefix/$archive_name"
sudo -n rclone copyto \
  "$manifest_host_path" \
  "$r2_remote:$r2_prefix/$manifest_name"

roundtrip_dir=$(mktemp -d)
trap 'rm -rf "$roundtrip_dir"' EXIT
sudo -n rclone copyto \
  "$r2_remote:$r2_prefix/$archive_name" \
  "$roundtrip_dir/$archive_name"
sudo -n rclone copyto \
  "$r2_remote:$r2_prefix/$manifest_name" \
  "$roundtrip_dir/$manifest_name"
cmp -- "$archive_host_path" "$roundtrip_dir/$archive_name"
cmp -- "$manifest_host_path" "$roundtrip_dir/$manifest_name"

if [[ ! -f "$archive_host_path" || ! -f "$manifest_host_path" ]]; then
  printf '%s\n' '{"level":"error","msg":"archive_export_files_missing"}' >&2
  exit 1
fi

sudo -n docker compose \
  -f "$compose_file" \
  --env-file "$env_file" \
  exec -T collector collector archive-register \
  --archive "$archive_path" \
  --manifest "$manifest_path" \
  --config /etc/home-collector/config.json

sudo -n docker compose \
  -f "$compose_file" \
  --env-file "$env_file" \
  exec -T collector collector archive-verify \
  --archive "$archive_path" \
  --manifest "$manifest_path" \
  --register

sudo -n docker compose \
  -f "$compose_file" \
  --env-file "$env_file" \
  exec -T collector collector archive-prune \
  --before "$before" \
  --archive-sha256 "$archive_sha256"

sudo -n docker compose \
  -f "$compose_file" \
  --env-file "$env_file" \
  exec -T collector collector archive-clean \
  --directory "$container_archive_root" \
  --before "$before"

printf '%s\n' "$export_json"
