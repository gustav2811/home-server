#!/usr/bin/python3
"""Root side of the devops chat (phase 1: deterministic commands, no model). Chat app: Slack.

  chat_root.py inbox   drain the inbox spool (started by home-server-devops-chat-inbox.path)

Also imported by devops_run.py to give each notification a short ID and queue it for the
gateway, falling back to ntfy when the gateway is not running.

Inbox files are written by the unprivileged gateway user, so they are untrusted: only
regular files owned by that user, small, valid JSON, and a command from a fixed set.
"""
import json
import os
import pwd
import re
import secrets
import subprocess
import sys
import time
from pathlib import Path

SPOOL = Path(os.environ.get("CHAT_SPOOL", "/var/spool/home-server-devops-chat"))
GATEWAY_STATE = Path(os.environ.get("CHAT_STATE", "/var/lib/home-server-devops-chat"))
CONFIG = Path(os.environ.get("CHAT_CONFIG", "/etc/home-server-devops/chat.json"))
VAR = Path(os.environ.get("DEVOPS_VAR", "/var/lib/home-server-devops"))
INCIDENTS = Path(os.environ.get("DEVOPS_INCIDENTS", "/var/log/home-server-devops/incidents"))
STAGE_FILE = Path(os.environ.get("DEVOPS_STAGE", "/etc/home-server-devops/stage"))
AUDIT = Path(os.environ.get("CHAT_AUDIT", "/var/log/home-server-devops/chat.log"))
OPS = "/opt/home-server-devops/bin/ops"
GATEWAY_USER = "home-server-devops-chat"
AGENT_USER = "home-server-devops"
DISPATCH_TIMER = "home-server-devops-dispatch.timer"

HEARTBEAT_MAX_AGE = 180
INDEX_KEEP = 200
MAX_INBOX_BYTES = 4096
MAX_PER_RUN = 20
DETAILS_MAX = 3500
INBOX_NAME = re.compile(r"^[0-9]{10,}-[0-9a-f]{8}\.json$")
NOTIF_ID = re.compile(r"^[0-9a-f]{4}$")
THREAD_TS = re.compile(r"^[0-9]{10}\.[0-9]{6}$")
COMMANDS = {"status", "details", "stop", "pause", "resume"}
SECRET_PATTERNS = (re.compile(r"sk-ant-[A-Za-z0-9_-]+"), re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}|\bxapp-[A-Za-z0-9-]{10,}"),
                   re.compile(r"(?i)(password|passwd|secret|token|api[_-]?key)(\s*[=:]\s*)\S+"))


def redact(text: str) -> str:
    text = SECRET_PATTERNS[0].sub("sk-ant-REDACTED", text)
    text = SECRET_PATTERNS[1].sub("REDACTED-SLACK-TOKEN", text)
    return SECRET_PATTERNS[2].sub(lambda m: f"{m.group(1)}{m.group(2)}REDACTED", text)


# ---------- outbox and notification IDs (used by devops_run.py) ----------

def chat_enabled() -> bool:
    return CONFIG.exists()


def gateway_fresh(now: float | None = None) -> bool:
    try:
        return (now or time.time()) - (GATEWAY_STATE / "heartbeat").stat().st_mtime < HEARTBEAT_MAX_AGE
    except OSError:
        return False


def load_index() -> dict:
    try:
        return json.loads((VAR / "notifications.json").read_text())
    except (OSError, ValueError):
        return {}


def register_notification(log_name: str | None, now: float | None = None) -> str:
    """Give a notification a short ID and remember which incident log it belongs to."""
    index = load_index()
    nid = secrets.token_hex(2)
    while nid in index:
        nid = secrets.token_hex(2)
    index[nid] = {"log": log_name, "ts": int(now or time.time())}
    for old in sorted(index, key=lambda k: index[k].get("ts", 0))[:-INDEX_KEEP]:
        del index[old]
    VAR.mkdir(parents=True, exist_ok=True)
    tmp = VAR / "notifications.json.tmp"
    tmp.write_text(json.dumps(index))
    tmp.replace(VAR / "notifications.json")
    return nid


def queue_message(text: str, notif: str | None = None, silent: bool = False, thread: str | None = None) -> None:
    """Hand a message to the gateway. The file is owned by the gateway user so it can delete it."""
    outbox = SPOOL / "outbox"
    name = f"{int(time.time() * 1000)}-{secrets.token_hex(4)}.json"
    tmp = SPOOL / "tmp" / f"root-{name}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        if os.geteuid() == 0:
            pw = pwd.getpwnam(GATEWAY_USER)
            os.fchown(fd, pw.pw_uid, pw.pw_gid)
        os.write(fd, json.dumps({"v": 1, "text": text, "notif": notif, "silent": silent, "thread": thread, "ts": int(time.time())}).encode())
    finally:
        os.close(fd)
    os.replace(tmp, outbox / name)


# ---------- inbox commands ----------

def audit(event: str, **fields) -> None:
    try:
        AUDIT.parent.mkdir(parents=True, exist_ok=True)
        with AUDIT.open("a") as fh:
            fh.write(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "event": event, **fields}) + "\n")
    except OSError:
        pass


