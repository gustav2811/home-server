#!/usr/bin/env bash
set -Eeuo pipefail

readonly TEST_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
readonly REPO_ROOT="$(cd -- "$TEST_DIR/../../.." && pwd)"
readonly GUARD_SOURCE="$REPO_ROOT/ops/home-server/scripts/r2-budget.sh"
readonly TMP_DIR="$(mktemp -d)"
trap 'rm -rf -- "$TMP_DIR"' EXIT

fail() {
  printf 'FAIL: %s\n' "$*" >&2
  exit 1
}

assert_contains() {
  local file="$1" text="$2"
  /usr/bin/grep -Fq -- "$text" "$file" || fail "expected '$text' in $file"
}

readonly MOCK_BIN="$TMP_DIR/bin"
readonly MOCK_LIB="$TMP_DIR/python"
mkdir -p "$MOCK_BIN" "$MOCK_LIB"

cat > "$MOCK_BIN/rclone" <<'MOCK'
#!/usr/bin/env bash
set -Eeuo pipefail
if [[ "${1:-}" == "copyto" ]]; then
  printf '%s\n' "$*" >> "$MOCK_UPLOAD_LOG"
  exit 0
fi
[[ "${1:-}" == "size" && "${2:-}" == "--json" ]] || exit 64
printf '%s\n' "${3:-missing-remote}" >> "$MOCK_RCLONE_LOG"
if [[ "$MOCK_RCLONE_MODE" == "unreadable" ]]; then
  exit 23
fi
if [[ "$MOCK_RCLONE_MODE" == "malformed" ]]; then
  printf '{broken-json\n'
  exit 0
fi
printf '{"count":1,"bytes":%s,"sizeless":0}\n' "$MOCK_RCLONE_BYTES"
MOCK

cat > "$MOCK_BIN/docker" <<'MOCK'
#!/usr/bin/env bash
set -Eeuo pipefail
printf 'call\n' >> "$MOCK_DOCKER_LOG"
for argument in "$@"; do
  printf 'arg:%s\n' "$argument" >> "$MOCK_DOCKER_LOG"
done

