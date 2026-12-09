#!/usr/bin/python3
"""Root side of the owner chats (Telegram: one bot per agent). Deterministic commands run here; free text
in Marvin's chat is queued for him as an owner event (devops_events.py) and answered by the worker;
free text in the curator's chat becomes curator feedback.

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

import attention
import cards
import devops_events  # installed beside this file
import elevation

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
THREAD_ID = re.compile(r"^[0-9]{1,12}$")  # a Telegram message ID the answer replies to
AGENTS = ("marvin", "curator")
CURATOR_CHAT_COMMANDS = {"message", "curator", "kino_requests", "kino_new", "kino_memory"}  # all the curator's chat can ask for
COMMANDS = {"status", "details", "stop", "pause", "resume", "message", "forget", "approve", "deny", "revoke", "home",
            "snooze", "unsnooze", "feedback", "keep_note", "discard_note", "forget_note", "curator", "kino_requests", "kino_new", "kino_memory", "notebook", "memory", "enrolfaceid"}
CURATOR_ARG = re.compile(r"^(delete|keep|request|skip|revert|approve|decline|forget):[0-9]{1,9}$")
CURATOR_WORDS = ("curator", "curate")
FEEDBACK = re.compile(r"^(up|down):[0-9a-f]{4}$")
TOTP_CODE = re.compile(r"^[0-9]{6}$")
MAX_MESSAGE = 2000
WORKER_UNIT = "home-server-devops-worker.service"
SECRET_PATTERNS = (re.compile(r"sk-ant-[A-Za-z0-9_-]+"),
                   re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}|\bxapp-[A-Za-z0-9-]{10,}|\b[0-9]{6,12}:AA[A-Za-z0-9_-]{30,}"),
                   re.compile(r"(?i)(password|passwd|secret|token|api[_-]?key)(\s*[=:]\s*)\S+"))


def redact(text: str) -> str:
    text = SECRET_PATTERNS[0].sub("sk-ant-REDACTED", text)
    text = SECRET_PATTERNS[1].sub("REDACTED-CHAT-TOKEN", text)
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


def save_index(index: dict) -> None:
    for old in sorted(index, key=lambda k: index[k].get("ts", 0))[:-INDEX_KEEP]:
        del index[old]
    VAR.mkdir(parents=True, exist_ok=True)
    tmp = VAR / "notifications.json.tmp"
    tmp.write_text(json.dumps(index))
    tmp.replace(VAR / "notifications.json")


def register_notification(log_name: str | None, now: float | None = None, session: str | None = None,
                          title: str | None = None, kind: str | None = None) -> str:
    """Give a notification a short ID and remember its incident log and Claude session."""
    index = load_index()
    nid = secrets.token_hex(2)
    while nid in index:
        nid = secrets.token_hex(2)
    index[nid] = {"log": log_name, "ts": int(now or time.time()), "session": session,
                  "title": (title or "")[:100] or None, "kind": kind}
    save_index(index)
    return nid


def set_session(nid: str, session: str) -> None:
    index = load_index()
    if nid in index:
        index[nid]["session"] = session
        save_index(index)


def queue_message(text: str, notif: str | None = None, silent: bool = False, thread: str | None = None,
                  reply_to_notif: str | None = None, blocks: list | None = None, key: str | None = None,
                  update_key: str | None = None, item_type: str = "message", view: dict | None = None,
                  agent: str = "marvin", fresh: bool = False, media: str | None = None, filename: str | None = None) -> None:
    """Hand a message to the gateway. The file is owned by the gateway user so it can delete it.
    blocks: card (text stays the push/fallback text). key: remember this message so a later item with
    update_key edits it in place. item_type "home" updates Marvin's pinned dashboard with `view`
    (fresh: post it anew at the bottom of the chat instead of editing the pinned one).
    agent: whose chat (bot) it goes to."""
    outbox = SPOOL / "outbox"
    name = f"{time.time_ns()}-{secrets.token_hex(4)}.json"  # ns: strict send order
    tmp = SPOOL / "tmp" / f"root-{name}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        if os.geteuid() == 0:
            pw = pwd.getpwnam(GATEWAY_USER)
            os.fchown(fd, pw.pw_uid, pw.pw_gid)
        os.write(fd, json.dumps({"v": 2, "type": item_type, "text": text, "notif": notif, "silent": silent, "thread": thread,
                                 "reply_to_notif": reply_to_notif, "blocks": blocks, "key": key, "update_key": update_key,
                                 "view": view, "fresh": bool(fresh), "agent": agent if agent in AGENTS else "marvin",
                                 "media": media, "filename": filename,
                                 "ts": int(time.time())}).encode())
    finally:
        os.close(fd)
    os.replace(tmp, outbox / name)


MEDIA_NAME = re.compile(r"^[0-9]{10,}-[0-9a-f]{8}\.(png|jpg|pdf|csv|txt|md|html|json|log)$")


def store_media(data: bytes, ext: str) -> str:
    """Put an image or file where only the gateway can pick it up (spool/media, owned by the gateway user)."""
    name = f"{time.time_ns()}-{secrets.token_hex(4)}.{ext}"
    if not MEDIA_NAME.fullmatch(name):
        raise ValueError("bad media type")
    folder = SPOOL / "media"
    folder.mkdir(exist_ok=True)
    tmp = SPOOL / "tmp" / f"media-{name}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        if os.geteuid() == 0:
            pw = pwd.getpwnam(GATEWAY_USER)
            os.fchown(fd, pw.pw_uid, pw.pw_gid)
        os.write(fd, data)
    finally:
        os.close(fd)
    os.replace(tmp, folder / name)
    return name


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


def status_lines() -> list[str]:
    res = run(OPS, "status")
    try:
        status = json.loads(res.stdout)
    except ValueError:
        return [f"status failed (rc={res.returncode})"]
    dispatch_on = run("systemctl", "is-active", "--quiet", DISPATCH_TIMER).returncode == 0
    return summarize_status(status, dispatch_on, session_running()).splitlines()


def cmd_status(_: str):
    return cards.status_blocks(status_lines())


def publish_home(fresh: bool = False) -> None:
    """Refresh Marvin's dashboard (pinned in his chat). Called after every run, and fresh on /home."""
    if not chat_enabled():
        return
    pending = elevation.latest_pending()
    pend = None
    if pending is not None:
        try:
            pend = {"command": pending["command"], "url": f"{elevation.config()['base_url']}/approve/{pending['id']}"}
        except (OSError, ValueError, KeyError):
            pend = None
    index = load_index()
    recent = [(time.strftime("%a %H:%M", time.localtime(v.get("ts", 0))), v.get("title") or "(untitled)")
              for _, v in sorted(index.items(), key=lambda kv: kv[1].get("ts", 0))]
    paused = run("systemctl", "is-active", "--quiet", DISPATCH_TIMER).returncode != 0
    incidents = [f"{r['codes']} since {time.strftime('%a %H:%M', time.localtime(r['opened']))}" + (f": {r['summary'][:80]}" if r["summary"] else "")
                 for r in devops_events.open_incidents()]
    view = cards.home_view(status_lines(), pend, recent, devops_events.read_notes(), paused,
                           attention.describe(), attention.snoozed_until() is not None, incidents,
                           [dict(r) for r in devops_events.house_notes("kept")], [dict(r) for r in devops_events.house_notes("proposed")])
    queue_message("Home updated", item_type="home", view=view, fresh=fresh)


