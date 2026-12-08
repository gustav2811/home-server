#!/usr/bin/python3
"""Slack gateway for the devops agent (runs as the unprivileged user home-server-devops-chat).

  chat_gateway.py run                 long-running service (systemd)
  chat_gateway.py discover TOKENFILE  print the workspace ID and who has messaged the bot, for chat.json

This process holds the bot token and nothing else: no sudo, no docker, no OAuth token.
It only makes outbound HTTPS calls to slack.com (polling the owner's DM with the bot; no
Socket Mode, no public webhook), accepts messages only from the owner, and never runs commands
itself. Requests go to the root handler (chat_root.py) through the inbox spool; replies and
notifications come back through the outbox spool.
"""
import json
import os
import re
import secrets
import sys
import threading
import time
from decimal import Decimal
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

SPOOL = Path(os.environ.get("CHAT_SPOOL", "/var/spool/home-server-devops-chat"))
STATE = Path(os.environ.get("CHAT_STATE", "/var/lib/home-server-devops-chat"))
CONFIG = Path(os.environ.get("CHAT_CONFIG", "/etc/home-server-devops/chat.json"))
API = "https://slack.com/api"

POLL_SECONDS = 5               # conversations.history is Tier 3 (~50/min) for internal apps
HISTORY_WINDOW = 24 * 3600     # threads older than this are no longer watched for replies
MAX_MESSAGE_AGE = 600          # ignore owner messages older than 10 minutes (e.g. sent while down)
INBOUND_PER_MINUTE = 20
OUTBOX_MAX_AGE = 24 * 3600     # drop undeliverable notifications after a day
MAX_TEXT = 3900
MSG_MAP_KEEP = 500
OUTBOX_NAME = re.compile(r"^[0-9]{10,}-[0-9a-f]{8}\.json$")
NOTIF_ID = re.compile(r"^[0-9a-f]{4}$")
TS = re.compile(r"^[0-9]{10}\.[0-9]{6}$")
SLACK_ID = re.compile(r"^[A-Z0-9]{8,12}$")
TOKEN = re.compile(r"^xoxb-[0-9]+-[0-9]+-[A-Za-z0-9]{20,40}$")
APP_TOKEN = re.compile(r"^xapp-[0-9]+-[A-Z0-9]+-[0-9]+-[a-f0-9]{32,80}$")
MD_LINK = re.compile(r"\[([^\]]{0,200})\]\((https?://[^)\s]{1,500})\)")
# Buttons: action_id -> inbox command. Values are re-validated here and again by the root handler.
ACTIONS = {"details": "details", "stop": "stop", "deny": "deny", "pause": "pause", "resume": "resume",
           "revoke": "revoke", "status": "status", "home": "home", "snooze": "snooze", "snooze_morning": "snooze",
           "unsnooze": "unsnooze", "feedback_up": "feedback", "feedback_down": "feedback"}
SOCKET_PING_SECONDS = 30
NOTE_ACTION = re.compile(r"^(keep|discard)_note_([0-9]{1,9})$")
CURATOR_ACTION = re.compile(r"^cur_(delete|keep|request|skip|revert)_([0-9]{1,9})$")
DETAIL_WORDS = {"details", "detail", "logs", "log", "more"}
SIMPLE = {"status", "stop", "pause", "resume", "forget", "deny", "revoke", "unsnooze"}
SNOOZE_ARG = re.compile(r"^(?:([1-9]|1[0-2])h|morning|tomorrow)$")
FEEDBACK = re.compile(r"^(up|down):[0-9a-f]{4}$")