def run(*cmd: str, timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def current_stage() -> str:
    try:
        return STAGE_FILE.read_text().strip() or "1"
    except OSError:
        return "1"


def session_running() -> bool:
    return run("pgrep", "-u", AGENT_USER).returncode == 0


def summarize_status(status: dict, dispatch_on: bool, running: bool) -> str:
    lines = []
    disk = []
    for mount, u in (status.get("disk") or {}).items():
        try:
            disk.append(f"{mount} {round(100 * u['used'] / u['total'])}%")
        except (KeyError, TypeError, ZeroDivisionError):
            pass
    lines.append(f"stage {status.get('stage', '?')} · disk " + (", ".join(disk) or "unknown"))
    containers = status.get("containers") or []
    bad = [f"{c.get('name')} ({'unhealthy' if 'unhealthy' in str(c.get('status')) else c.get('state')})"
           for c in containers if c.get("state") != "running" or "unhealthy" in str(c.get("status"))]
    lines.append(f"containers: {len(containers) - len(bad)}/{len(containers)} ok" + (" · problems: " + ", ".join(bad) if bad else ""))
    failed = status.get("failed_units") or []
    lines.append("failed units: " + (", ".join(failed) if failed else "none"))
    lines.append(f"reboot required: {'yes' if status.get('reboot_required') else 'no'}")
    lines.append(f"devops: dispatch {'on' if dispatch_on else 'OFF'} · session {'running' if running else 'idle'}")
    return "\n".join(lines)


def cmd_status(_: str) -> str:
    res = run(OPS, "status")
    try:
        status = json.loads(res.stdout)
    except ValueError:
        return f"status failed (rc={res.returncode})"
    dispatch_on = run("systemctl", "is-active", "--quiet", DISPATCH_TIMER).returncode == 0
    return summarize_status(status, dispatch_on, session_running())


def cmd_details(nid: str) -> str:
    index = load_index()
    if not nid:
        if not index:
            return "No notifications recorded yet."
        nid = max(index, key=lambda k: index[k].get("ts", 0))
    entry = index.get(nid)
    if not entry:
        return f"No notification #{nid} (only the last {INDEX_KEEP} are kept)."
    name = entry.get("log")
    if not name or "/" in name or not (INCIDENTS / name).is_file():
        return f"#{nid} has no incident log."
    text = redact((INCIDENTS / name).read_text(errors="replace"))
    if len(text) > DETAILS_MAX:
        text = text[:DETAILS_MAX] + f"\n… trimmed; full log on the server: {name}"
    return f"#{nid} {name}\n\n{text}"


def cmd_stop(_: str) -> str:
    if not session_running():
        return "No agent session is running."
    run("pkill", "-TERM", "-u", AGENT_USER)
    time.sleep(3)
    if session_running():
        run("pkill", "-KILL", "-u", AGENT_USER)
    return "Agent session stopped. The launcher will report it as UNRESOLVED."


def cmd_pause(_: str) -> str:
    before = current_stage()
    tmp = STAGE_FILE.with_name("stage.tmp")
    tmp.write_text("1\n")
    os.chmod(tmp, 0o644)
    tmp.replace(STAGE_FILE)
    res = run("systemctl", "disable", "--now", DISPATCH_TIMER)
    stopped = cmd_stop("") if session_running() else "No session was running."
    return (f"Paused. Stage {before} -> 1, alert dispatch {'off' if res.returncode == 0 else 'NOT stopped (rc=%d)' % res.returncode}. "
            f"{stopped} Weekly review still runs. Raise the stage again over SSH.")


def cmd_resume(_: str) -> str:
    res = run("systemctl", "enable", "--now", DISPATCH_TIMER)
    if res.returncode != 0:
        return f"Could not start alert dispatch (rc={res.returncode})."
    return f"Alert dispatch on. Stage stays {current_stage()} (raise it over SSH if needed)."


HANDLERS = {"status": cmd_status, "details": cmd_details, "stop": cmd_stop, "pause": cmd_pause, "resume": cmd_resume}


def read_request(path: Path, gateway_uid: int) -> dict | None:
    """Open one inbox file safely; return the validated request or None."""
    if not INBOX_NAME.fullmatch(path.name):
        return None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not (st.st_mode & 0o170000 == 0o100000) or st.st_uid != gateway_uid or st.st_size > MAX_INBOX_BYTES:
            return None
        req = json.loads(os.read(fd, MAX_INBOX_BYTES + 1))
    except (OSError, ValueError):
        return None
    finally:
        os.close(fd)
    if not isinstance(req, dict) or req.get("cmd") not in COMMANDS:
        return None
    arg = req.get("arg", "")
    if not isinstance(arg, str) or (arg and not (req["cmd"] == "details" and NOTIF_ID.fullmatch(arg))):
        return None
    thread = req.get("thread")
    if thread is not None and not (isinstance(thread, str) and THREAD_TS.fullmatch(thread)):
        return None
    return {"cmd": req["cmd"], "arg": arg, "thread": thread}


def drain_inbox(gateway_uid: int) -> int:
    handled = 0
    for path in sorted((SPOOL / "inbox").iterdir()):
        if handled >= MAX_PER_RUN:
            break
        req = read_request(path, gateway_uid)
        try:
            path.unlink()  # always remove, valid or not, so the path unit cannot loop
        except OSError:
            pass
        if req is None:
            audit("rejected", file=path.name[:80])
            continue
        handled += 1
        audit("command", cmd=req["cmd"], arg=req["arg"])
        try:
            reply = HANDLERS[req["cmd"]](req["arg"])
        except Exception as exc:
            reply = f"/{req['cmd']} failed: {type(exc).__name__}"
        queue_message(reply, silent=True, thread=req["thread"])  # answer in the thread it was asked in
    return handled


def main(argv: list[str]) -> int:
    if os.geteuid() != 0 or argv != ["inbox"]:
        print("usage (root): chat_root.py inbox", file=sys.stderr)
        return 2
    drain_inbox(pwd.getpwnam(GATEWAY_USER).pw_uid)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
