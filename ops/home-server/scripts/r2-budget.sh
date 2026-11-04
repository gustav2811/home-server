#!/usr/bin/env bash
# Shared fail-closed storage guard for the collector and Home Assistant R2 writers.
# Call r2_budget_guarded_copyto after the local archive is complete to check
# the budget and upload only if the check succeeds.

R2_BUDGET_FAILURE_CODE=""
R2_BUDGET_RCLONE_BIN="${R2_BUDGET_RCLONE_BIN:-/usr/bin/rclone}"
R2_BUDGET_PYTHON_BIN="${R2_BUDGET_PYTHON_BIN:-/usr/bin/python3}"
R2_BUDGET_STAT_BIN="${R2_BUDGET_STAT_BIN:-/usr/bin/stat}"
R2_BUDGET_FLOCK_BIN="${R2_BUDGET_FLOCK_BIN:-/usr/bin/flock}"
R2_BUDGET_LOGGER_BIN="${R2_BUDGET_LOGGER_BIN:-/usr/bin/logger}"
R2_BUDGET_DOCKER_BIN="${R2_BUDGET_DOCKER_BIN:-/usr/bin/docker}"

r2_budget_log() {
  local level="$1"
  local message="$2"
  printf 'Cloudflare R2 budget %s: %s\n' "$level" "$message" >&2
  local priority=user.err
  [[ "$level" != "warning" ]] || priority=user.warning
  "$R2_BUDGET_LOGGER_BIN" --priority "$priority" --tag cloudflare-r2-budget -- "[$level] $message" || true
}

r2_budget_sentry_alert() {
  local alert_id="$1"
  local message="$2"
  local severity="$3"

  # Reuse the collector's existing Sentry project and DSN. The event contains
  # only the R2 byte counts and thresholds, never archive names or credentials.
  if ! "$R2_BUDGET_DOCKER_BIN" compose \
    -f /opt/home-collector/compose.yaml \
    --env-file /opt/home-collector/release.env \
    exec -T collector python - "$alert_id" "$message" "$severity" >/dev/null 2>&1 <<'PY'
import os
from pathlib import Path
import sys

import sentry_sdk

alert_id, message, severity = sys.argv[1:4]
dsn_path = Path(os.environ.get("SENTRY_DSN_FILE", "/etc/home-collector/sentry_dsn"))
dsn = dsn_path.read_text(encoding="utf-8").strip()
sentry_sdk.init(dsn=dsn, environment="production", send_default_pii=False)
with sentry_sdk.push_scope() as scope:
    scope.set_tag("component", "home-server-backup")
    scope.set_tag("operation", "r2_budget")
    scope.set_tag("severity", severity)
    scope.fingerprint = ["cloudflare-r2-budget", alert_id]
    # Keep this high-priority so the existing Sentry email rule receives the
    # 5 GB warning as well as a blocked-upload alert; the tag carries severity.
    sentry_sdk.capture_message(message, level="error")
sentry_sdk.flush(timeout=5)
PY
  then
    "$R2_BUDGET_LOGGER_BIN" --priority user.err --tag cloudflare-r2-budget \
      'Sentry delivery failed; see the backup service journal' || true
  fi
}

r2_budget_mark_collector_failed() {
  "$R2_BUDGET_DOCKER_BIN" compose \
    -f /opt/home-collector/compose.yaml \
    --env-file /opt/home-collector/release.env exec -T \
    -e "R2_BUDGET_FAILURE_CODE=${R2_BUDGET_FAILURE_CODE:-backup_failed}" \
    collector python -c '
import os, sqlite3, datetime
database = os.environ.get("COLLECTOR_DIAGNOSTICS_DB", "/data/collector.sqlite3")
db = sqlite3.connect(database)
now = datetime.datetime.now(datetime.timezone.utc).isoformat()
db.execute(
    "INSERT INTO diagnostics(key,value,updated_at) VALUES(?,?,?) "
    "ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
    ("offdevice_backup", "failed", now)
)
db.execute(
    "INSERT INTO diagnostics(key,value,updated_at) VALUES(?,?,?) "
    "ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
    ("offdevice_backup_error", os.environ.get("R2_BUDGET_FAILURE_CODE") or "backup_failed", now)
)
db.commit()
db.close()
' >/dev/null 2>&1 || true
}

r2_budget_reject() {
  local code="$1"
  local message="$2"
  R2_BUDGET_FAILURE_CODE="$code"
  export R2_BUDGET_FAILURE_CODE
  r2_budget_log "critical" "$message"
  r2_budget_sentry_alert "$code" "$message" "critical"
  return 1
}

