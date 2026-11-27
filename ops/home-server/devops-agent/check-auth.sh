#!/usr/bin/env bash
# Prove the agent authenticates through the subscription token only and report its expiry.
# Run as root. Never prints the token. Exit 0 only if a real model call succeeds.
set -euo pipefail
umask 077
CLAUDE=/opt/home-server-devops/claude/claude
TOKEN_FILE=/etc/home-server-devops/oauth-token
AGENT=home-server-devops
HOME_DIR=/var/lib/home-server-devops-agent

(( EUID == 0 )) || { echo "run as root" >&2; exit 2; }
for v in ANTHROPIC_API_KEY ANTHROPIC_AUTH_TOKEN ANTHROPIC_BASE_URL; do
  [[ -z "${!v:-}" ]] || { echo "refusing: $v is set in the environment (would bypass the subscription)" >&2; exit 1; }
done
CLAUDE_CODE_OAUTH_TOKEN=$(tr -d '[:space:]' < "$TOKEN_FILE")
[[ -n "$CLAUDE_CODE_OAUTH_TOKEN" ]] || { echo "token file is empty" >&2; exit 1; }
export CLAUDE_CODE_OAUTH_TOKEN

agent_claude() {
  runuser -w CLAUDE_CODE_OAUTH_TOKEN -u "$AGENT" -- /usr/bin/env \
    -u ANTHROPIC_API_KEY -u ANTHROPIC_AUTH_TOKEN -u ANTHROPIC_BASE_URL \
    HOME="$HOME_DIR" DISABLE_AUTOUPDATER=1 PATH=/usr/bin:/bin "$CLAUDE" "$@"
}

echo "== auth status"
agent_claude auth status --text 2>&1 | sed -E 's/(sk-ant-[A-Za-z0-9_-]{4})[A-Za-z0-9_-]*/\1.../g' || true
echo "== model call (sonnet 5.5, medium effort, no tools)"
out=$(agent_claude -p "Reply with exactly: AUTH_OK" --model claude-sonnet-5-5 --effort medium \
        --tools "" --no-session-persistence --output-format json </dev/null 2>/dev/null) || true
python3 - "$out" <<'PY'
import json, re, sys
raw = sys.argv[1]
try:
    d = json.loads(raw)
except ValueError:
    print("non-JSON output:", re.sub(r"sk-ant-[A-Za-z0-9_-]+", "sk-ant-REDACTED", raw)[:400])
    sys.exit(1)
res = re.sub(r"sk-ant-[A-Za-z0-9_-]+", "sk-ant-REDACTED", str(d.get("result", "")))
print("result:", res[:300])
print("is_error:", d.get("is_error"), "| api_error_status:", d.get("api_error_status"), "| terminal_reason:", d.get("terminal_reason"))
sys.exit(0 if "AUTH_OK" in res and not d.get("is_error") else 1)
PY
echo "AUTH CHECK PASSED"
