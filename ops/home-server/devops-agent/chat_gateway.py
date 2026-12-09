#!/usr/bin/python3
"""Telegram gateway for Marvin and the curator (runs as the unprivileged user home-server-devops-chat).

  chat_gateway.py run                 long-running service (systemd)
  chat_gateway.py discover TOKENFILE  print the bot's name and the user IDs that have messaged it, for chat.json

Each agent is its own Telegram bot, so the owner has one long-lived private chat per agent
("Marvin", "Curator"). This process holds the bot tokens and nothing else: no sudo, no docker, no
Claude credential. It only makes outbound HTTPS calls to api.telegram.org (long polling; no
webhook, no listening port), accepts messages and button taps only from the owner's private chat,
and never runs commands itself. Requests go to the root handler (chat_root.py) through the inbox
spool, tagged with the agent whose chat they came from; replies and notifications come back
through the outbox spool, each tagged with the bot that should send it.

Cards are built as Block Kit-style dicts by cards.py (one format for all senders); this gateway
renders them to Telegram HTML plus an inline keyboard. Every piece of text is HTML-escaped first,
so model or log text can never become markup, and links survive only to our own approval host.
"""
import html
import http.client
import json
import os
import re
import secrets
import sys
import threading
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

SPOOL = Path(os.environ.get("CHAT_SPOOL", "/var/spool/home-server-devops-chat"))
STATE = Path(os.environ.get("CHAT_STATE", "/var/lib/home-server-devops-chat"))
CONFIG = Path(os.environ.get("CHAT_CONFIG", "/etc/home-server-devops/chat.json"))
API = "https://api.telegram.org"

AGENTS = ("marvin", "curator")
LONG_POLL = 50                 # seconds getUpdates waits for news
TYPING_FOR = 120               # show "typing..." for at most this long while an agent works on a message
TYPING_EVERY = 4               # Telegram shows a chat action for about 5 seconds
ACK = "👀"                     # reaction on an owner message the moment it reaches an agent
MAX_MESSAGE_AGE = 600          # ignore owner messages older than 10 minutes (e.g. sent while down)
INBOUND_PER_MINUTE = 20
OUTBOX_MAX_AGE = 24 * 3600     # drop undeliverable notifications after a day
MAX_TEXT = 4096                # Telegram's limit for one message
MAP_KEEP = 500
OUTBOX_NAME = re.compile(r"^[0-9]{10,}-[0-9a-f]{8}\.json$")
MEDIA_NAME = re.compile(r"^[0-9]{10,}-[0-9a-f]{8}\.(png|jpg|pdf|csv|txt|md|html|json|log)$")
NOTIF_ID = re.compile(r"^[0-9a-f]{4}$")
MSG_ID = re.compile(r"^[0-9]{1,12}$")
MSG_REF = re.compile(r"^(marvin|curator):[0-9]{1,12}$")
TOKEN = re.compile(r"^[0-9]{6,12}:[A-Za-z0-9_-]{30,50}$")
MD_LINK = re.compile(r"\[([^\]]{0,200})\]\((https?://[^)\s]{1,500})\)")
# Buttons: action_id -> inbox command. Values are re-validated here and again by the root handler.
ACTIONS = {"details": "details", "stop": "stop", "deny": "deny", "pause": "pause", "resume": "resume",
           "revoke": "revoke", "status": "status", "home": "home", "snooze": "snooze", "snooze_morning": "snooze",
           "unsnooze": "unsnooze", "feedback_up": "feedback", "feedback_down": "feedback"}
NOTE_ACTION = re.compile(r"^(keep|discard|forget)_note_([0-9]{1,9})$")
CURATOR_ACTION = re.compile(r"^cur_(delete|keep|request|skip|revert|approve|decline|forget)_([0-9]{1,9})$")
CALLBACK = re.compile(r"^(\??)([a-z_0-9]{1,40})(?:\|([a-z0-9:]{1,20}))?$")  # "?" = ask to confirm first
DETAIL_WORDS = {"details", "detail", "logs", "log", "more"}
SIMPLE = {"status", "stop", "pause", "resume", "forget", "deny", "revoke", "unsnooze", "home", "notebook", "memory", "enrolfaceid"}
SNOOZE_ARG = re.compile(r"^(?:([1-9]|1[0-2])h|morning|tomorrow)$")
FEEDBACK = re.compile(r"^(up|down):[0-9a-f]{4}$")
TOASTS = {"feedback_up": "Thanks! Noted 👍", "feedback_down": "Thanks for telling me. I'll take that into account 👎"}

