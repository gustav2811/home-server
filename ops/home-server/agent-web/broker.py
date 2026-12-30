#!/usr/bin/python3
"""The shared web browser for agents on this server (design: docs/home-server-agent-web.md).

  broker.py serve           answer agents on the Unix socket (systemd starts this on the first request)
  broker.py check-config    validate /etc/home-server-web/web.json

Agents never hold the Cloudflare key and never reach the browser themselves. They ask this service, which knows
who is asking from the kernel (the Linux user behind the socket), looks that user up in web.json, and only then
opens the page in Kitesurf on Cloudflare. A user that isn't in web.json gets nothing. It only reads public pages:
no logins, no cookies, no clicking, no forms.
"""
import contextlib
import hashlib
import http.client
import ipaddress
import json
import os
import pwd
import re
import socket
import socketserver
import sqlite3
import ssl
import struct
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote, unquote, urljoin, urlsplit, urlunsplit

CONFIG = Path(os.environ.get("AGENT_WEB_CONFIG", "/etc/home-server-web/web.json"))
STATE = Path(os.environ.get("STATE_DIRECTORY", "/var/lib/home-server-web"))
SOCKET = os.environ.get("AGENT_WEB_SOCKET", "/run/home-server-web/web.sock")
API = "https://api.cloudflare.com/client/v4"
ACTIONS = {"read": "markdown", "links": "links", "look": "screenshot"}  # our verb -> Browser Run quick action
ENGINES = ("kitesurf", "chromium")
DEFAULTS = {"account_id": "", "engine": "kitesurf", "min_gap_seconds": 10, "browser_seconds_per_day": 480,
            "cache_hours": 12, "own_hosts": [], "agents": {}}
AGENT_DEFAULTS = {"name": "", "verbs": ["read", "links"], "sites": [], "per_day": 20, "engines": ["kitesurf"]}

# A site that turns away any of these has turned away our agents. Deliberately not a setting.
ROBOTS_NAMES = ("Claude-User", "ClaudeBot", "Claude-SearchBot", "anthropic-ai")
USER_AGENT = "home-server-agent-web/1.0"
PRIVATE_SUFFIXES = ("local", "localhost", "internal", "lan", "home", "home.arpa", "corp", "test", "invalid", "example", "onion", "ts.net")
HOSTNAME = re.compile(r"^(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]$")
SECRETISH = re.compile(r"sk-[A-Za-z0-9_-]{16}|gh[pousr]_\w{16}|github_pat_|AKIA[A-Z0-9]{12}|xox[abp]-|eyJ[\w-]{10,}\.|\d{8,}:AA[\w-]{20}"
                       r"|-----BEGIN|[A-Za-z0-9+=]{41}")
URL_MAX, REQUEST_MAX, REPLY_MAX, ROBOTS_MAX = 600, 4096, 12_000_000, 512_000
PART_CHARS, PARTS_MAX = 40_000, 20
CACHE_BYTES = 200_000_000
QUEUE_MAX, QUEUE_WAIT = 4, 90
IDLE_EXIT = 600

SCHEMA = """
CREATE TABLE IF NOT EXISTS calls(id INTEGER PRIMARY KEY, ts REAL NOT NULL, day TEXT NOT NULL, agent TEXT NOT NULL,
  verb TEXT NOT NULL, url TEXT NOT NULL, outcome TEXT NOT NULL, ms INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS calls_day ON calls(day, agent);
CREATE TABLE IF NOT EXISTS pages(key TEXT PRIMARY KEY, ts REAL NOT NULL, kind TEXT NOT NULL, body BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS robots(host TEXT PRIMARY KEY, ts REAL NOT NULL, status INTEGER NOT NULL, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS state(key TEXT PRIMARY KEY, value REAL NOT NULL);
"""


class Refused(Exception):
    """The answer is no: policy, the site's own rules, or a limit. Asking again the same way won't help."""


