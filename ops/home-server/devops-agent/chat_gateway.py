#!/usr/bin/python3
"""Telegram gateway for the devops agent (runs as the unprivileged user home-server-devops-chat).

  chat_gateway.py run                 long-running service (systemd)
  chat_gateway.py discover TOKENFILE  print sender IDs of recent messages, for setting up chat.json

This process holds the bot token and nothing else: no sudo, no docker, no OAuth token.
It only makes outbound HTTPS calls to api.telegram.org, accepts messages only from the owner
allowlist, and never runs commands itself. Requests go to the root handler (chat_root.py)
through the inbox spool; replies and notifications come back through the outbox spool.
"""
import json
import os
import re
import secrets
import sys
import threading
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

SPOOL = Path(os.environ.get("CHAT_SPOOL", "/var/spool/home-server-devops-chat"))
STATE = Path(os.environ.get("CHAT_STATE", "/var/lib/home-server-devops-chat"))
CONFIG = Path(os.environ.get("CHAT_CONFIG", "/etc/home-server-devops/chat.json"))
API = "https://api.telegram.org"

POLL_TIMEOUT = 25
MAX_MESSAGE_AGE = 600          # ignore owner messages older than 10 minutes (e.g. queued while down)
INBOUND_PER_MINUTE = 20
OUTBOX_MAX_AGE = 24 * 3600     # drop undeliverable notifications after a day
MAX_TEXT = 4000                # Telegram limit is 4096
MSG_MAP_KEEP = 500
OUTBOX_NAME = re.compile(r"^[0-9]{10,}-[0-9a-f]{8}\.json$")
NOTIF_ID = re.compile(r"^[0-9a-f]{4}$")
DETAIL_WORDS = {"details", "detail", "logs", "log", "more"}

HELP = ("Commands:\n"
        "/status  short server status\n"
        "/details [id]  full report for a notification (or reply 'details' to it)\n"
        "/stop  kill a running agent session\n"
        "/pause  kill switch: stage 1 and alert dispatch off\n"
        "/resume  alert dispatch back on (stage stays as is)\n"
        "/help  this list")
NOT_YET = "Free-text chat with the agent is not enabled yet (phase 2). " + HELP


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def interpret(text: str, reply_notif: str | None) -> tuple[str, str, str]:
    """Map an owner message to ("inbox", cmd, arg) for the root handler or ("reply", text, "")."""
    words = text.strip().split()
    if not words:
        return ("reply", HELP, "")
    head = words[0].lower().split("@", 1)[0]
    arg = words[1].lower().lstrip("#") if len(words) > 1 else ""
    if head in ("/status",):
        return ("inbox", "status", "")
    if head == "/details" or (reply_notif and len(words) == 1 and head in DETAIL_WORDS):
        nid = arg or reply_notif or ""
        if nid and not NOTIF_ID.fullmatch(nid):
            return ("reply", "Notification IDs look like a7f3.", "")
        return ("inbox", "details", nid)
    if head in ("/stop", "/pause", "/resume"):
        return ("inbox", head[1:], "")
    if head in ("/help", "/start"):
        return ("reply", HELP, "")
    return ("reply", NOT_YET, "")


def accepted(update: dict, owner_user: int, owner_chat: int, now: float) -> tuple[str, int | None] | None:
    """Return (text, reply_to_message_id) only for a fresh private text message from the owner."""
    msg = update.get("message")
    if not isinstance(msg, dict):
        return None
    frm, chat = msg.get("from") or {}, msg.get("chat") or {}
    if frm.get("id") != owner_user or frm.get("is_bot") or chat.get("id") != owner_chat or chat.get("type") != "private":
        return None
    if not isinstance(msg.get("date"), int) or now - msg["date"] > MAX_MESSAGE_AGE:
        return None
    text = msg.get("text")
    if not isinstance(text, str) or len(text) > 2000:
        return None
    reply = (msg.get("reply_to_message") or {}).get("message_id")
    return text, reply if isinstance(reply, int) else None


class RateLimit:
    def __init__(self, per_minute: int):
        self.per_minute, self.times = per_minute, []

    def allow(self, now: float) -> bool:
        self.times = [t for t in self.times if now - t < 60]
        if len(self.times) >= self.per_minute:
            return False
        self.times.append(now)
        return True