# Slack's message box treats a leading "/" as a slash command, so commands are plain words.
# A message must be exactly the command, so free text such as "stop restarting immich" is
# never mistaken for "stop".
HELP = ("Hi, I'm Marvin, your house steward. Anything you write comes to me. Reply in a notification's thread to continue that incident; "
        "a new message continues your last chat for 30 minutes.\n"
        "Commands (send the word on its own, or /marvin <word>; answered straight away):\n"
        "status  short server status\n"
        "details [id]  full report for a notification (or reply 'details' in its thread)\n"
        "stop  kill a running agent session\n"
        "pause  kill switch: stage 1, alert dispatch off, queued events cancelled\n"
        "resume  alert dispatch back on (stage stays as is)\n"
        "forget  clear all owner notes the agent keeps\n"
        "snooze [2h|morning]  only problems and root requests for a while (default 1h); unsnooze to undo\n"
        "approve 123456  approve the pending root request with your authenticator code\n"
        "deny  refuse the pending root request\n"
        "revoke  end root access now and stop running root commands\n"
        "help  this list")


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def interpret(text: str, reply_notif: str | None) -> tuple[str, str, str]:
    """Map an owner message to ("inbox", cmd, arg) for the root handler or ("reply", text, "")."""
    words = text.strip().lower().split()
    if not words:
        return ("reply", HELP, "")
    head = words[0].lstrip("/!")
    if len(words) == 1 and head in SIMPLE:
        return ("inbox", head, "")
    if head == "snooze" and len(words) <= 2:
        arg = words[1] if len(words) == 2 else "1h"
        if SNOOZE_ARG.fullmatch(arg):
            return ("inbox", "snooze", "morning" if arg == "tomorrow" else arg)
        return ("reply", "Snooze for 1h to 12h, or until morning: `snooze 2h`, `snooze morning`.", "")
    if head == "approve" and len(words) <= 2:
        if len(words) == 2 and re.fullmatch(r"[0-9]{6}", words[1]):
            return ("inbox", "approve", words[1])
        return ("reply", "Send approve followed by the 6-digit code from your authenticator app, or use the Face ID link.", "")
    if head in DETAIL_WORDS and len(words) <= 2:
        nid = words[1].lstrip("#") if len(words) == 2 else (reply_notif or "")
        if nid and not NOTIF_ID.fullmatch(nid):
            return ("reply", "Notification IDs look like a7f3.", "")
        return ("inbox", "details", nid)
    if len(words) == 1 and head in ("help", "commands"):
        return ("reply", HELP, "")
    return ("inbox", "message", text.strip()[:2000])


def owner_text(msg: dict, owner_user: str, now: float) -> str | None:
    """Text of a fresh plain message typed by the owner, else None (bots, edits, joins, files...)."""
    if msg.get("type") != "message" or msg.get("subtype") or msg.get("bot_id") or msg.get("user") != owner_user:
        return None
    ts = msg.get("ts")
    if not isinstance(ts, str) or not TS.fullmatch(ts) or now - float(ts) > MAX_MESSAGE_AGE:
        return None
    text = msg.get("text")
    if not isinstance(text, str) or not text.strip() or len(text) > 2000:
        return None
    return text