class Unavailable(Exception):
    """The browser couldn't be used right now."""


# ---------- policy ----------

def load_config(path: Path = CONFIG) -> dict:
    raw = json.loads(path.read_text())
    unknown = set(raw) - set(DEFAULTS)
    if unknown:
        raise ValueError(f"unknown settings: {', '.join(sorted(unknown))}")
    cfg = {**DEFAULTS, **raw}
    if cfg["engine"] not in ENGINES:
        raise ValueError(f"engine must be one of {', '.join(ENGINES)}")
    if cfg["account_id"] and not re.fullmatch(r"[0-9a-f]{32}", cfg["account_id"]):
        raise ValueError("account_id must be Cloudflare's 32-character account id")
    for key in ("min_gap_seconds", "browser_seconds_per_day", "cache_hours"):
        if isinstance(cfg[key], bool) or not isinstance(cfg[key], (int, float)) or cfg[key] < 0:
            raise ValueError(f"{key} must be a number, 0 or more")
    agents = {}
    for user, entry in cfg["agents"].items():
        unknown = set(entry) - set(AGENT_DEFAULTS)
        if unknown:
            raise ValueError(f"{user}: unknown settings: {', '.join(sorted(unknown))}")
        a = {**AGENT_DEFAULTS, **entry}
        a["name"] = a["name"] or user
        if not a["verbs"] or set(a["verbs"]) - set(ACTIONS):
            raise ValueError(f"{user}: verbs must come from {', '.join(ACTIONS)}")
        if set(a["engines"]) - set(ENGINES):
            raise ValueError(f"{user}: engines must come from {', '.join(ENGINES)}")
        if not isinstance(a["sites"], list) or any(s != "*" and not HOSTNAME.match(str(s)) for s in a["sites"]):
            raise ValueError(f"{user}: sites must be host names such as \"docs.docker.com\", or \"*\" for any public site")
        if isinstance(a["per_day"], bool) or not isinstance(a["per_day"], int) or a["per_day"] < 0:
            raise ValueError(f"{user}: per_day must be a whole number")
        agents[user] = a
    return {**cfg, "agents": agents}


def under(host: str, domains) -> bool:
    return any(host == d or host.endswith("." + d) for d in domains)


def check_url(url: str, sites: list, own_hosts: list = ()) -> tuple[str, str]:
    """(url, host), rebuilt from its parsed parts so the browser can't read it differently from how we did."""
    if not isinstance(url, str) or not url or len(url) > URL_MAX:
        raise Refused(f"the URL is missing or longer than {URL_MAX} characters")
    if re.search(r"[\s\\\x00-\x1f\x7f]", url):
        raise Refused("the URL has spaces, backslashes or control characters in it")
    try:
        p = urlsplit(url)
        port = p.port
        host = (p.hostname or "").rstrip(".").encode("idna").decode().lower()
    except (ValueError, UnicodeError):
        raise Refused("that isn't a URL I can read") from None
    if p.scheme != "https":
        raise Refused("only https:// pages")
    if p.username is not None or p.password is not None or port not in (None, 443):
        raise Refused("no user names, passwords or port numbers in the URL")
    if not HOSTNAME.match(host) or under(host, PRIVATE_SUFFIXES) or under(host, own_hosts):
        raise Refused(f"{host or 'that'} is not a public website")
    if any(unquote(part) in (".", "..") for part in p.path.split("/")):
        raise Refused("no . or .. in the path")  # the browser would open a different page from the one checked here
    if SECRETISH.search(unquote(url)):
        raise Refused("the URL holds something that looks like a key or encoded data, so it won't be sent out")
    if "*" not in sites and not under(host, sites):
        raise Refused(f"{host} is not on this agent's list of sites ({', '.join(sites) or 'none yet'})")
    clean = urlunsplit(("https", host, quote(p.path or "/", safe="/%:@!$&'()*+,;=~-._"), quote(p.query, safe="/%:@!$&'()*+,;=~-._?"), ""))
    return clean, host


