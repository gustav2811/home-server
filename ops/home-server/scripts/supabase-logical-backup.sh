#!/usr/bin/env bash
set -euo pipefail
umask 077

if [[ $# != 2 ]]; then
  echo "Usage: $0 OUTPUT.dump.age AGE_RECIPIENT_FILE" >&2
  exit 2
fi

destination=$1
recipient_file=$2
: "${PGHOST:?Set PGHOST to the source database host}"
: "${PGDATABASE:?Set PGDATABASE to the source database name}"
: "${PGUSER:?Set PGUSER to the source database role}"

if [[ -e "$destination" || -L "$destination" ]]; then
  echo "Recovery artifact already exists" >&2
  exit 1
fi

staging=$(mktemp "${destination}.partial.XXXXXXXX")
trap 'unlink "$staging"' EXIT

# A custom-format dump uses a single database snapshot. Stream it straight
# into encryption so neither credentials nor plaintext backups enter staging.
pg_dump --no-password --format=custom --lock-wait-timeout=5s |
  age --encrypt --recipients-file "$recipient_file" > "$staging"

# Publish without replacing an existing recovery point, even on a racing run.
python3 -c 'import os, sys; os.link(sys.argv[1], sys.argv[2])' "$staging" "$destination"