# A message must be exactly the command (a leading "/" is fine), so free text such as
# "stop restarting immich" is never mistaken for "stop".
HELP = ("Hi, I'm Marvin, the engineer who runs your server. This chat is our one long conversation: anything you write comes "
        "to me, and I keep a notebook of what I learn and do. Swipe to reply to one of my notifications to ask about that incident.\n\n"
        "Commands (answered straight away, no AI involved):\n"
        "/status  short server status\n"
        "/home  the dashboard (pinned at the top)\n"
        "/notebook  what I keep in my notebook (my long-term memory)\n"
        "/enrolfaceid  set up Face ID in Telegram for approving root (once per phone)\n"
        "/details [id]  full report for a notification (or reply 'details' to it)\n"
        "/stop  kill a running agent session\n"
        "/pause  kill switch: stage 1, alert dispatch off, queued events cancelled\n"
        "/resume  alert dispatch back on (stage stays as is)\n"
        "/forget  clear all owner notes I keep\n"
        "/snooze [2h|morning]  only problems and root requests for a while (default 1h); /unsnooze to undo\n"
        "approve 123456  approve the pending root request with your authenticator code\n"
        "/deny  refuse the pending root request\n"
        "/revoke  end root access now and stop running root commands\n"
        "/help  this list")
CURATOR_HELP = ("Hi, I'm Kino, the house curator. I programme the Jellyfin shelves every night and post what I changed here.\n\n"
                "Talk to me like a friend at the video shop: \"something light for tonight\", \"what did Ron ask for?\", "
                "\"more film noir on the shelves\". I'll answer, suggest titles you can open straight in Jellyfin, and "
                "rework the programme when you ask for changes.\n\n"
                "/pick  a film for tonight\n"
                "/requests  what the household asked for, and where each one is\n"
                "/new  what arrived lately\n"
                "/memory  what I remember about everyone, with Forget buttons\n"
                "/help  this list\n\n"
                "Household requests show up here as cards; the ones that wait for you have Approve and Decline.")
# Profile texts: description (the empty chat's "What can this bot do?", up to 512) and short (the profile's About, 120).
PROFILES = {
    "marvin": ("Hi, I'm Marvin, the engineer who runs your home server. I keep watch around the clock, fix what I can, "
               "ask you once (with Face ID) when a job needs root, and tell you here when it's done. Write to me any time; "
               "/status gives a quick check and /help lists the rest.",
               "The engineer who runs your home server: keeps watch, fixes things, asks before anything risky."),
    "curator": ("Hi, I'm Kino, the house curator of your Jellyfin library. Every night I programme the shelves, the covers "
                "and everyone's picks. Ask me for something to watch, what the household requested, or what to change; "
                "/pick, /requests and /new are one tap away.",
                "House curator of your Jellyfin library: picks, requests and the shelves, every night."),
}
COMMANDS = {
    "marvin": [("status", "short server status"), ("home", "dashboard"), ("memory", "what I remember"), ("notebook", "my engineering notebook"),
               ("details", "last notification in full"),
               ("snooze", "only problems for 1h"), ("unsnooze", "back to normal"), ("stop", "kill the running session"),
               ("pause", "kill switch"), ("resume", "alerts back on"), ("deny", "refuse the root request"),
               ("revoke", "end root access now"), ("enrolfaceid", "set up Face ID for root approvals"),
               ("forget", "clear owner notes"), ("help", "what I can do")],
    "curator": [("pick", "a film for tonight"), ("requests", "what the household asked for"), ("new", "what arrived lately"),
                ("memory", "what I remember"), ("help", "what I can do")],
}


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def interpret(text: str, reply_notif: str | None, agent: str = "marvin") -> tuple[str, str, str]:
    """Map an owner message to ("inbox", cmd, arg) for the root handler or ("reply", text, "")."""
    words = text.strip().lower().split()
    if words and words[0].startswith("/"):
        words[0] = words[0].split("@", 1)[0]  # /status@marvin_home_bot
    head = words[0].lstrip("/!") if words else ""
    if agent == "curator":
        if not words or (len(words) == 1 and head in ("help", "start", "commands")):
            return ("reply", CURATOR_HELP, "")
        if len(words) == 1 and head in ("requests", "new", "memory"):
            return ("inbox", f"kino_{head}", "")
        if len(words) == 1 and head == "pick":
            return ("inbox", "message", "Pick something for me to watch tonight.")
        return ("inbox", "message", text.strip()[:2000])
    if not words:
        return ("reply", HELP, "")
    if len(words) == 1 and head in SIMPLE:
        return ("inbox", head, "")
    if len(words) == 1 and head == "dashboard":
        return ("inbox", "home", "")
    if head == "snooze" and len(words) <= 2:
        arg = words[1] if len(words) == 2 else "1h"
        if SNOOZE_ARG.fullmatch(arg):
            return ("inbox", "snooze", "morning" if arg == "tomorrow" else arg)
        return ("reply", "Snooze for 1h to 12h, or until morning: snooze 2h, snooze morning.", "")
    if head == "approve" and len(words) <= 2:
        if len(words) == 2 and re.fullmatch(r"[0-9]{6}", words[1]):
            return ("inbox", "approve", words[1])
        return ("reply", "Send approve followed by the 6-digit code from your authenticator app, or use the Face ID link.", "")
    if head in DETAIL_WORDS and len(words) <= 2:
        nid = words[1].lstrip("#") if len(words) == 2 else (reply_notif or "")
        if nid and not NOTIF_ID.fullmatch(nid):
            return ("reply", "Notification IDs look like a7f3.", "")
        return ("inbox", "details", nid)
    if len(words) == 1 and head in ("help", "commands", "start"):
        return ("reply", HELP, "")
    return ("inbox", "message", text.strip()[:2000])