# ---------- robots.txt (RFC 9309) ----------

def _norm(path: str) -> str:
    return quote(unquote(path), safe="/*$?&=:@!'()+,;~-._")


def _matches(pattern: str, path: str) -> bool:
    """`*` and a closing `$`, matched piece by piece, so a hostile robots.txt can't make it slow."""
    anchored = pattern.endswith("$")
    pieces = (pattern[:-1] if anchored else pattern).split("*")
    if not path.startswith(pieces[0]):
        return False
    if len(pieces) == 1:
        return not anchored or path == pieces[0]
    at = len(pieces[0])
    for piece in pieces[1:-1]:
        found = path.find(piece, at)
        if found < 0:
            return False
        at = found + len(piece)
    last = pieces[-1]
    return len(path) - len(last) >= at and path.endswith(last) if anchored else path.find(last, at) >= 0


def robots_refuses(text: str, url: str, names=ROBOTS_NAMES) -> str | None:
    """The first of our names that this robots.txt keeps away from this URL, or None. The longest rule wins; a tie allows."""
    groups, agents, open_group = [], [], False
    for line in text.lstrip("\ufeff").splitlines():
        field, sep, value = line.split("#", 1)[0].partition(":")
        field, value = field.strip().lower(), value.strip()
        if not sep:
            continue
        if field == "user-agent":
            if not open_group:
                agents, open_group = [], True
                groups.append((agents, []))
            agents.append(value.split("/")[0].strip().lower())
        elif field in ("allow", "disallow") and groups:
            open_group = False
            if value:
                groups[-1][1].append((field == "allow", _norm(value)))
    p = urlsplit(url)
    path = _norm((p.path or "/") + (f"?{p.query}" if p.query else ""))
    for name in names:
        rules = [r for a, rs in groups if name.lower() in a for r in rs] if any(name.lower() in a for a, _ in groups) \
            else [r for a, rs in groups if "*" in a for r in rs]
        best = max(((len(pattern), allow) for allow, pattern in rules if _matches(pattern, path)), default=(0, True))
        if not best[1]:
            return name
    return None


def public_address(host: str) -> str:
    """An address for host, only if every address it has is on the public internet."""
    try:
        found = [i[4][0] for i in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)]
    except OSError:
        raise Unavailable(f"{host} has no address") from None
    if not found or any(not ipaddress.ip_address(a.split("%")[0]).is_global for a in found):
        raise Refused(f"{host} points at a private address")
    return found[0]


class _Pinned(http.client.HTTPSConnection):
    """HTTPS to the exact address that was checked, so a second DNS answer can't swap in a private one."""

    def __init__(self, host: str, address: str):
        super().__init__(host, timeout=10, context=ssl.create_default_context())
        self.address = address

    def connect(self):
        self.sock = self._context.wrap_socket(socket.create_connection((self.address, 443), self.timeout), server_hostname=self.host)


def fetch_robots(host: str) -> tuple[int, str]:
    url = f"https://{host}/robots.txt"
    for _ in range(4):
        url, at = check_url(url, ["*"])
        conn = _Pinned(at, public_address(at))
        try:
            p = urlsplit(url)
            conn.request("GET", p.path + (f"?{p.query}" if p.query else ""), headers={"User-Agent": USER_AGENT, "Accept": "text/plain,*/*;q=0.1"})
            r = conn.getresponse()
            if r.status in (301, 302, 303, 307, 308) and r.getheader("Location"):
                url = urljoin(url, r.getheader("Location"))
                continue
            return r.status, r.read(ROBOTS_MAX).decode("utf-8", "replace")
        except (OSError, http.client.HTTPException):
            raise Unavailable(f"couldn't read {host}'s robots.txt, so the page wasn't opened") from None
        finally:
            conn.close()
    raise Unavailable(f"{host}'s robots.txt redirects too many times")


