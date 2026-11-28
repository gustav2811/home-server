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
DETAIL_WORDS = {"details", "detail", "logs", "log", "more"}
SIMPLE = {"status", "stop", "pause", "resume", "forget", "deny", "revoke"}

# Slack's message box treats a leading "/" as a slash command, so commands are plain words.
# A message must be exactly the command, so free text such as "stop restarting immich" is
# never mistaken for "stop".
HELP = ("Anything you write goes to the agent. Reply in a notification's thread to continue that incident; "
        "a new message continues your last chat for 30 minutes.\n"
        "Commands (send the word on its own; answered without the agent):\n"
        "status  short server status\n"
        "details [id]  full report for a notification (or reply 'details' in its thread)\n"
        "stop  kill a running agent session\n"
        "pause  kill switch: stage 1, alert dispatch off, queued events cancelled\n"
        "resume  alert dispatch back on (stage stays as is)\n"
        "forget  clear all owner notes the agent keeps\n"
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
    def __init__(self, token: str):
        if not TOKEN.fullmatch(token):
            raise SystemExit("slack token must be a bot token (xoxb-...)")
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
    def __init__(self, slack: Slack, team_id: str, owner_user: str):
        self.slack, self.owner_user = slack, owner_user
        auth = slack.call("auth.test")
        if auth.get("team_id") != team_id:
            raise SystemExit("bot token belongs to a different Slack workspace than chat.json says")
        self.channel = slack.call("conversations.open", users=owner_user)["channel"]["id"]
        self.lock = threading.Lock()
        self.msg_map = self._load("msg_map.json", {})        # notification message ts -> notification id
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

    def send(self, text: str, thread: str | None = None, notif: str | None = None) -> None:
        params = {"channel": self.channel, "text": escape(text[:MAX_TEXT]), "unfurl_links": "false", "unfurl_media": "false"}
        if thread and TS.fullmatch(thread):
            params["thread_ts"] = thread
        res = self.slack.call("chat.postMessage", **params)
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
            self.send(str(item.get("text", "")), thread=thread, notif=notif)  # raises -> retry later
            path.unlink(missing_ok=True)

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
        gw = Gateway(Slack(read_token(Path(cred) / "slack-token")), team, user)
        threading.Thread(target=gw.outbox_forever, daemon=True).start()
        gw.poll_forever()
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