def owner_text(msg: dict, owner: int, now: float) -> str | None:
    """Text of a fresh plain message the owner typed in their private chat with the bot, else None."""
    sender, chat = msg.get("from") or {}, msg.get("chat") or {}
    if sender.get("id") != owner or sender.get("is_bot") or chat.get("type") != "private" or chat.get("id") != owner:
        return None
    date = msg.get("date")
    if not isinstance(date, int) or now - date > MAX_MESSAGE_AGE:
        return None
    text = msg.get("text")
    if not isinstance(text, str) or not text.strip() or len(text) > 2000:
        return None
    return text


# ---------- rendering cards to Telegram HTML ----------

def esc(text: str) -> str:
    return html.escape(str(text or ""), quote=False)


def _outside_code(text: str, fn) -> str:
    """Apply fn to the parts of already-escaped text that are not <pre>/<code> spans."""
    parts = re.split(r"(<pre>.*?</pre>|<code>.*?</code>)", text, flags=re.S)
    return "".join(p if p.startswith(("<pre>", "<code>")) else fn(p) for p in parts)


def mrkdwn(text: str) -> str:
    """Slack-style mrkdwn written by cards.py (*bold*, _italic_, `code`, ```pre```) -> Telegram HTML."""
    t = esc(text)
    t = re.sub(r"```(.*?)```", lambda m: f"<pre>{m.group(1).strip(chr(10))}</pre>", t, flags=re.S)
    t = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", t)

    def inline(s: str) -> str:
        s = re.sub(r"(?<![\w*])\*([^*\n]+)\*(?![\w*])", r"<b>\1</b>", s)
        return re.sub(r"(?<![\w])_([^_\n]+)_(?![\w])", r"<i>\1</i>", s)
    return _outside_code(t, inline)


def markdown(text: str, allowed_host: str | None) -> str:
    """Model output (CommonMark-ish) -> Telegram HTML. Links only to our own host stay links."""
    t = esc(text)
    t = re.sub(r"```[a-z]*\n?(.*?)```", lambda m: f"<pre>{m.group(1).rstrip(chr(10))}</pre>", t, flags=re.S)
    t = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", t)

    def inline(s: str) -> str:
        def link(m):
            label, url = m.group(1), html.unescape(m.group(2))
            if allowed_host and url.startswith(f"https://{allowed_host}/"):
                return f'<a href="{html.escape(url)}">{label}</a>'
            return f"{label} ({m.group(2)})"
        s = MD_LINK.sub(link, s)
        s = re.sub(r"^#{1,6} +(.+)$", r"<b>\1</b>", s, flags=re.M)
        s = re.sub(r"\*\*([^*\n]+)\*\*", r"<b>\1</b>", s)
        s = re.sub(r"(?<![\w*])\*([^*\n]+)\*(?![\w*])", r"<i>\1</i>", s)
        return re.sub(r"^[ \t]*[-*] +", "• ", s, flags=re.M)
    return _outside_code(t, inline)