# ---------- the engine: the one part that knows about Cloudflare ----------

class BrowserRun:
    """Cloudflare Browser Run quick actions. `browser=kitesurf` picks Kitesurf; without it, Cloudflare uses Chromium."""

    def __init__(self, token, api: str = API):
        self.token, self.api = token, api

    def open(self, cfg: dict, engine: str, verb: str, url: str) -> tuple[str, bytes, int]:
        """(kind, body, browser milliseconds). Raises Unavailable; `.retry_after` is set when Cloudflare says to wait."""
        token = self.token()
        if not token or not cfg["account_id"]:
            raise Unavailable("the browser has no Cloudflare key yet (owner: sudo /opt/home-server-web/bin/set-key)")
        body = {"url": url, **({"viewport": {"width": 1280, "height": 800}} if verb == "look" else {})}
        req = urllib.request.Request(
            f"{self.api}/accounts/{cfg['account_id']}/browser-run/{ACTIONS[verb]}" + ("?browser=kitesurf" if engine == "kitesurf" else ""),
            data=json.dumps(body).encode(), method="POST",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json", "User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=75) as r:
                raw, kind, ms = r.read(REPLY_MAX + 1), r.headers.get_content_type(), r.headers.get("X-Browser-Ms-Used") or "0"
        except urllib.error.HTTPError as exc:
            raise self.failure(exc) from None
        except (OSError, http.client.HTTPException):
            raise Unavailable("Cloudflare didn't answer") from None
        if len(raw) > REPLY_MAX:
            raise Unavailable("the page is too big")
        ms = int(float(ms)) if re.fullmatch(r"\d+(\.\d+)?", ms) else 0
        if verb == "look":
            if not raw.startswith(b"\x89PNG"):
                raise Unavailable("Cloudflare sent something that isn't a picture")
            return "image/png", raw, ms
        try:
            result = json.loads(raw)["result"]
        except (ValueError, KeyError, TypeError):
            raise Unavailable(f"Cloudflare sent an answer I can't read ({kind})") from None
        if verb == "links":
            result = "\n".join(dict.fromkeys(str(x) for x in result or []))
        return ("text/plain" if verb == "links" else "text/markdown"), str(result or "").encode(), ms

    @staticmethod
    def failure(exc: urllib.error.HTTPError) -> Unavailable:
        try:
            detail = re.sub(r"\s+", " ", str(json.loads(exc.read(20_000))["errors"][0]["message"]))[:200]
        except (OSError, ValueError, LookupError, TypeError):
            detail = "no reason given"
        if exc.code in (401, 403):
            return Unavailable(f"Cloudflare refused the key ({exc.code}: {detail}); it needs the \"Browser Run - Edit\" permission")
        out = Unavailable("Cloudflare's limit is reached for now" if exc.code == 429 else f"the browser couldn't open it ({exc.code}: {detail})")
        if exc.code == 429:
            wait = exc.headers.get("Retry-After") or ""
            out.retry_after = min(3600, int(wait)) if wait.isdigit() else 60
        return out