class Telegram:
    def __init__(self, token: str):
        if not re.fullmatch(r"[0-9]{5,16}:[A-Za-z0-9_-]{30,64}", token):
            raise SystemExit("telegram token has an unexpected format")
        self._token = token

        class NoRedirect(HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        self._opener = build_opener(NoRedirect)

    def call(self, method: str, payload: dict, timeout: int = 20) -> dict:
        req = Request(f"{API}/bot{self._token}/{method}", data=json.dumps(payload).encode(),
                      headers={"Content-Type": "application/json"})
        try:
            with self._opener.open(req, timeout=timeout) as resp:
                data = json.loads(resp.read(1_000_000))
        except HTTPError as exc:  # never include the URL: it contains the token
            raise RuntimeError(f"telegram {method} HTTP {exc.code}") from None
        except Exception as exc:
            raise RuntimeError(f"telegram {method} {type(exc).__name__}") from None
        if not data.get("ok"):
            raise RuntimeError(f"telegram {method} not ok: {str(data.get('description'))[:120]}")
        return data["result"]


def write_inbox(cmd: str, arg: str) -> None:
    name = f"{int(time.time() * 1000)}-{secrets.token_hex(4)}.json"
    tmp = SPOOL / "tmp" / name
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump({"v": 1, "cmd": cmd, "arg": arg, "ts": int(time.time())}, fh)
    os.replace(tmp, SPOOL / "inbox" / name)  # same filesystem: the root handler never sees a partial file


class Gateway:
    def __init__(self, tg: Telegram, owner_user: int, owner_chat: int):
        self.tg, self.owner_user, self.owner_chat = tg, owner_user, owner_chat
        self.lock = threading.Lock()
        self.msg_map = self._load("msg_map.json", {})       # telegram message_id -> notification id
        self.offset = self._load("offset.json", {}).get("offset", 0)
        self.rate = RateLimit(INBOUND_PER_MINUTE)
        self.dropped = 0

    def _load(self, name: str, default):
        try:
            return json.loads((STATE / name).read_text())
        except (OSError, ValueError):
            return default

    def _save(self, name: str, data) -> None:
        tmp = STATE / f".{name}.tmp"
        tmp.write_text(json.dumps(data))
        tmp.replace(STATE / name)

    def send(self, text: str, silent: bool = False, notif: str | None = None) -> None:
        res = self.tg.call("sendMessage", {"chat_id": self.owner_chat, "text": text[:MAX_TEXT],
                                            "disable_notification": silent, "disable_web_page_preview": True})
        if notif and isinstance(res.get("message_id"), int):
            with self.lock:
                self.msg_map[str(res["message_id"])] = notif
                while len(self.msg_map) > MSG_MAP_KEEP:
                    self.msg_map.pop(next(iter(self.msg_map)))
                self._save("msg_map.json", self.msg_map)

    def handle(self, update: dict, now: float) -> None:
        got = accepted(update, self.owner_user, self.owner_chat, now)
        if got is None:
            self.dropped += 1
            log(f"dropped update {update.get('update_id')} (not owner, stale or not text); total dropped {self.dropped}")
            return
        if not self.rate.allow(now):
            log("inbound rate limit hit; message dropped")
            return
        text, reply_to = got
        with self.lock:
            reply_notif = self.msg_map.get(str(reply_to)) if reply_to else None
        kind, a, b = interpret(text, reply_notif)
        if kind == "inbox":
            write_inbox(a, b)
        else:
            self.send(a, silent=True)

    def poll_forever(self) -> None:
        backoff = 1
        while True:
            try:
                updates = self.tg.call("getUpdates", {"offset": self.offset, "timeout": POLL_TIMEOUT,
                                                      "allowed_updates": ["message"]}, timeout=POLL_TIMEOUT + 15)
                (STATE / "heartbeat").touch()
                backoff = 1
                for up in updates:
                    self.offset = max(self.offset, int(up.get("update_id", 0)) + 1)
                    try:
                        self.handle(up, time.time())
                    except Exception as exc:
                        log(f"handling update failed: {exc}")
                if updates:
                    self._save("offset.json", {"offset": self.offset})
            except Exception as exc:
                log(f"poll failed: {exc}")
                time.sleep(backoff)
                backoff = min(backoff * 2, 300)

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
            self.send(str(item.get("text", "")), silent=bool(item.get("silent")), notif=notif)  # raises -> retry later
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


def load_owner() -> tuple[int, int]:
    cfg = json.loads(CONFIG.read_text())
    user, chat = cfg.get("owner_user_id"), cfg.get("owner_chat_id")
    if not (isinstance(user, int) and isinstance(chat, int) and user > 0 and chat > 0):
        raise SystemExit("chat.json needs positive integer owner_user_id and owner_chat_id (private chat)")
    return user, chat


def read_token(path: Path) -> str:
    return "".join(path.read_text().split())


def main(argv: list[str]) -> int:
    if argv[:1] == ["run"]:
        cred = os.environ.get("CREDENTIALS_DIRECTORY")
        if not cred:
            raise SystemExit("run under systemd with LoadCredential=telegram-token")
        user, chat = load_owner()
        for d in ("inbox", "outbox", "tmp"):
            (SPOOL / d).mkdir(exist_ok=True)
        gw = Gateway(Telegram(read_token(Path(cred) / "telegram-token")), user, chat)
        threading.Thread(target=gw.outbox_forever, daemon=True).start()
        gw.poll_forever()
        return 0
    if argv[:1] == ["discover"] and len(argv) == 2:
        tg = Telegram(read_token(Path(argv[1])))
        for up in tg.call("getUpdates", {"timeout": 0}):
            msg = up.get("message") or {}
            frm, chat = msg.get("from") or {}, msg.get("chat") or {}
            print(f"user_id={frm.get('id')} chat_id={chat.get('id')} chat_type={chat.get('type')} name={frm.get('first_name')!r}")
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