def escape(text: str) -> str:
    """Slack treats <...> as links and mentions (<!channel>); never let log text create them."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def safe_markdown(text: str, allowed_host: str | None) -> str:
    """Model output in a markdown block: keep links only to our own tailnet host, else show them as text."""
    def repl(m):
        label, url = m.group(1), m.group(2)
        return m.group(0) if allowed_host and url.startswith(f"https://{allowed_host}") else f"{label} ({url})"
    return MD_LINK.sub(repl, text)


def escape_blocks(node, allowed_host: str | None = None):
    """Escape every mrkdwn text object and defang links in markdown blocks, wherever they sit in a card."""
    if isinstance(node, list):
        return [escape_blocks(n, allowed_host) for n in node]
    if not isinstance(node, dict):
        return node
    out = {k: escape_blocks(v, allowed_host) for k, v in node.items()}
    if out.get("type") == "mrkdwn" and isinstance(out.get("text"), str):
        out["text"] = escape(out["text"])
    if out.get("type") == "markdown" and isinstance(out.get("text"), str):
        out["text"] = safe_markdown(out["text"], allowed_host)
    return out


def newer(a: str, b: str) -> bool:
    return Decimal(a) > Decimal(b)


class RateLimit:
    def __init__(self, per_minute: int):
        self.per_minute, self.times = per_minute, []

    def allow(self, now: float) -> bool:
        self.times = [t for t in self.times if now - t < 60]
        if len(self.times) >= self.per_minute:
            return False
        self.times.append(now)
        return True


class Slack:
    def __init__(self, token: str, app: bool = False):
        if not (APP_TOKEN if app else TOKEN).fullmatch(token):
            raise SystemExit("slack app-level token must look like xapp-..." if app else "slack token must be a bot token (xoxb-...)")
        self._token = token

        class NoRedirect(HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        self._opener = build_opener(NoRedirect)

    def call(self, method: str, **params) -> dict:
        body = urlencode({k: (json.dumps(v) if isinstance(v, (list, dict)) else v) for k, v in params.items()}).encode()
        req = Request(f"{API}/{method}", data=body, headers={
            "Authorization": f"Bearer {self._token}", "Content-Type": "application/x-www-form-urlencoded"})
        try:
            with self._opener.open(req, timeout=20) as resp:
                data = json.loads(resp.read(2_000_000))
        except HTTPError as exc:  # never include headers: they contain the token
            if exc.code == 429:
                time.sleep(min(int(exc.headers.get("Retry-After", "30") or 30), 120))
            raise RuntimeError(f"slack {method} HTTP {exc.code}") from None
        except Exception as exc:
            raise RuntimeError(f"slack {method} {type(exc).__name__}") from None
        if not data.get("ok"):
            raise RuntimeError(f"slack {method} error: {str(data.get('error'))[:80]}")
        return data


def write_inbox(cmd: str, arg: str, thread: str | None, notif: str | None = None) -> None:
    name = f"{time.time_ns()}-{secrets.token_hex(4)}.json"  # ns: strict send order
    tmp = SPOOL / "tmp" / name
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump({"v": 1, "cmd": cmd, "arg": arg, "thread": thread, "notif": notif, "ts": int(time.time())}, fh)
    os.replace(tmp, SPOOL / "inbox" / name)  # same filesystem: the root handler never sees a partial file


class Gateway:
    def __init__(self, slack: Slack, team_id: str, owner_user: str, app: Slack | None = None, allowed_host: str | None = None):
        self.slack, self.owner_user, self.app, self.allowed_host = slack, owner_user, app, allowed_host
        auth = slack.call("auth.test")
        if auth.get("team_id") != team_id:
            raise SystemExit("bot token belongs to a different Slack workspace than chat.json says")
        self.channel = slack.call("conversations.open", users=owner_user)["channel"]["id"]
        self.lock = threading.Lock()
        self.msg_map = self._load("msg_map.json", {})        # notification message ts -> notification id
        self.key_map = self._load("key_map.json", {})        # message key -> ts, for in-place updates
        self.seen_events: list[str] = []
        state = self._load("poll.json", {})
        self.last_top = state.get("last_top") or f"{time.time():.6f}"   # first start: nothing old is processed
        self.seen_replies = state.get("seen_replies", {})            # thread parent ts -> newest handled reply ts
        self.rate = RateLimit(INBOUND_PER_MINUTE)

    def _load(self, name: str, default):
        try:
            return json.loads((STATE / name).read_text())
        except (OSError, ValueError):
            return default

    def _save(self, name: str, data) -> None:
        tmp = STATE / f".{name}.tmp"
        tmp.write_text(json.dumps(data))
        tmp.replace(STATE / name)

    def send(self, text: str, thread: str | None = None, notif: str | None = None, blocks: list | None = None,
             key: str | None = None, update_key: str | None = None) -> None:
        params = {"channel": self.channel, "text": escape(text[:MAX_TEXT]), "unfurl_links": "false", "unfurl_media": "false"}
        if blocks:
            params["blocks"] = json.dumps(escape_blocks(blocks[:50], self.allowed_host))
        with self.lock:
            target = self.key_map.get(update_key) if update_key else None
        if target:
            self.slack.call("chat.update", **{k: v for k, v in params.items() if k in ("channel", "text", "blocks")}, ts=target)
            if notif:  # a progress card that became a notification: replies in its thread continue that session
                with self.lock:
                    self.msg_map[target] = notif
                    self._save("msg_map.json", self.msg_map)
            return
        if thread and TS.fullmatch(thread):
            params["thread_ts"] = thread
        res = self.slack.call("chat.postMessage", **params)
        if key and isinstance(res.get("ts"), str):
            with self.lock:
                self.key_map[key] = res["ts"]
                while len(self.key_map) > MSG_MAP_KEEP:
                    self.key_map.pop(next(iter(self.key_map)))
                self._save("key_map.json", self.key_map)
        if notif and isinstance(res.get("ts"), str):
            with self.lock:
                self.msg_map[res["ts"]] = notif
                while len(self.msg_map) > MSG_MAP_KEEP:
                    self.msg_map.pop(next(iter(self.msg_map)))
                self._save("msg_map.json", self.msg_map)

    def handle(self, text: str, thread: str | None, now: float) -> None:
        if not self.rate.allow(now):
            log("inbound rate limit hit; message dropped")
            return
        with self.lock:
            reply_notif = self.msg_map.get(thread) if thread else None
        kind, a, b = interpret(text, reply_notif)
        if kind == "inbox":
            write_inbox(a, b, thread, reply_notif)
        else:
            self.send(a, thread=thread)

    def poll_once(self, now: float) -> None:
        oldest = f"{now - HISTORY_WINDOW:.6f}"
        history = self.slack.call("conversations.history", channel=self.channel, oldest=oldest, limit=200).get("messages", [])
        for msg in sorted(history, key=lambda m: Decimal(m.get("ts", "0"))):
            ts = msg.get("ts", "")
            if not TS.fullmatch(ts):
                continue
            if newer(ts, self.last_top):
                self.last_top = ts
                text = owner_text(msg, self.owner_user, now)
                if text is not None:
                    self.handle(text, None, now)
            latest = msg.get("latest_reply")
            if isinstance(latest, str) and TS.fullmatch(latest) and newer(latest, self.seen_replies.get(ts, ts)):
                self.poll_thread(ts, now)
        cutoff = Decimal(oldest)
        self.seen_replies = {k: v for k, v in self.seen_replies.items() if Decimal(k) >= cutoff}
        self._save("poll.json", {"last_top": self.last_top, "seen_replies": self.seen_replies})

    def poll_thread(self, parent: str, now: float) -> None:
        seen = self.seen_replies.get(parent, parent)
        replies = self.slack.call("conversations.replies", channel=self.channel, ts=parent, oldest=seen, limit=100).get("messages", [])
        for r in sorted(replies, key=lambda m: Decimal(m.get("ts", "0"))):
            ts = r.get("ts", "")
            if not TS.fullmatch(ts) or ts == parent or not newer(ts, seen):
                continue
            self.seen_replies[parent] = ts
            text = owner_text(r, self.owner_user, now)
            if text is not None:
                self.handle(text, parent, now)

    def poll_forever(self) -> None:
        backoff = POLL_SECONDS
        while True:
            try:
                self.poll_once(time.time())
                (STATE / "heartbeat").touch()
                backoff = POLL_SECONDS
            except Exception as exc:
                log(f"poll failed: {exc}")
                backoff = min(backoff * 2, 300)
            time.sleep(backoff)

    def flush_outbox(self) -> None:
        for path in sorted((SPOOL / "outbox").iterdir()):
            if not OUTBOX_NAME.fullmatch(path.name) or path.is_symlink() or not path.is_file():
                continue
            try:
                item = json.loads(path.read_text())
            except (OSError, ValueError):
                path.unlink(missing_ok=True)
                continue
            if time.time() - float(item.get("ts", 0)) > OUTBOX_MAX_AGE:
                log(f"dropping undeliverable outbox item {path.name}")
                path.unlink(missing_ok=True)
                continue
            notif = item.get("notif") if isinstance(item.get("notif"), str) and NOTIF_ID.fullmatch(item["notif"]) else None
            thread = item.get("thread") if isinstance(item.get("thread"), str) else None
            reply_to = item.get("reply_to_notif")
            if thread is None and isinstance(reply_to, str) and NOTIF_ID.fullmatch(reply_to):
                with self.lock:  # answer in the thread of an earlier notification (follow-ups)
                    thread = next((ts for ts, n in self.msg_map.items() if n == reply_to), None)
            if item.get("type") == "ephemeral":  # "only visible to you": acknowledgements that should not buzz
                try:
                    self.slack.call("chat.postEphemeral", channel=self.channel, user=self.owner_user, text=escape(str(item.get("text", ""))[:3000]))
                except Exception as exc:
                    log(f"ephemeral not sent: {exc}")
                path.unlink(missing_ok=True)
                continue
            if item.get("type") == "home":  # disposable: a newer one follows; never block messages behind it
                try:
                    if isinstance(item.get("view"), dict):
                        self.slack.call("views.publish", user_id=self.owner_user, view=json.dumps(escape_blocks(item["view"], self.allowed_host)))
                except Exception as exc:
                    log(f"home tab not updated: {exc}")
                path.unlink(missing_ok=True)
                continue
            blocks = item.get("blocks") if isinstance(item.get("blocks"), list) else None
            key = item.get("key") if isinstance(item.get("key"), str) else None
            update_key = item.get("update_key") if isinstance(item.get("update_key"), str) else None
            self.send(str(item.get("text", "")), thread=thread, notif=notif, blocks=blocks, key=key, update_key=update_key)  # raises -> retry
            path.unlink(missing_ok=True)

    # ---------- Socket Mode ----------

    def first_time(self, event_id: str | None) -> bool:
        if not event_id:
            return True
        if event_id in self.seen_events:
            return False
        self.seen_events = (self.seen_events + [event_id])[-500:]
        return True

    def on_message_event(self, ev: dict, now: float) -> None:
        if ev.get("channel") != self.channel:
            return
        text = owner_text(ev, self.owner_user, now)
        ts = ev.get("ts", "")
        parent = ev.get("thread_ts") if ev.get("thread_ts") not in (None, ts) else None
        if not TS.fullmatch(ts):
            return
        with self.lock:  # keep the polling fallback from handling the same message again
            if parent and TS.fullmatch(parent):
                if newer(ts, self.seen_replies.get(parent, parent)):
                    self.seen_replies[parent] = ts
            elif newer(ts, self.last_top):
                self.last_top = ts
        if text is not None:
            self.handle(text, parent if parent and TS.fullmatch(parent) else None, now)

    def on_block_actions(self, payload: dict) -> None:
        if (payload.get("user") or {}).get("id") != self.owner_user:
            log("dropped a button click from someone other than the owner")
            return
        container = payload.get("container") or {}
        msg_ts = container.get("message_ts") if container.get("type") == "message" else None
        thread = msg_ts if isinstance(msg_ts, str) and TS.fullmatch(msg_ts) else None
        for act in payload.get("actions", [])[:5]:
            note = NOTE_ACTION.fullmatch(str(act.get("action_id") or ""))
            if note:
                with self.lock:
                    notif = self.msg_map.get(thread) if thread else None
                write_inbox(f"{note.group(1)}_note", note.group(2), thread, notif)
                continue
            cur = CURATOR_ACTION.fullmatch(str(act.get("action_id") or ""))
            if cur:
                with self.lock:
                    notif = self.msg_map.get(thread) if thread else None
                write_inbox("curator", f"{cur.group(1)}:{cur.group(2)}", thread, notif)
                continue
            cmd = ACTIONS.get(act.get("action_id"))
            if cmd is None:
                continue  # link buttons (approve_link) just open the page
            value = str(act.get("value") or "")
            if cmd == "details":
                arg = value if NOTIF_ID.fullmatch(value) else ""
            elif cmd == "snooze":
                arg = value if SNOOZE_ARG.fullmatch(value) and value != "tomorrow" else "1h"
            elif cmd == "feedback":
                if not FEEDBACK.fullmatch(value):
                    continue
                arg = value
            else:
                arg = ""
            with self.lock:
                notif = self.msg_map.get(thread) if thread else None
            write_inbox(cmd, arg, thread, notif)

    def on_slash(self, payload: dict, now: float) -> None:
        if payload.get("user_id") != self.owner_user:
            log("dropped a slash command from someone other than the owner")
            return
        self.handle(str(payload.get("text") or "help")[:2000] or "help", None, now)

    def on_envelope(self, env: dict, now: float) -> None:
        kind, payload = env.get("type"), env.get("payload") or {}
        if kind == "events_api":
            if not self.first_time(payload.get("event_id")):
                return
            ev = payload.get("event") or {}
            if ev.get("type") == "message":
                self.on_message_event(ev, now)
            elif ev.get("type") == "app_home_opened" and ev.get("user") == self.owner_user and ev.get("tab") == "home":
                write_inbox("home", "", None)
        elif kind == "interactive" and payload.get("type") == "block_actions":
            self.on_block_actions(payload)
        elif kind == "slash_commands":
            self.on_slash(payload, now)

    def socket_session(self) -> None:
        """One Socket Mode connection: acknowledge each envelope at once, then handle it."""
        from slack_socket import WebSocket
        url = self.app.call("apps.connections.open")["url"]
        ws = WebSocket.connect(url)
        ws.sock.settimeout(SOCKET_PING_SECONDS)
        try:
            while True:
                try:
                    raw = ws.recv_text()
                except TimeoutError:
                    ws.ping()
                    (STATE / "heartbeat").touch()
                    continue
                env = json.loads(raw)
                if env.get("envelope_id"):
                    ws.send_text(json.dumps({"envelope_id": env["envelope_id"]}))
                (STATE / "heartbeat").touch()
                if env.get("type") == "disconnect":
                    return  # Slack asks us to reconnect (refresh or warning)
                try:
                    self.on_envelope(env, time.time())
                except Exception as exc:
                    log(f"handling envelope failed: {exc}")
        finally:
            ws.close()

    def socket_forever(self) -> None:
        backoff = 2
        while True:
            started = time.time()
            try:
                self.socket_session()
            except Exception as exc:
                log(f"socket mode: {type(exc).__name__}: {str(exc)[:120]}; polling meanwhile")
                try:  # never miss a message while the socket is down
                    self.poll_once(time.time())
                    (STATE / "heartbeat").touch()
                except Exception as exc2:
                    log(f"poll fallback failed: {exc2}")
                backoff = 2 if time.time() - started > 300 else min(backoff * 2, 60)
                time.sleep(backoff)

    def outbox_forever(self) -> None:
        backoff = 2
        while True:
            try:
                self.flush_outbox()
                backoff = 2
            except Exception as exc:
                log(f"outbox delivery failed: {exc}")
                backoff = min(backoff * 2, 120)
            time.sleep(backoff)


def load_owner() -> tuple[str, str]:
    cfg = json.loads(CONFIG.read_text())
    team, user = cfg.get("team_id"), cfg.get("owner_user_id")
    if not (isinstance(team, str) and SLACK_ID.fullmatch(team) and team.startswith("T")
            and isinstance(user, str) and SLACK_ID.fullmatch(user) and user[0] in "UW"):
        raise SystemExit('chat.json needs {"team_id": "T...", "owner_user_id": "U..."}')
    return team, user


def load_allowed_host() -> str | None:
    """Links in model replies are kept only for our own approval host (from chat.json, optional)."""
    try:
        host = json.loads(CONFIG.read_text()).get("link_host")
    except (OSError, ValueError):
        return None
    return host if isinstance(host, str) and re.fullmatch(r"[a-z0-9.-]{3,200}", host) else None


def read_token(path: Path) -> str:
    return "".join(path.read_text().split())


def main(argv: list[str]) -> int:
    if argv[:1] == ["run"]:
        cred = os.environ.get("CREDENTIALS_DIRECTORY")
        if not cred:
            raise SystemExit("run under systemd with LoadCredential=slack-token")
        team, user = load_owner()
        for d in ("inbox", "outbox", "tmp"):
            (SPOOL / d).mkdir(exist_ok=True)
        app_token = read_token(Path(cred) / "slack-app-token") if (Path(cred) / "slack-app-token").exists() else ""
        app = Slack(app_token, app=True) if app_token else None
        gw = Gateway(Slack(read_token(Path(cred) / "slack-token")), team, user, app, load_allowed_host())
        threading.Thread(target=gw.outbox_forever, daemon=True).start()
        if app:
            gw.socket_forever()   # Socket Mode: instant messages, buttons, slash command, Home tab
        else:
            gw.poll_forever()     # no app-level token yet: poll as before
        return 0
    if argv[:1] == ["discover"] and len(argv) == 2:
        slack = Slack(read_token(Path(argv[1])))
        auth = slack.call("auth.test")
        print(f"team_id={auth.get('team_id')} workspace={auth.get('team')!r} bot_user={auth.get('user')!r}")
        for im in slack.call("conversations.list", types="im", limit=50).get("channels", []):
            if im.get("user") not in (None, "USLACKBOT", auth.get("user_id")):
                print(f"owner_user_id candidate: {im.get('user')} (has a DM with the bot)")
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
