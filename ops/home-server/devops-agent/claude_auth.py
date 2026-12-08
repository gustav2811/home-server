"""How the agents authenticate to Claude (root side; imported by devops_run.py and curator.py).

The owner's Console API key (/etc/home-server-devops/anthropic-api-key, root 0600) is preferred:
runs bill against prepaid Console credits, capped by the Console spend limit. Until that file
exists, the Claude Code subscription token (oauth-token) is used as before. Exactly one credential
reaches the agent process; every other Anthropic variable is stripped, so nothing inherited from
root's environment can redirect or re-bill the run.
"""
import os
from pathlib import Path

ETC = Path(os.environ.get("CLAUDE_AUTH_ETC", "/etc/home-server-devops"))
API_KEY_FILE = ETC / "anthropic-api-key"
OAUTH_FILE = ETC / "oauth-token"
VARS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_OAUTH_TOKEN")


class Refused(Exception):
    pass


def _read(path: Path) -> str:
    try:
        return "".join(path.read_text().split())
    except FileNotFoundError:
        return ""


def credential() -> tuple[str, str]:
    """(variable name, secret) for the agent run: the API key if present, else the subscription token."""
    for var in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL"):
        if os.environ.get(var):
            raise Refused(f"{var} set in the environment; refusing to let it reach the agent")
    key = _read(API_KEY_FILE)
    if key:
        # Console keys come as sk-ant-api... or sk-ant-usr...; refuse the two that are not API keys.
        if not key.startswith("sk-ant-") or key.startswith(("sk-ant-oat", "sk-ant-admin")):
            raise Refused(f"{API_KEY_FILE} does not hold a Console API key (sk-ant-api... or sk-ant-usr...)")
        return "ANTHROPIC_API_KEY", key
    token = _read(OAUTH_FILE)
    if not token:
        raise Refused(f"no credential: write {API_KEY_FILE} (or the subscription token to {OAUTH_FILE})")
    return "CLAUDE_CODE_OAUTH_TOKEN", token


def runuser_prefix(user: str) -> tuple[dict, list[str]]:
    """Environment and command prefix that run a command as `user` with exactly one Claude credential.
    The caller appends its own `NAME=value` settings and the command."""
    var, secret = credential()
    env = {k: v for k, v in os.environ.items() if k not in VARS}
    env[var] = secret
    strip = [a for v in VARS if v != var for a in ("-u", v)]
    return env, ["runuser", "-w", var, "-u", user, "--", "/usr/bin/env", *strip]


def method() -> str:
    """Which credential runs will use, for status output (never the secret)."""
    try:
        return {"ANTHROPIC_API_KEY": "Console API key", "CLAUDE_CODE_OAUTH_TOKEN": "subscription token"}[credential()[0]]
    except Refused as exc:
        return f"none ({exc})"


def main(argv: list[str]) -> int:
    """For the shell drills (check-auth.sh, test-permissions.sh), so they use the same credential as real runs:
      claude_auth.py method
      claude_auth.py exec USER HOME COMMAND...   (root) run COMMAND as USER with HOME and the agent credential"""
    if argv == ["method"]:
        print(method())
        return 0
    if len(argv) >= 4 and argv[0] == "exec" and os.geteuid() == 0:
        try:
            env, prefix = runuser_prefix(argv[1])
        except Refused as exc:
            raise SystemExit(f"refusing: {exc}")
        os.execvpe(prefix[0], [*prefix, f"HOME={argv[2]}", "DISABLE_AUTOUPDATER=1", "PATH=/usr/bin:/bin", *argv[3:]], env)
    print(main.__doc__)
    return 2


if __name__ == "__main__":
    import sys
    sys.exit(main(sys.argv[1:]))