def cmd_home(_: str) -> None:
    publish_home(fresh=True)
    return None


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
    cancelled = devops_events.cancel_pending("paused by owner")
    grants, killed = elevation.revoke_all()
    if grants or killed:
        stopped += f" Root access revoked ({grants} grant(s), {killed} command(s) stopped)."
    if cancelled:
        stopped += f" {cancelled} queued event(s) cancelled."
    return (f"Paused. Stage {before} -> 1, alert dispatch {'off' if res.returncode == 0 else 'NOT stopped (rc=%d)' % res.returncode}. "
            f"{stopped} Weekly review still runs. Raise the stage again over SSH.")


def cmd_resume(_: str) -> str:
    res = run("systemctl", "enable", "--now", DISPATCH_TIMER)
    if res.returncode != 0:
        return f"Could not start alert dispatch (rc={res.returncode})."
    return f"Alert dispatch on. Stage stays {current_stage()} (raise it over SSH if needed)."


def cmd_forget(_: str) -> str:
    n = len(devops_events.read_notes())
    devops_events.write_notes([])
    return f"Forgot all {n} owner note(s)." if n else "There were no owner notes."


def enqueue_message(text: str, thread: str | None, notif: str | None, agent: str = "marvin") -> str | None:
    """Queue an owner message for Marvin; the worker answers it. Reply only if it must wait.
    Text in the curator's chat (or a reply to a curator card, or "curator ..." in Marvin's chat) goes to Kino's conversation."""
    entry = load_index().get(notif, {}) if notif else {}
    if agent == "curator" or entry.get("kind") == "curator" or text.strip().lower().startswith(CURATOR_WORDS):
        import curator  # lazy: curator imports this module
        about = entry.get("title") if entry.get("kind") == "curator" else None
        return curator.enqueue_chat(text, thread, about)
    devops_events.enqueue("owner", {"text": text, "thread": thread, "notif": notif})
    busy = session_running()
    run("systemctl", "start", "--no-block", WORKER_UNIT)
    return "Queued: the agent is busy with another run and will answer after it." if busy else None


