#!/usr/bin/env bash
# Prove the agent authenticates with exactly the credential claude_auth.py picks (the Console API key
# when /etc/home-server-devops/anthropic-api-key exists, else the subscription token) and that a real
# model call works. Run as root. Never prints a secret. Exit 0 only if the call succeeds.
set -euo pipefail
umask 077
CLAUDE=/opt/home-server-devops/claude/claude
AGENT=home-server-devops
HOME_DIR=/var/lib/home-server-devops-agent

(( EUID == 0 )) || { echo "run as root" >&2; exit 2; }

agent_claude() {
  python3 -I /opt/home-server-devops/bin/claude_auth.py exec "$AGENT" "$HOME_DIR" "$CLAUDE" "$@"
}

echo "== credential: $(python3 -I /opt/home-server-devops/bin/claude_auth.py method)"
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
print("is_error:", d.get("is_error"), "| api_error_status:", d.get("api_error_status"), "| cost_usd:", d.get("total_cost_usd"))
sys.exit(0 if "AUTH_OK" in res and not d.get("is_error") else 1)
PY
echo "AUTH CHECK PASSED"
