#!/usr/bin/python3
"""PreToolUse hook for the devops agent (runs as the agent user; root-owned, read-only to it).

Only `sudo -n /opt/home-server-devops/bin/ops exec|elevate ...` is affected:
  - a valid grant file for this session  -> allow (the owner approved; ops exec re-checks as root)
  - a deny marker for this session       -> deny (the owner denied, or the request expired)
  - otherwise                            -> defer: the run ends, the worker asks the owner
Everything else gets no opinion (normal permission rules apply). If this hook fails, Claude
falls back to normal rules, and `ops exec` still refuses without a grant.
"""
import json
import re
import sys
import time
from pathlib import Path

GRANTS = Path("/var/lib/home-server-devops-grants")
EXEC = re.compile(r"^\s*sudo\s+-n\s+/opt/home-server-devops/bin/ops\s+(exec|elevate)\b")
SESSION = re.compile(r"^[0-9a-f-]{36}$")


def decision(event: dict, now: float, grants: Path = GRANTS) -> str | None:
    cmd = str((event.get("tool_input") or {}).get("command", ""))
    if event.get("tool_name") != "Bash" or not EXEC.match(cmd):
        return None
    session = str(event.get("session_id", ""))
    if not SESSION.fullmatch(session) or (grants / f"{session}.denied").exists():
        return "deny"
    try:
        g = json.loads((grants / f"{session}.json").read_text())
    except (OSError, ValueError):
        return "defer"
    return "allow" if g.get("session") == session and float(g.get("expires", 0)) > now else "defer"


def main() -> int:
    d = decision(json.load(sys.stdin), time.time())
    if d:
        out = {"hookEventName": "PreToolUse", "permissionDecision": d}
        if d == "deny":
            out["permissionDecisionReason"] = "Root was not approved: the owner denied it, revoked it, or the request expired. Report without it."
        print(json.dumps({"hookSpecificOutput": out}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