def cmd_approve(code: str) -> str:
    """TOTP fallback for when the tailnet page is unreachable: approve the pending root request."""
    row = elevation.latest_pending()
    if row is None:
        return "No root request is pending."
    try:
        if not elevation.verify_totp(code):
            return "Wrong or already-used code. Nothing approved."
        elevation.decide(row["id"], True, "totp in chat")
    except elevation.Refused as exc:
        return f"Not approved: {exc}"
    return (f"Approved for 30 minutes (this run only): {row['command'][:300]}\n"
            "Every root command will show here. Send revoke to end it now.")


def cmd_deny(_: str) -> str:
    row = elevation.latest_pending()
    if row is None:
        return "No root request is pending."
    try:
        elevation.decide(row["id"], False, "denied in chat")
    except elevation.Refused as exc:
        return f"Could not deny: {exc}"
    return "Denied. The agent will report without root."


def cmd_snooze(arg: str) -> str:
    try:
        until = attention.snooze(arg or "1h")
    except ValueError as exc:
        return str(exc)
    return (f"Snoozed until {attention.local(until):%H:%M}. I'll still tell you straight away about problems and root requests; "
            "everything else waits for a short summary.")


def cmd_unsnooze(_: str) -> str:
    if not attention.unsnooze():
        return "You weren't snoozed."
    held = len(attention.load().get("held", []))
    return "I'm back to telling you things as they happen." + (f" I'll send the {held} update(s) I held within 5 minutes." if held else "")


def cmd_feedback(arg: str):
    vote, nid = arg.split(":")
    entry = load_index().get(nid, {})
    with (VAR / "feedback.jsonl").open("a") as fh:
        fh.write(json.dumps({"ts": int(time.time()), "nid": nid, "vote": vote, "kind": entry.get("kind"),
                             "title": entry.get("title"), "session": entry.get("session")}) + "\n")
    return None  # the gateway already thanked the owner on the button itself


def decide_note(arg: str, keep: bool) -> str:
    try:
        row = devops_events.decide_note(int(arg), keep)
    except devops_events.Refused as exc:
        return f"Nothing changed: {exc}."
    if row["kind"] == "retire":
        return f"Done, I've forgotten house note #{row['target']}." if keep else "Okay, I'll keep that house note."
    return f"Kept. I'll remember: {row['text']}" if keep else "Okay, I won't remember that."


def cmd_keep_note(arg: str) -> str:
    return "That one is already kept. I keep what I verify now; tap Forget if you'd rather I didn't."


def cmd_forget_note(arg: str) -> str:
    """Forget on one of Marvin's notes (a fact he verified, or one of your preferences)."""
    try:
        row = devops_events.forget_any(int(arg))
    except devops_events.Refused as exc:
        return f"Nothing changed: {exc}."
    if row["status"] not in ("active", "proposed"):
        return "That one was already gone."
    return f"Forgotten: {row['text'][:150]}"


def cmd_memory(_: str):
    """/memory in Marvin's chat: your preferences and his verified facts, each with Forget (no AI)."""
    import cards
    rows = devops_events.memory_rows()
    return cards.marvin_memory_card(rows[:40], len(rows))


def cmd_discard_note(arg: str) -> str:
    return cmd_forget_note(arg)  # an old Keep/Discard card still in the chat


def cmd_curator(arg: str):
    """A curator button: delete or keep a series, request or skip a film, revert a cover, approve or decline a household
    request. Only the owner's tap gets here."""
    import curator
    action, number = arg.split(":")
    try:
        note, card = curator.decide(action, int(number))
    except (curator.Refused, OSError) as exc:
        return f"Nothing changed: {exc}."
    if card and action != "revert":
        queue_message(card[0], blocks=card[1], update_key=f"cur-{number}", agent="curator")  # the card becomes its outcome
        return None
    return note


def cmd_kino_requests(_: str):
    """/requests in Kino's chat: the household's latest Seerr requests and where each one is (no AI)."""
    import curator
    try:
        return curator.requests_card()
    except (curator.Refused, OSError) as exc:
        return f"I can't reach Seerr right now ({exc})."


def cmd_kino_memory(_: str):
    """/memory in Kino's chat: what Kino keeps about viewers, titles, creators and the house, each with Forget (no AI)."""
    import curator
    return curator.memory_card()


def cmd_kino_new(_: str):
    """/new in Kino's chat: what arrived in Jellyfin lately (no AI)."""
    import curator
    try:
        return curator.new_card()
    except (curator.Refused, OSError) as exc:
        return f"I can't reach Jellyfin right now ({exc})."


NOTEBOOK_INDEX = Path(os.environ.get("DEVOPS_NOTEBOOK", "/var/lib/home-server-devops-agent/notebook")) / "INDEX.md"