arguments=("$@")
python_index=-1
for ((index = 0; index < ${#arguments[@]}; index++)); do
  if [[ "${arguments[index]}" == "-e" ]]; then
    export "${arguments[index + 1]}"
  fi
  if [[ "${arguments[index]}" == "python" ]]; then
    python_index="$index"
  fi
done
((python_index >= 0)) || exit 0
"$MOCK_PYTHON_BIN" "${arguments[@]:$((python_index + 1))}"
MOCK

cat > "$MOCK_BIN/stat" <<'MOCK'
#!/usr/bin/env bash
set -Eeuo pipefail
[[ "${1:-}" == "-c" && "${2:-}" == "%s" ]] || exit 64
file=""
for argument in "$@"; do file="$argument"; done
/usr/bin/wc -c < "$file" | /usr/bin/tr -d '[:space:]'
MOCK

cat > "$MOCK_BIN/flock" <<'MOCK'
#!/usr/bin/env bash
exit 0
MOCK

cat > "$MOCK_BIN/logger" <<'MOCK'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$MOCK_LOGGER_LOG"
MOCK

cat > "$MOCK_LIB/sentry_sdk.py" <<'PY'
import contextlib
import json
import os

_active_scope = None


class Scope:
    def __init__(self):
        self.tags = {}
        self.fingerprint = None

    def set_tag(self, key, value):
        self.tags[key] = value


def init(**_kwargs):
    pass


@contextlib.contextmanager
def push_scope():
    global _active_scope
    previous = _active_scope
    _active_scope = Scope()
    try:
        yield _active_scope
    finally:
        _active_scope = previous


def capture_message(message, level=None):
    event = {
        "message": message,
        "level": level,
        "tags": dict(_active_scope.tags),
        "fingerprint": _active_scope.fingerprint,
    }
    with open(os.environ["MOCK_SENTRY_EVENTS_FILE"], "a", encoding="utf-8") as output:
        output.write(json.dumps(event) + "\n")


def flush(timeout=None):
    pass
PY

chmod 0700 "$MOCK_BIN"/*

export MOCK_RCLONE_LOG="$TMP_DIR/rclone.log"
export MOCK_UPLOAD_LOG="$TMP_DIR/upload.log"
export MOCK_RCLONE_MODE=normal
export MOCK_RCLONE_BYTES=100
export MOCK_DOCKER_LOG="$TMP_DIR/docker.log"
export MOCK_LOGGER_LOG="$TMP_DIR/logger.log"
export MOCK_SENTRY_EVENTS_FILE="$TMP_DIR/sentry-events.jsonl"
export MOCK_PYTHON_BIN="$(command -v python3)"
export PYTHONPATH="$MOCK_LIB${PYTHONPATH:+:$PYTHONPATH}"
export SENTRY_DSN_FILE="$TMP_DIR/sentry-dsn"
printf 'mock-dsn\n' > "$SENTRY_DSN_FILE"

export R2_BUDGET_RCLONE_BIN="$MOCK_BIN/rclone"
export R2_BUDGET_PYTHON_BIN="$(command -v python3)"
export R2_BUDGET_STAT_BIN="$MOCK_BIN/stat"
export R2_BUDGET_FLOCK_BIN="$MOCK_BIN/flock"
export R2_BUDGET_LOGGER_BIN="$MOCK_BIN/logger"
export R2_BUDGET_DOCKER_BIN="$MOCK_BIN/docker"
export R2_BUDGET_LOCK_FILE="$TMP_DIR/r2-budget.lock"
export R2_BUDGET_REMOTES="r2backup:home-collector-backups,r2ingest:investments-ingest"
export R2_BUDGET_WARNING_BYTES=5000000000
export R2_BUDGET_MAX_BYTES=7000000000

readonly ARCHIVE="$TMP_DIR/archive.age"
readonly TARGET="r2backup:home-collector-backups/home-collector-test.tar.age"
printf 'mock archive for budget guard\n' > "$ARCHIVE"
export GUARD_SOURCE ARCHIVE TARGET

run_guarded_copyto() {
  local immutable="${1:-0}"
  local target="${2:-$TARGET}"
  TEST_IMMUTABLE="$immutable" TEST_TARGET="$target" bash -Eeuo pipefail -c '
    source "$GUARD_SOURCE"
    if [[ "$TEST_IMMUTABLE" == 1 ]]; then
      r2_budget_guarded_copyto "$ARCHIVE" "$TEST_TARGET" --immutable
    else
      r2_budget_guarded_copyto "$ARCHIVE" "$TEST_TARGET"
    fi
  '
}

if ! run_guarded_copyto > "$TMP_DIR/normal.log" 2>&1; then
  fail "normal below-threshold inventory should pass the guard"
fi
assert_contains "$MOCK_UPLOAD_LOG" "copyto $ARCHIVE $TARGET"
[[ "$(/usr/bin/wc -l < "$MOCK_RCLONE_LOG" | /usr/bin/tr -d '[:space:]')" == 2 ]] \
  || fail "normal pass should read both configured R2 roots"
[[ ! -s "$MOCK_DOCKER_LOG" ]] || fail "normal pass should not emit a Sentry event"

: > "$MOCK_UPLOAD_LOG"
if ! run_guarded_copyto 1 "$TARGET" > "$TMP_DIR/collector-options.log" 2>&1; then
  fail "normal inventory should pass with the collector's immutable option"
fi
assert_contains "$MOCK_UPLOAD_LOG" "copyto --immutable $ARCHIVE $TARGET"

: > "$MOCK_UPLOAD_LOG"
export MOCK_RCLONE_BYTES=2500000000
if ! run_guarded_copyto > "$TMP_DIR/warning.log" 2>&1; then
  fail "usage at the warning threshold should allow the upload"
fi
assert_contains "$MOCK_UPLOAD_LOG" "copyto $ARCHIVE $TARGET"
python3 - "$MOCK_SENTRY_EVENTS_FILE" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as events_file:
    events = [json.loads(line) for line in events_file]
assert any(
    event["tags"].get("severity") == "warning"
    and event["fingerprint"][-1] == "storage-warning"
    for event in events
), "warning threshold did not produce the expected mocked Sentry event"
PY

: > "$MOCK_RCLONE_LOG"
: > "$MOCK_UPLOAD_LOG"
export MOCK_RCLONE_MODE=unreadable
if run_guarded_copyto > "$TMP_DIR/unreadable.log" 2>&1; then
  fail "unreadable inventory should fail the guard"
fi
if [[ -s "$MOCK_UPLOAD_LOG" ]]; then
  fail "unreadable inventory must stop before upload"
fi
assert_contains "$MOCK_DOCKER_LOG" usage_unverifiable

: > "$MOCK_UPLOAD_LOG"
export MOCK_RCLONE_MODE=malformed
if run_guarded_copyto > "$TMP_DIR/malformed.log" 2>&1; then
  fail "malformed inventory JSON should fail the guard"
fi
[[ ! -s "$MOCK_UPLOAD_LOG" ]] || fail "malformed inventory must stop before upload"

: > "$MOCK_UPLOAD_LOG"
export MOCK_RCLONE_MODE=normal
export R2_BUDGET_REMOTES=invalid
if run_guarded_copyto > "$TMP_DIR/invalid-remotes.log" 2>&1; then
  fail "malformed remote configuration should fail the guard"
fi
[[ ! -s "$MOCK_UPLOAD_LOG" ]] || fail "invalid remote configuration must stop before upload"

: > "$MOCK_UPLOAD_LOG"
export R2_BUDGET_REMOTES=""
if run_guarded_copyto > "$TMP_DIR/empty-remotes.log" 2>&1; then
  fail "empty remote configuration should fail the guard"
fi
[[ ! -s "$MOCK_UPLOAD_LOG" ]] || fail "empty remote configuration must stop before upload"

: > "$MOCK_UPLOAD_LOG"
export R2_BUDGET_REMOTES="r2backup:home-collector-backups,r2ingest:investments-ingest"
if run_guarded_copyto 0 "r2other:other-bucket/archive.age" > "$TMP_DIR/uncovered-target.log" 2>&1; then
  fail "destination outside the configured bucket roots should fail the guard"
fi
[[ ! -s "$MOCK_UPLOAD_LOG" ]] || fail "uncovered destination must stop before upload"

: > "$MOCK_DOCKER_LOG"
: > "$MOCK_UPLOAD_LOG"
export MOCK_RCLONE_MODE=normal
export MOCK_RCLONE_BYTES=3500000000
if run_guarded_copyto > "$TMP_DIR/limit.log" 2>&1; then
  fail "projected usage above the ceiling should fail the guard"
fi
if [[ -s "$MOCK_UPLOAD_LOG" ]]; then
  fail "projected limit violation must stop before upload"
fi
assert_contains "$MOCK_DOCKER_LOG" budget_exceeded

python3 - "$TMP_DIR/collector.sqlite3" <<'PY'
import sqlite3
import sys

with sqlite3.connect(sys.argv[1]) as database:
    database.execute(
        "CREATE TABLE diagnostics(key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)"
    )
PY
export COLLECTOR_DIAGNOSTICS_DB="$TMP_DIR/collector.sqlite3"
bash -Eeuo pipefail -c 'source "$GUARD_SOURCE"; R2_BUDGET_FAILURE_CODE=budget_exceeded; r2_budget_mark_collector_failed'
diagnostics=$(python3 - "$COLLECTOR_DIAGNOSTICS_DB" <<'PY'
import sqlite3
import sys

with sqlite3.connect(sys.argv[1]) as database:
    rows = dict(database.execute("SELECT key, value FROM diagnostics"))
print(f"{rows.get('offdevice_backup')}|{rows.get('offdevice_backup_error')}")
PY
)
[[ "$diagnostics" == "failed|budget_exceeded" ]] \
  || fail "collector failure diagnostics were not persisted correctly: $diagnostics"

python3 - "$MOCK_SENTRY_EVENTS_FILE" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as events_file:
    events = [json.loads(line) for line in events_file]
assert any(
    event["tags"].get("operation") == "r2_budget"
    and event["fingerprint"][-1] == "usage_unverifiable"
    and event["level"] == "error"
    for event in events
), "unreadable inventory event was not passed to the mocked Sentry SDK"
assert any(
    event["tags"].get("operation") == "r2_budget"
    and event["fingerprint"][-1] == "budget_exceeded"
    and event["level"] == "error"
    for event in events
), "limit violation event was not passed to the mocked Sentry SDK"
PY

printf 'PASS: normal/warning uploads, fail-closed inventory/config/limit paths, collector diagnostics, and mocked Sentry handoff\n'