def plain_of(html_text: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", html_text))


class Rendered:
    def __init__(self):
        self.lines: list[str] = []
        self.rows: list[list[dict]] = []
        self.confirms: dict[str, str] = {}


def text_of(obj) -> str:
    if not isinstance(obj, dict) or not isinstance(obj.get("text"), str):
        return ""
    return mrkdwn(obj["text"]) if obj.get("type") == "mrkdwn" else esc(obj["text"])


def button(b: dict, out: Rendered) -> dict | None:
    label = (b.get("text") or {}).get("text") or "?"
    url = b.get("url")
    if isinstance(b.get("web_app"), str):  # a Mini App inside Telegram (private chats only, https only)
        return {"text": label[:64], "web_app": {"url": b["web_app"]}} if b["web_app"].startswith("https://") else None
    if isinstance(url, str):
        return {"text": label[:64], "url": url} if url.startswith("https://") else None
    action = str(b.get("action_id") or "")
    value = str(b.get("value") or "")
    data = f"{action}|{value}" if value else action
    if not CALLBACK.fullmatch(data):
        return None
    if isinstance(b.get("confirm"), dict):  # Telegram has no confirm dialog: the tap asks first
        c = b["confirm"]
        out.confirms[data] = plain_of(text_of(c.get("text")) or "Are you sure?")[:500] + "|" + \
            ((c.get("confirm") or {}).get("text") or "Yes")[:30]
        data = "?" + data
    return {"text": label[:64], "callback_data": data}


def render(blocks: list | None, fallback: str, allowed_host: str | None) -> Rendered:
    out = Rendered()
    if not blocks:
        out.lines.append(esc(fallback))
        return out
    for b in blocks[:50]:
        kind = b.get("type")
        if kind == "header":
            out.lines.append(f"<b>{esc((b.get('text') or {}).get('text'))}</b>")
        elif kind == "section":
            parts = [text_of(b.get("text"))] + [text_of(f) for f in b.get("fields") or []]
            out.lines.append("\n".join(p for p in parts if p))
            acc = b.get("accessory")
            if isinstance(acc, dict) and acc.get("type") == "button":
                btn = button(acc, out)
                if btn:
                    out.rows.append([btn])
        elif kind == "markdown":
            out.lines.append(markdown(b.get("text") or "", allowed_host))
        elif kind == "context":
            parts = [plain_of(text_of(e)) for e in b.get("elements") or []]
            joined = " · ".join(p for p in parts if p.strip())
            if joined.strip(" ·"):
                out.lines.append(f"<i>{esc(joined)}</i>")
        elif kind == "actions":
            row = [x for x in (button(e, out) for e in b.get("elements") or [] if e.get("type") == "button") if x]
            words = [x for x in row if len(x["text"]) > 2]
            for i in range(0, len(words), 3):
                out.rows.append(words[i:i + 3])
            if len(words) < len(row):  # emoji-only buttons (👍 👎) share a row of their own
                out.rows.append([x for x in row if len(x["text"]) <= 2])
    return out


def body(r: Rendered) -> tuple[str, str | None]:
    """(text, parse_mode). HTML if it fits; else plain text, trimmed (cutting HTML could break a tag)."""
    text = "\n\n".join(line for line in r.lines if line.strip()) or " "
    if len(text) <= MAX_TEXT:
        return text, "HTML"
    flat = plain_of(text)
    return (flat[:MAX_TEXT - 2] + " …") if len(flat) > MAX_TEXT else flat, None


# ---------- Telegram API ----------

class RateLimit:
    def __init__(self, per_minute: int):
        self.per_minute, self.times = per_minute, []

    def allow(self, now: float) -> bool:
        self.times = [t for t in self.times if now - t < 60]
        if len(self.times) >= self.per_minute:
            return False
        self.times.append(now)
        return True


class TelegramError(RuntimeError):
    def __init__(self, method: str, desc: str):
        super().__init__(f"telegram {method}: {desc[:120]}")
        self.desc = desc


class _Transient(Exception):
    """A failure worth retrying. sent: the request may have reached Telegram."""
    def __init__(self, desc: str, sent: bool):
        super().__init__(desc)
        self.desc, self.sent = desc, sent


RETRY_WAITS = (2, 5)


class Telegram:
    def __init__(self, token: str):
        if not TOKEN.fullmatch(token):
            raise SystemExit("telegram bot token must look like 123456789:AA... (from @BotFather)")
        self._base = f"{API}/bot{token}"

        class NoRedirect(HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        self._opener = build_opener(NoRedirect)

    def call(self, method: str, http_timeout: float = 20, **params):
        """One Bot API call. A dropped connection or a Telegram 5xx is retried twice (2 s, 5 s apart), except for
        getUpdates (its poll loop backs off) and, past the connect stage, sendMessage (it may have gone through)."""
        for wait in (*RETRY_WAITS, None):
            try:
                return self._call_once(method, http_timeout, params)
            except _Transient as exc:
                if wait is None or method == "getUpdates" or (exc.sent and method == "sendMessage"):
                    raise TelegramError(method, exc.desc) from None
                time.sleep(wait)

    def _call_once(self, method: str, http_timeout: float, params: dict):
        req = Request(f"{self._base}/{method}", data=json.dumps(params).encode(), headers={"Content-Type": "application/json"})
        try:
            with self._opener.open(req, timeout=http_timeout) as resp:
                data = json.loads(resp.read(4_000_000))
        except HTTPError as exc:  # never include the URL: it contains the token
            if exc.code >= 500:
                raise _Transient(f"HTTP {exc.code}", sent=True) from None
            try:
                data = json.loads(exc.read(100_000))
            except Exception:
                raise TelegramError(method, f"HTTP {exc.code}") from None
        except URLError as exc:  # could not connect: nothing reached Telegram
            raise _Transient(type(exc).__name__, sent=False) from None
        except (OSError, http.client.HTTPException) as exc:  # timeout or reset mid-request
            raise _Transient(type(exc).__name__, sent=True) from None
        except Exception as exc:
            raise TelegramError(method, type(exc).__name__) from None
        if not data.get("ok"):
            retry = (data.get("parameters") or {}).get("retry_after")
            if isinstance(retry, int):
                time.sleep(min(retry, 120))
            raise TelegramError(method, str(data.get("description") or data.get("error_code")))
        return data.get("result")

    def upload(self, method: str, field: str, filename: str, content: bytes, http_timeout: float = 60, **params):
        """sendPhoto / sendDocument: multipart upload of one file (Telegram can't fetch from our private server)."""
        boundary = "----hsd" + os.urandom(12).hex()
        parts = []
        for k, v in params.items():
            value = json.dumps(v) if isinstance(v, (dict, list)) else str(v)
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{value}\r\n'.encode())
        safe = re.sub(r'[^A-Za-z0-9._-]', "_", filename)[:80]
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"; filename="{safe}"\r\n'
                     f"Content-Type: application/octet-stream\r\n\r\n".encode() + content + b"\r\n")
        body = b"".join(parts) + f"--{boundary}--\r\n".encode()
        req = Request(f"{self._base}/{method}", data=body, headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        try:
            with self._opener.open(req, timeout=http_timeout) as resp:
                data = json.loads(resp.read(1_000_000))
        except HTTPError as exc:  # never include the URL: it contains the token
            try:
                data = json.loads(exc.read(100_000))
            except Exception:
                raise TelegramError(method, f"HTTP {exc.code}") from None
        except Exception as exc:
            raise TelegramError(method, type(exc).__name__) from None
        if not data.get("ok"):
            raise TelegramError(method, str(data.get("description") or data.get("error_code")))
        return data.get("result")


def write_inbox(cmd: str, arg: str, thread: str | None, notif: str | None = None, agent: str = "marvin") -> None:
    name = f"{time.time_ns()}-{secrets.token_hex(4)}.json"  # ns: strict send order
    tmp = SPOOL / "tmp" / name
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump({"v": 3, "cmd": cmd, "arg": arg, "thread": thread, "notif": notif, "agent": agent, "ts": int(time.time())}, fh)
    os.replace(tmp, SPOOL / "inbox" / name)  # same filesystem: the root handler never sees a partial file


class Gateway:
    def __init__(self, bots: dict[str, Telegram], owner: int, allowed_host: str | None = None):
        self.bots, self.owner, self.allowed_host = bots, owner, allowed_host
        self.lock = threading.Lock()
        self.msg_map = self._load("msg_map.json", {})      # "agent:message_id" -> notification id
        self.key_map = self._load("key_map.json", {})      # message key -> "agent:message_id", for edits in place
        self.confirms = self._load("confirms.json", {})    # callback data -> "question|confirm label"
        self.offsets = self._load("offsets.json", {})      # agent -> next update_id
        for table, name, ref in ((self.msg_map, "msg_map.json", lambda k, v: k), (self.key_map, "key_map.json", lambda k, v: v)):
            stale = [k for k, v in table.items() if not MSG_REF.fullmatch(str(ref(k, v)))]  # Slack-era entries
            for k in stale:
                table.pop(k)
            if stale:
                self._save(name, table)
        self.prompts: list[str] = []                       # "agent:message_id" of open "Are you sure?" questions
        self.typing: dict[str, float] = {}                 # agent -> show "typing..." until this time
        self.rate = RateLimit(INBOUND_PER_MINUTE)

    def bot(self, agent: str) -> tuple[str, Telegram]:
        """The bot for an agent; the curator falls back to Marvin's bot if it has none."""
        agent = agent if agent in self.bots else "marvin"
        return agent, self.bots[agent]

    def _load(self, name: str, default):
        try:
            return json.loads((STATE / name).read_text())
        except (OSError, ValueError):
            return default

    def _save(self, name: str, data) -> None:
        tmp = STATE / f".{name}.tmp"
        tmp.write_text(json.dumps(data))
        tmp.replace(STATE / name)

    def _remember(self, table: dict, name: str, key: str, value: str) -> None:
        with self.lock:
            table[key] = value
            while len(table) > MAP_KEEP:
                table.pop(next(iter(table)))
            self._save(name, table)

    # ---------- sending ----------

    def send(self, agent: str, text: str, thread: str | None = None, notif: str | None = None, blocks: list | None = None,
             key: str | None = None, update_key: str | None = None, silent: bool = False) -> int | None:
        agent, bot = self.bot(agent)
        r = render(blocks, text, self.allowed_host)
        for data, question in r.confirms.items():
            self._remember(self.confirms, "confirms.json", data, question)
        content, mode = body(r)
        markup = {"inline_keyboard": r.rows}
        with self.lock:
            target = self.key_map.get(update_key) if update_key else None
        if target and target.startswith(f"{agent}:"):
            mid = int(target.split(":", 1)[1])
            try:
                self._edit(bot, mid, content, mode, markup)
                if notif:  # a progress card that became a notification: replies to it continue that session
                    self._remember(self.msg_map, "msg_map.json", target, notif)
                return mid
            except TelegramError as exc:
                log(f"edit failed ({exc}); sending a new message instead")
        with self.lock:
            self.typing.pop(agent, None)  # the agent has spoken: "typing..." ends
        params = {"chat_id": self.owner, "text": content, "link_preview_options": {"is_disabled": True},
                  "disable_notification": bool(silent), "reply_markup": markup}
        if mode:
            params["parse_mode"] = mode
        if thread and MSG_ID.fullmatch(str(thread)):
            params["reply_parameters"] = {"message_id": int(thread), "allow_sending_without_reply": True}
        try:
            res = bot.call("sendMessage", **params)
        except TelegramError as exc:
            if not mode or ("parse" not in exc.desc.lower() and "entit" not in exc.desc.lower()):
                raise
            params.pop("parse_mode")  # markup Telegram would not take: send the words plainly
            params["text"] = plain_of(content)[:MAX_TEXT]
            res = bot.call("sendMessage", **params)
        mid = (res or {}).get("message_id")
        if isinstance(mid, int):
            if key:
                self._remember(self.key_map, "key_map.json", key, f"{agent}:{mid}")
            if notif:
                self._remember(self.msg_map, "msg_map.json", f"{agent}:{mid}", notif)
        return mid if isinstance(mid, int) else None

    def _edit(self, bot: Telegram, mid: int, content: str, mode: str | None, markup: dict) -> None:
        params = {"chat_id": self.owner, "message_id": mid, "text": content, "link_preview_options": {"is_disabled": True},
                  "reply_markup": markup, **({"parse_mode": mode} if mode else {})}
        try:
            bot.call("editMessageText", **params)
        except TelegramError as exc:
            if "not modified" not in exc.desc:
                raise

    def publish_home(self, view: dict, fresh: bool = False) -> None:
        """Marvin's dashboard: one message pinned at the top of his chat, edited in place after runs.
        fresh (the owner asked with /home): post it anew at the bottom, pin it, and delete the old one."""
        agent, bot = self.bot("marvin")
        r = render(view.get("blocks"), "Dashboard", self.allowed_host)
        content, mode = body(r)
        with self.lock:
            target = self.key_map.get("home")
        old = int(target.split(":", 1)[1]) if target and target.startswith("marvin:") else None
        if old and not fresh:
            try:
                self._edit(bot, old, content, mode, {"inline_keyboard": r.rows})
                return
            except TelegramError as exc:
                log(f"dashboard edit failed ({exc}); posting a new one")
        mid = self.send(agent, "Dashboard", blocks=view.get("blocks"), key="home", silent=True)
        pinned = False
        if mid:
            try:
                bot.call("pinChatMessage", chat_id=self.owner, message_id=mid, disable_notification=True)
                pinned = True
            except TelegramError as exc:
                log(f"dashboard not pinned: {exc}")
        if pinned and old and old != mid:  # never drop the pinned one before its successor is pinned
            try:
                bot.call("deleteMessage", chat_id=self.owner, message_id=old)
            except TelegramError:  # too old to delete (48 h): at least take it off the pin list
                try:
                    bot.call("unpinChatMessage", chat_id=self.owner, message_id=old)
                except TelegramError as exc:
                    log(f"old dashboard left pinned: {exc}")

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
            agent = self.bot(item.get("agent") if item.get("agent") in AGENTS else "marvin")[0]
            if item.get("type") == "home":  # disposable: a newer one follows; never block messages behind it
                try:
                    if isinstance(item.get("view"), dict):
                        self.publish_home(item["view"], fresh=item.get("fresh") is True)
                except Exception as exc:
                    log(f"dashboard not updated: {exc}")
                path.unlink(missing_ok=True)
                continue
            if item.get("type") in ("photo", "document"):
                self.send_media(agent, item)  # raises -> retry
                path.unlink(missing_ok=True)
                continue
            notif = item.get("notif") if isinstance(item.get("notif"), str) and NOTIF_ID.fullmatch(item["notif"]) else None
            thread = str(item["thread"]) if isinstance(item.get("thread"), (str, int)) and MSG_ID.fullmatch(str(item["thread"])) else None
            reply_to = item.get("reply_to_notif")
            if thread is None and isinstance(reply_to, str) and NOTIF_ID.fullmatch(reply_to):
                with self.lock:  # answer as a reply to an earlier notification (follow-ups)
                    found = next((k for k, n in reversed(self.msg_map.items()) if n == reply_to and k.startswith(f"{agent}:")), None)
                thread = found.split(":", 1)[1] if found else None
            blocks = item.get("blocks") if isinstance(item.get("blocks"), list) else None
            key = item.get("key") if isinstance(item.get("key"), str) else None
            update_key = item.get("update_key") if isinstance(item.get("update_key"), str) else None
            silent = bool(item.get("silent")) or item.get("type") == "ephemeral"
            self.send(agent, str(item.get("text", "")), thread=thread, notif=notif, blocks=blocks, key=key,
                      update_key=update_key, silent=silent)  # raises -> retry
            path.unlink(missing_ok=True)

    def send_media(self, agent: str, item: dict) -> None:
        """A chart or file an agent made: the root side put it in spool/media; send it, then delete it."""
        name = str(item.get("media") or "")
        file = SPOOL / "media" / name
        if not MEDIA_NAME.fullmatch(name) or file.is_symlink() or not file.is_file():
            log(f"{agent}: media item without a valid file dropped")
            return
        content = file.read_bytes()
        caption = str(item.get("text") or "")[:1000]
        _, bot = self.bot(agent)
        with self.lock:
            self.typing.pop(agent, None)
        if item["type"] == "photo":
            bot.upload("sendPhoto", "photo", name, content, chat_id=self.owner, caption=caption)
        else:
            filename = str(item.get("filename") or name)
            bot.upload("sendDocument", "document", filename, content, chat_id=self.owner, caption=caption)
        file.unlink(missing_ok=True)

    # ---------- receiving ----------

    def handle_text(self, agent: str, msg: dict, now: float) -> None:
        text = owner_text(msg, self.owner, now)
        if text is None:
            return
        if not self.rate.allow(now):
            log("inbound rate limit hit; message dropped")
            return
        replied = (msg.get("reply_to_message") or {}).get("message_id")
        with self.lock:
            reply_notif = self.msg_map.get(f"{agent}:{replied}") if isinstance(replied, int) else None
        # Only a swipe-reply makes a "thread": the answer then quotes the owner's message.
        thread = str(msg["message_id"]) if isinstance(replied, int) and isinstance(msg.get("message_id"), int) else None
        kind, a, b = interpret(text, reply_notif, agent)
        if kind == "inbox":
            write_inbox(a, b, thread, reply_notif, agent)
            if a == "message":  # an agent will think about it: say so at once, and keep "typing..." up until it answers
                self.acknowledge(agent, msg.get("message_id"))
            self.start_typing(agent, now)
        else:
            self.send(agent, a, thread=thread, silent=True)

    def acknowledge(self, agent: str, mid) -> None:
        if not isinstance(mid, int):
            return
        _, bot = self.bot(agent)
        try:
            bot.call("setMessageReaction", chat_id=self.owner, message_id=mid, reaction=[{"type": "emoji", "emoji": ACK}])
        except TelegramError as exc:
            log(f"{agent}: reaction not set: {exc}")

    def start_typing(self, agent: str, now: float | None = None) -> None:
        agent = self.bot(agent)[0]
        with self.lock:
            self.typing[agent] = (now or time.time()) + TYPING_FOR
        self.typing_tick(now)

    def typing_tick(self, now: float | None = None) -> None:
        """Send "typing..." to every chat whose agent is still working on the owner's message."""
        now = now or time.time()
        with self.lock:
            due = [a for a, until in self.typing.items() if until > now]
            for a in [a for a, until in self.typing.items() if until <= now]:
                del self.typing[a]
        for agent in due:
            try:
                self.bots[agent].call("sendChatAction", chat_id=self.owner, action="typing")
            except TelegramError as exc:
                log(f"{agent}: typing not shown: {exc}")

    def typing_forever(self) -> None:
        while True:
            time.sleep(TYPING_EVERY)
            try:
                self.typing_tick()
            except Exception as exc:
                log(f"typing loop: {exc}")

    def handle_callback(self, agent: str, cq: dict) -> None:
        if (cq.get("from") or {}).get("id") != self.owner:
            log("dropped a button tap from someone other than the owner")
            return
        _, bot = self.bot(agent)
        msg = cq.get("message") or {}
        mid = msg.get("message_id") if (msg.get("chat") or {}).get("id") == self.owner else None
        m = CALLBACK.fullmatch(str(cq.get("data") or ""))
        toast = "Got it"
        try:
            if not m or not isinstance(mid, int):
                toast = "That button no longer works."
            elif m.group(1):  # first tap on a destructive button: ask
                data = m.group(0)[1:]
                with self.lock:
                    question, _, yes = self.confirms.get(data, "Are you sure?|Yes").rpartition("|")
                prompt = self.send(agent, question or "Are you sure?", thread=str(mid), silent=True,
                          blocks=[{"type": "section", "text": {"type": "plain_text", "text": question or "Are you sure?"}},
                                  {"type": "actions", "elements": [
                                      {"type": "button", "text": {"type": "plain_text", "text": yes or "Yes"}, "action_id": m.group(2),
                                       **({"value": m.group(3)} if m.group(3) else {})},
                                      {"type": "button", "text": {"type": "plain_text", "text": "Cancel"}, "action_id": "cancel"}]}])
                if prompt:
                    with self.lock:
                        self.prompts = (self.prompts + [f"{agent}:{prompt}"])[-50:]
                toast = ""
            elif m.group(2) == "cancel":
                self._clear_keyboard(bot, mid, "Cancelled.")
                toast = "Cancelled"
            else:
                with self.lock:
                    notif = self.msg_map.get(f"{agent}:{mid}")
                    confirmed = f"{agent}:{mid}" in self.prompts
                if self.dispatch(agent, m.group(2), m.group(3) or "", str(mid), notif):
                    toast = TOASTS.get(m.group(2), toast)
                else:
                    toast = "That button no longer works."
                if confirmed:  # the "Are you sure?" message has done its job
                    self._clear_keyboard(bot, mid, None)
        finally:
            try:
                bot.call("answerCallbackQuery", callback_query_id=str(cq.get("id") or ""), text=toast)
            except TelegramError as exc:
                log(f"callback not answered: {exc}")

    def _clear_keyboard(self, bot: Telegram, mid: int, text: str | None) -> None:
        try:
            if text:
                bot.call("editMessageText", chat_id=self.owner, message_id=mid, text=text)
            else:
                bot.call("editMessageReplyMarkup", chat_id=self.owner, message_id=mid, reply_markup={"inline_keyboard": []})
        except TelegramError as exc:
            log(f"keyboard not cleared: {exc}")

    def dispatch(self, agent: str, action: str, value: str, thread: str | None, notif: str | None) -> bool:
        """A button tap -> one validated inbox command (the root handler validates again). False if none."""
        note = NOTE_ACTION.fullmatch(action)
        if note:
            write_inbox(f"{note.group(1)}_note", note.group(2), thread, notif, agent)
            return True
        cur = CURATOR_ACTION.fullmatch(action)
        if cur:
            write_inbox("curator", f"{cur.group(1)}:{cur.group(2)}", thread, notif, agent)
            return True
        cmd = ACTIONS.get(action)
        if cmd is None:
            return False
        if cmd == "details":
            arg = value if NOTIF_ID.fullmatch(value) else ""
        elif cmd == "snooze":
            arg = value if SNOOZE_ARG.fullmatch(value) and value != "tomorrow" else "1h"
        elif cmd == "feedback":
            if not FEEDBACK.fullmatch(value):
                return False
            arg = value
        else:
            arg = ""
        write_inbox(cmd, arg, thread, notif, agent)
        return True

    def on_update(self, agent: str, upd: dict, now: float) -> None:
        if isinstance(upd.get("message"), dict):
            self.handle_text(agent, upd["message"], now)
        elif isinstance(upd.get("callback_query"), dict):
            self.handle_callback(agent, upd["callback_query"])

    def poll_once(self, agent: str, timeout: int = LONG_POLL) -> None:
        bot = self.bots[agent]
        offset = self.offsets.get(agent)
        params = {"timeout": timeout, "allowed_updates": ["message", "callback_query"]}
        if isinstance(offset, int):
            params["offset"] = offset
        updates = bot.call("getUpdates", http_timeout=timeout + 20, **params) or []
        for upd in updates:
            uid = upd.get("update_id")
            if not isinstance(uid, int):
                continue
            with self.lock:
                self.offsets[agent] = uid + 1  # acknowledged before handling: a bad update can never loop
                self._save("offsets.json", self.offsets)
            try:
                self.on_update(agent, upd, time.time())
            except Exception as exc:
                log(f"{agent}: handling update failed: {type(exc).__name__}: {str(exc)[:120]}")
        (STATE / "heartbeat").touch()

    def poll_forever(self, agent: str) -> None:
        backoff = 2
        while True:
            try:
                self.poll_once(agent)
                backoff = 2
            except Exception as exc:
                log(f"{agent}: poll failed: {exc}")
                time.sleep(backoff)
                backoff = min(backoff * 2, 300)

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

    def set_commands(self) -> None:
        """Each bot's command menu and profile texts, set on every start so they follow the code."""
        for agent, bot in self.bots.items():
            calls = [("setMyCommands", {"commands": [{"command": c, "description": d} for c, d in COMMANDS[agent]]})]
            if agent in PROFILES:
                desc, short = PROFILES[agent]
                calls += [("setMyDescription", {"description": desc}), ("setMyShortDescription", {"short_description": short})]
            for method, params in calls:
                try:
                    bot.call(method, **params)
                except TelegramError as exc:
                    log(f"{agent}: {method} failed: {exc}")


def load_config() -> tuple[int, str | None]:
    cfg = json.loads(CONFIG.read_text())
    owner = cfg.get("owner_user_id")
    if not (isinstance(owner, int) and 0 < owner < 10 ** 13):
        raise SystemExit('chat.json needs {"owner_user_id": <your numeric Telegram user ID>} (see `chat_gateway.py discover`)')
    host = cfg.get("link_host")
    return owner, host if isinstance(host, str) and re.fullmatch(r"[a-z0-9.:-]{3,200}", host) else None


def read_token(path: Path) -> str:
    try:
        return "".join(path.read_text().split())
    except FileNotFoundError:
        return ""


def main(argv: list[str]) -> int:
    if argv[:1] == ["run"]:
        cred = os.environ.get("CREDENTIALS_DIRECTORY")
        if not cred:
            raise SystemExit("run under systemd with LoadCredential=telegram-marvin-token")
        owner, host = load_config()
        for d in ("inbox", "outbox", "tmp"):
            (SPOOL / d).mkdir(exist_ok=True)
        bots = {}
        for agent in AGENTS:
            token = read_token(Path(cred) / f"telegram-{agent}-token")
            if token:
                bots[agent] = Telegram(token)
        if "marvin" not in bots:
            raise SystemExit("telegram-marvin-token is empty")
        gw = Gateway(bots, owner, host)
        gw.set_commands()
        threading.Thread(target=gw.outbox_forever, daemon=True).start()
        threading.Thread(target=gw.typing_forever, daemon=True).start()
        for agent in list(bots)[1:]:
            threading.Thread(target=gw.poll_forever, args=(agent,), daemon=True).start()
        gw.poll_forever(next(iter(bots)))
        return 0
    if argv[:1] == ["discover"] and len(argv) == 2:
        bot = Telegram(read_token(Path(argv[1])))
        me = bot.call("getMe")
        print(f"bot: @{me.get('username')} ({me.get('first_name')!r})")
        seen = set()
        for upd in bot.call("getUpdates", timeout=0, allowed_updates=["message"]) or []:
            m = upd.get("message") or {}
            sender = m.get("from") or {}
            if (m.get("chat") or {}).get("type") == "private" and sender.get("id") not in seen:
                seen.add(sender.get("id"))
                print(f"owner_user_id candidate: {sender.get('id')} (@{sender.get('username')}, {sender.get('first_name')!r})")
        if not seen:
            print("nobody has messaged this bot yet: send it any message from your phone, then run discover again")
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