r2_budget_check() {
  local archive="$1"
  local target_object="$2"
  local remotes_csv="${R2_BUDGET_REMOTES:-}"
  local max_bytes="${R2_BUDGET_MAX_BYTES:-7000000000}"
  local warning_bytes="${R2_BUDGET_WARNING_BYTES:-5000000000}"

  if [[ ! "$max_bytes" =~ ^[0-9]+$ || ! "$warning_bytes" =~ ^[0-9]+$ || "$warning_bytes" -ge "$max_bytes" ]]; then
    r2_budget_reject "invalid_budget_config" "R2 budget thresholds are missing or invalid; upload refused"
    return 1
  fi
  if [[ ! -r "$archive" || ! -f "$archive" || "$target_object" != *:* ]]; then
    r2_budget_reject "invalid_budget_input" "R2 budget check could not validate the archive or destination; upload refused"
    return 1
  fi
  if [[ -z "$remotes_csv" ]]; then
    r2_budget_reject "usage_unverifiable" "R2 budget remotes are not configured; upload refused"
    return 1
  fi

  # Serialize both host backup writers from usage measurement through upload
  # verification. Other Cloudflare clients are outside this host-local lock.
  exec 8>"${R2_BUDGET_LOCK_FILE:-/run/lock/cloudflare-r2-budget.lock}"
  if ! "$R2_BUDGET_FLOCK_BIN" -x 8; then
    r2_budget_reject "usage_unverifiable" "R2 budget lock could not be acquired; upload refused"
    return 1
  fi

  local archive_bytes
  if ! archive_bytes=$("$R2_BUDGET_STAT_BIN" -c '%s' -- "$archive") || [[ ! "$archive_bytes" =~ ^[0-9]+$ ]]; then
    r2_budget_reject "usage_unverifiable" "Archive size could not be measured; upload refused"
    return 1
  fi

  local current_bytes=0
  local target_included=0
  local remote
  local size_json
  local remote_bytes
  local -a budget_remotes
  IFS=',' read -r -a budget_remotes <<< "$remotes_csv"
  if ((${#budget_remotes[@]} == 0)); then
    r2_budget_reject "usage_unverifiable" "R2 budget remote list is empty; upload refused"
    return 1
  fi

  for remote in "${budget_remotes[@]}"; do
    remote="${remote//[[:space:]]/}"
    if [[ -z "$remote" || "$remote" != *:* ]]; then
      r2_budget_reject "usage_unverifiable" "R2 budget remote list is invalid; upload refused"
      return 1
    fi
    if [[ "$target_object" == "$remote" || "$target_object" == "$remote/"* ]]; then
      target_included=1
    fi
    if ! size_json=$("$R2_BUDGET_RCLONE_BIN" size --json "$remote" 2>/dev/null); then
      r2_budget_reject "usage_unverifiable" "Could not read the current size of configured R2 remote $remote; upload refused"
      return 1
    fi
    if ! remote_bytes=$(printf '%s\n' "$size_json" | "$R2_BUDGET_PYTHON_BIN" -c 'import json,sys; value=json.load(sys.stdin).get("bytes"); print(value) if type(value) is int and value >= 0 else sys.exit(1)') || [[ ! "$remote_bytes" =~ ^[0-9]+$ ]]; then
      r2_budget_reject "usage_unverifiable" "R2 size response was invalid for configured remote $remote; upload refused"
      return 1
    fi
    current_bytes=$((current_bytes + remote_bytes))
  done

  if ((target_included == 0)); then
    r2_budget_reject "usage_unverifiable" "Upload destination is not covered by the configured R2 budget remotes; upload refused"
    return 1
  fi

  local projected_bytes=$((current_bytes + archive_bytes))
  if ((projected_bytes >= max_bytes)); then
    r2_budget_reject "budget_exceeded" "Projected R2 use ${projected_bytes} bytes meets or exceeds the ${max_bytes} byte upload ceiling; upload refused"
    return 1
  fi
  if ((projected_bytes >= warning_bytes)); then
    local warning="Projected R2 use is ${projected_bytes} bytes, at or above the ${warning_bytes} byte warning threshold"
    r2_budget_log "warning" "$warning"
    r2_budget_sentry_alert "storage-warning" "$warning" "warning"
  fi
}

r2_budget_guarded_copyto() {
  local archive="$1"
  local target_object="$2"
  shift 2

  r2_budget_check "$archive" "$target_object" || return $?
  "$R2_BUDGET_RCLONE_BIN" copyto "$@" "$archive" "$target_object"
}