def in_parts(text: str) -> list[str]:
    """Parts end at a line break where there is one, so a link or sentence isn't cut in half."""
    parts = []
    while len(text) > PART_CHARS and len(parts) < PARTS_MAX - 1:
        cut = text.rfind("\n", PART_CHARS // 2, PART_CHARS) + 1 or PART_CHARS
        parts.append(text[:cut])
        text = text[cut:]
    return [*parts, text[:PART_CHARS]]


# ---------- the broker ----------

class Broker:
    def __init__(self, engine, config=load_config, state: Path = STATE, robots=fetch_robots, clock=time.time, sleep=time.sleep):
        self.engine, self.config, self.robots, self.clock, self.sleep = engine, config, robots, clock, sleep
        self.db_path = state / "web.db"
        self.browser, self.waiting = threading.Lock(), threading.BoundedSemaphore(QUEUE_MAX)
        with self.db() as db:
            db.executescript(SCHEMA)

    @contextlib.contextmanager
    def db(self):
        conn = sqlite3.connect(self.db_path, timeout=10)
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def day(self) -> str:
        return time.strftime("%Y-%m-%d", time.gmtime(self.clock()))  # Cloudflare's day is UTC

    def used(self, db, agent: str) -> tuple[int, float]:
        """(pages this agent opened today, browser seconds everyone used today)."""
        n = db.execute("SELECT COUNT(*) FROM calls WHERE day=? AND agent=? AND outcome IN ('opened','failed')", (self.day(), agent)).fetchone()[0]
        return n, db.execute("SELECT COALESCE(SUM(ms),0) FROM calls WHERE day=?", (self.day(),)).fetchone()[0] / 1000

    def record(self, agent: str, verb: str, url: str, outcome: str, ms: int = 0, why: str = "") -> None:
        if not agent.startswith("unknown:"):  # strangers only reach the journal, so they can't grow the database
            with self.db() as db:
                db.execute("INSERT INTO calls(ts,day,agent,verb,url,outcome,ms) VALUES(?,?,?,?,?,?,?)",
                           (self.clock(), self.day(), agent, verb, url[:URL_MAX], outcome, ms))
                db.execute("DELETE FROM calls WHERE ts<?", (self.clock() - 90 * 86400,))
        print(json.dumps({"agent": agent, "verb": verb, "url": url[:URL_MAX], "outcome": outcome, "ms": ms, **({"why": why} if why else {})}), flush=True)

    def answer(self, user: str | None, req: dict) -> tuple[dict, bytes]:
        try:
            cfg = self.config()
        except (OSError, ValueError, AttributeError, TypeError) as exc:
            print(json.dumps({"error": f"web.json: {exc}"}), flush=True)
            return {"ok": False, "error": "the browser's settings file is broken, so nobody can use it", "kind": "unavailable"}, b""
        agent = cfg["agents"].get(user or "")
        verb, url = str(req.get("verb", "")), str(req.get("url", ""))
        name = agent["name"] if agent else f"unknown:{user or '?'}"
        try:
            if not agent:
                raise Refused("this Linux user isn't set up to use the browser (web.json)")
            if verb == "status":
                return self.status(cfg, agent), b""
            if verb not in agent["verbs"]:
                raise Refused(f"this agent may use: {', '.join(agent['verbs'])}")
            return self.page(cfg, agent, verb, url, req)
        except (Refused, Unavailable) as exc:
            kind = "refused" if isinstance(exc, Refused) else "unavailable"
            if not getattr(exc, "recorded", False):
                # A refused URL may hold what it was refused for, so only its host is written down.
                with contextlib.suppress(ValueError):
                    url = urlsplit(url).hostname or ""
                self.record(name, verb[:20], url, kind, why=str(exc))
            return {"ok": False, "error": str(exc), "kind": kind}, b""

    def status(self, cfg: dict, agent: dict) -> dict:
        with self.db() as db:
            pages, seconds = self.used(db, agent["name"])
        return {"ok": True, "agent": agent["name"], "verbs": agent["verbs"], "sites": agent["sites"], "engines": agent["engines"],
                "pages_left_today": max(0, agent["per_day"] - pages), "browser_seconds_left_today": max(0, round(cfg["browser_seconds_per_day"] - seconds))}

    def page(self, cfg: dict, agent: dict, verb: str, url: str, req: dict) -> tuple[dict, bytes]:
        url, host = check_url(url, agent["sites"], cfg["own_hosts"])
        engine = req.get("engine") or (cfg["engine"] if cfg["engine"] in agent["engines"] else (agent["engines"] or [""])[0])
        if engine not in agent["engines"]:
            raise Refused(f"this agent may use these engines: {', '.join(agent['engines']) or 'none'}")
        part = req.get("part", 1)
        if isinstance(part, bool) or not isinstance(part, int) or not 1 <= part <= PARTS_MAX:
            raise Refused(f"part must be 1 to {PARTS_MAX}")
        self.check_robots(url, host)
        key = hashlib.sha256(f"{engine}\0{verb}\0{url}".encode()).hexdigest()
        hit = self.cached(cfg, key)
        if hit:
            self.record(agent["name"], verb, url, "cached")
        else:
            hit = self.browse(cfg, agent, engine, verb, url, key)
        ts, kind, body = hit
        head = {"ok": True, "url": url, "type": kind, "engine": engine, "fetched": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))}
        if kind.startswith("text/"):
            parts = in_parts(body.decode("utf-8", "replace"))
            if part > len(parts):
                raise Refused(f"the page has {len(parts)} part(s)")
            body = parts[part - 1].encode()
            head.update(part=part, parts=len(parts))
        return {**head, "bytes": len(body)}, body

    def check_robots(self, url: str, host: str) -> None:
        with self.db() as db:
            row = db.execute("SELECT status, body FROM robots WHERE host=? AND ts>?", (host, self.clock() - 86400)).fetchone()
        if not row:
            row = self.robots(host)
            if row[0] < 500 and row[0] != 429:
                with self.db() as db:
                    db.execute("INSERT OR REPLACE INTO robots VALUES(?,?,?,?)", (host, self.clock(), *row))
        status, body = row
        if status in (401, 403):
            raise Refused(f"{host} won't show its robots.txt, so it's treated as off limits")
        if status >= 500 or status == 429:
            raise Unavailable(f"{host}'s robots.txt isn't answering, so the page wasn't opened")
        name = robots_refuses(body, url) if status == 200 else None
        if name:
            raise Refused(f"{host} asks AI agents to stay away from this page (robots.txt: {name})")

    def cached(self, cfg: dict, key: str):
        with self.db() as db:
            return db.execute("SELECT ts, kind, body FROM pages WHERE key=? AND ts>?", (key, self.clock() - cfg["cache_hours"] * 3600)).fetchone()

    def browse(self, cfg: dict, agent: dict, engine: str, verb: str, url: str, key: str):
        """Open one page, one at a time across all agents, no faster than Cloudflare allows."""
        if not self.waiting.acquire(blocking=False):
            raise Unavailable("the browser is busy, try again in a minute")
        try:
            if not self.browser.acquire(timeout=QUEUE_WAIT):
                raise Unavailable("the browser is busy, try again in a minute")
            try:
                hit = self.cached(cfg, key)  # another agent may have just opened it
                if hit:
                    self.record(agent["name"], verb, url, "cached")
                    return hit
                with self.db() as db:
                    pages, seconds = self.used(db, agent["name"])
                    state = dict(db.execute("SELECT key, value FROM state"))
                if pages >= agent["per_day"]:
                    raise Refused(f"today's {agent['per_day']} pages are used up")
                if seconds >= cfg["browser_seconds_per_day"]:
                    raise Refused("today's shared browser time is used up")
                pause = state.get("pause_until", 0) - self.clock()
                if pause > 0:
                    raise Unavailable(f"Cloudflare asked for a pause; try again in {round(pause) + 1} seconds")
                gap = state.get("last_open", 0) + cfg["min_gap_seconds"] - self.clock()
                if gap > 0:
                    self.sleep(min(gap, cfg["min_gap_seconds"]))
                self.remember("last_open", self.clock())
                try:
                    kind, body, ms = self.engine.open(cfg, engine, verb, url)
                except Unavailable as exc:
                    if getattr(exc, "retry_after", 0):
                        self.remember("pause_until", self.clock() + exc.retry_after)
                    self.record(agent["name"], verb, url, "failed", why=str(exc))
                    exc.recorded = True
                    raise
                self.record(agent["name"], verb, url, "opened", ms)
                self.store(cfg, key, kind, body)
                return self.clock(), kind, body
            finally:
                self.browser.release()
        finally:
            self.waiting.release()

    def remember(self, key: str, value: float) -> None:
        with self.db() as db:
            db.execute("INSERT OR REPLACE INTO state VALUES(?,?)", (key, value))

    def store(self, cfg: dict, key: str, kind: str, body: bytes) -> None:
        with self.db() as db:
            db.execute("INSERT OR REPLACE INTO pages VALUES(?,?,?,?)", (key, self.clock(), kind, body))
            db.execute("DELETE FROM pages WHERE ts<?", (self.clock() - cfg["cache_hours"] * 3600,))
            db.execute("DELETE FROM pages WHERE key IN (SELECT key FROM (SELECT key, SUM(LENGTH(body)) OVER (ORDER BY ts DESC, key) AS total "
                       "FROM pages) WHERE total>?)", (CACHE_BYTES,))