def cmd_notebook(_: str):
    """/notebook: Marvin's INDEX.md as he wrote it (his long-term memory). Read-only here."""
    try:
        text = NOTEBOOK_INDEX.read_text(errors="replace").strip()
    except OSError:
        text = ""
    if not text:
        return "My notebook is still empty. I start it as I work."
    body = redact(text)[:3500]
    more = "\n\n_(trimmed; the full notebook is on the server)_" if len(text) > 3500 else ""
    return "📓 My notebook", [{"type": "markdown", "text": body + more}]


def cmd_enrolfaceid(_: str):
    """/enrolfaceid: a 10-minute window and a button that opens the Face ID setup inside Telegram."""
    import cards
    try:
        return cards.faceid_enrol_card(elevation.telegram_enrol())
    except (elevation.Refused, OSError, KeyError) as exc:
        return f"Face ID setup is not available: {exc}"


def cmd_revoke(_: str) -> str:
    grants, killed = elevation.revoke_all()
    return f"Root access revoked: {grants} grant(s) ended, {killed} running command(s) stopped, pending requests denied."


HANDLERS = {"status": cmd_status, "details": cmd_details, "stop": cmd_stop, "pause": cmd_pause, "resume": cmd_resume,
            "forget": cmd_forget, "approve": cmd_approve, "deny": cmd_deny, "revoke": cmd_revoke, "home": cmd_home,
            "snooze": cmd_snooze, "unsnooze": cmd_unsnooze, "feedback": cmd_feedback,
            "keep_note": cmd_keep_note, "discard_note": cmd_discard_note, "forget_note": cmd_forget_note, "memory": cmd_memory, "curator": cmd_curator,
            "kino_requests": cmd_kino_requests, "kino_new": cmd_kino_new, "kino_memory": cmd_kino_memory, "notebook": cmd_notebook, "enrolfaceid": cmd_enrolfaceid}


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
    if not isinstance(arg, str):
        return None
    if req["cmd"] == "message":
        if not 1 <= len(arg.strip()) <= MAX_MESSAGE or "\x00" in arg:
            return None
    elif req["cmd"] == "approve":
        if not TOTP_CODE.fullmatch(arg):
            return None
    elif req["cmd"] == "snooze":
        if arg and not attention.SNOOZE.fullmatch(arg):
            return None
    elif req["cmd"] == "feedback":
        if not FEEDBACK.fullmatch(arg):
            return None
    elif req["cmd"] == "curator":
        if not CURATOR_ARG.fullmatch(arg):
            return None
    elif req["cmd"] in ("keep_note", "discard_note", "forget_note"):
        if not re.fullmatch(r"[0-9]{1,9}", arg):
            return None
    elif arg and not (req["cmd"] == "details" and NOTIF_ID.fullmatch(arg)):
        return None
    thread = req.get("thread")
    if thread is not None and not (isinstance(thread, str) and THREAD_ID.fullmatch(thread)):
        return None
    agent = req.get("agent", "marvin")
    if agent not in AGENTS or (agent == "curator" and req["cmd"] not in CURATOR_CHAT_COMMANDS):
        return None
    notif = req.get("notif")
    if notif is not None and not (isinstance(notif, str) and NOTIF_ID.fullmatch(notif)):
        return None
    return {"cmd": req["cmd"], "arg": arg, "thread": thread, "notif": notif, "agent": agent}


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
        audit("command", cmd=req["cmd"], arg=req["arg"] if req["cmd"] not in ("message", "approve") else f"{len(req['arg'])} chars",
              notif=req["notif"])
        try:
            if req["cmd"] == "message":
                reply = enqueue_message(req["arg"], req["thread"], req["notif"], req["agent"])
            else:
                reply = HANDLERS[req["cmd"]](req["arg"])
        except Exception as exc:
            reply = f"{req['cmd']} failed: {type(exc).__name__}"
        if isinstance(reply, tuple):  # a card: (fallback text, blocks)
            queue_message(reply[0], silent=True, thread=req["thread"], blocks=reply[1], agent=req["agent"])
        elif reply:  # answer in the chat it was asked in, as a reply if the owner replied to something
            queue_message(reply, silent=True, thread=req["thread"], agent=req["agent"])
        if req["cmd"] in ("pause", "resume", "revoke", "approve", "deny", "forget", "snooze", "unsnooze", "keep_note", "discard_note", "forget_note"):
            try:
                publish_home()
            except Exception:
                pass
    return handled


def main(argv: list[str]) -> int:
    if os.geteuid() != 0 or argv != ["inbox"]:
        print("usage (root): chat_root.py inbox", file=sys.stderr)
        return 2
    drain_inbox(pwd.getpwnam(GATEWAY_USER).pw_uid)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