# ---------- socket ----------

def peer_user(conn: socket.socket) -> str | None:
    """The Linux user on the other end, from the kernel. Nothing the caller sends can change it."""
    uid = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))[1]
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return None


class Handler(socketserver.StreamRequestHandler):
    timeout = 10

    def handle(self):
        with contextlib.suppress(OSError):
            line = self.rfile.readline(REQUEST_MAX + 1)
            try:
                req = json.loads(line) if len(line) <= REQUEST_MAX else None
            except ValueError:
                req = None
            if isinstance(req, dict):
                head, body = self.server.broker.answer(self.server.identify(self.connection), req)
            else:
                head, body = {"ok": False, "error": "send one line of JSON", "kind": "refused"}, b""
            self.connection.settimeout(60)
            self.wfile.write(json.dumps(head).encode() + b"\n" + body)


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    request_queue_size = 16

    def __init__(self, broker: Broker, path: str | None = None, fd: int | None = None, identify=peer_user):
        super().__init__(path or "", Handler, bind_and_activate=False)
        self.broker, self.identify = broker, identify
        self.busy, self.last, self.count = 0, time.monotonic(), threading.Lock()
        if fd is not None:
            self.socket.close()
            self.socket = socket.socket(fileno=fd)
        else:
            self.server_bind()
            self.server_activate()

    def process_request(self, request, client_address):
        with self.count:
            self.busy, self.last = self.busy + 1, time.monotonic()
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            with self.count:
                self.busy, self.last = self.busy - 1, time.monotonic()

    def serve_until_idle(self, idle: float = IDLE_EXIT):
        """systemd keeps the socket open, so leaving after a quiet spell costs nothing and frees the memory."""
        self.timeout = min(30, idle / 4)
        while self.busy or time.monotonic() - self.last < idle:
            self.handle_request()


def key_from_systemd() -> str:
    with contextlib.suppress(OSError):
        return (Path(os.environ.get("CREDENTIALS_DIRECTORY", "/nonexistent")) / "cloudflare-key").read_text().strip()
    return ""


def main(argv: list[str]) -> int:
    if argv == ["check-config"]:
        try:
            cfg = load_config()
        except (OSError, ValueError, AttributeError, TypeError) as exc:
            print(f"web.json: {exc}", file=sys.stderr)
            return 1
        for user, a in cfg["agents"].items():
            print(f"{a['name']} (Linux user {user}): {', '.join(a['verbs'])}; {a['per_day']} pages a day; sites: {', '.join(a['sites']) or 'none'}")
        return 0
    if argv != ["serve"]:
        print(__doc__)
        return 2
    os.umask(0o077)
    given = os.environ.get("LISTEN_PID") == str(os.getpid()) and os.environ.get("LISTEN_FDS") == "1"
    Server(Broker(BrowserRun(key_from_systemd)), path=None if given else SOCKET, fd=3 if given else None).serve_until_idle()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
