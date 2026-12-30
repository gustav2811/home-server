"""The marking page: a person says keep or remove for each flagged word, then rates the M1 cuts.

A small server for one person at a time, on this machine only unless told otherwise. Subtitles come from strangers,
so every piece of text is escaped and the page allows no inline script. The page never shows what the system decided,
and the sentence and listening questions, which give that away, open only once every word of a title is marked.
Each answer is on disk before the next question appears.
"""
from __future__ import annotations

import contextlib
import hmac
import re
import secrets
import threading
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timezone
from html import escape
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import parse_qs, urlencode, urlsplit

from contract.config import normalise
from contract.record import GROUPS, INNOCENT, KEEP, REMOVE, SINCERE, STORY, STORY_GROUPS, Store

from . import dialogue
from .testset import OWNER, PEOPLE, RANK, ROUGH_SLACK, Mark, TestSet, TestSetError, TestTitle

HERE = Path(__file__).parent
FILES = {"/page.css": ("text/css; charset=utf-8", "page.css"), "/page.js": ("text/javascript; charset=utf-8", "page.js")}
CSP = "default-src 'none'; script-src 'self'; style-src 'self'; form-action 'self'; base-uri 'none'; " \
      "frame-ancestors 'none'"
MAX_BODY = 16 * 1024
UNDO = 200
NAMES = {"strong": "strong swearing", "slur": "a slur", "crude": "crude sexual word", "blasphemy": "blasphemy"}
RATINGS = {1: "Ruins it", 2: "Jarring", 3: "Noticed", 4: "Didn't mind", 5: "Didn't notice"}


class Refused(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


def clock(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 3600}:{s // 60 % 60:02}:{s % 60:02}"


def read_clock(text: str) -> float:
    if not re.fullmatch(r"\s*\d{1,5}([:.]\d{1,2}){0,2}\s*", text, re.ASCII):
        raise Refused(400, "Write the time as minutes:seconds or hours:minutes:seconds.")
    total = 0
    for part in re.split(r"[:.]", text.strip()):
        total = total * 60 + int(part)
    return float(total)


@dataclass
class Step:
    """One answer, for undo: only the items it touched, as they were and as it left them."""
    title: str
    where: str                      # the page to go back to
    before: dict[tuple[str, str], Any] = field(default_factory=dict)  # (marks or edits, id) -> item; None if added
    after: dict[tuple[str, str], Any] = field(default_factory=dict)
    count_done: tuple[bool, bool] | None = None


class Desk:
    """The state behind the page: reading, answering and undoing. Knows nothing about HTTP."""

    def __init__(self, testset: TestSet, who: str = OWNER):
        if who not in PEOPLE:
            raise ValueError(who)
        self.testset, self.who = testset, who
        self.lock = threading.RLock()
        self.past: list[Step] = []

    @contextlib.contextmanager
    def hold(self) -> Iterator[None]:
        """From reading a title until it is saved: against our own threads, other servers and the commands."""
        with self.lock, self.testset.locked():
            yield

    def title(self, key: str) -> TestTitle:
        found = self.testset.by_key(key) if re.fullmatch(r"[0-9a-f]{32}", key) else None
        if found is None:
            raise Refused(404, "No such title.")
        return found

    def _change(self, title: TestTitle, where: str, change) -> None:
        """Applies a change, saves it, and remembers just what it touched."""
        def items() -> dict:
            return {(kind, x.id): x for kind in ("marks", "edits") for x in getattr(title, kind)}
        before, counted = deepcopy(items()), title.count_done
        change()
        after = items()
        self.testset.save(title)  # if this fails there is nothing to undo
        touched = [k for k in after if before.get(k) != after[k]]
        self.past.append(Step(title.title, where, {k: before.get(k) for k in touched},
                              deepcopy({k: after[k] for k in touched}),
                              (counted, title.count_done) if counted != title.count_done else None))
        del self.past[:-UNDO]

    def _may(self, judged_by: str | None) -> None:
        if RANK[judged_by] > RANK[self.who]:
            raise Refused(409, "The owner has already answered this one, and that answer stays.")

    def answer(self, key: str, mark_id: str, answer: str, ambiguous: bool, same: bool = False) -> None:
        with self.hold():
            title = self.title(key)
            mark = title.mark(mark_id)
            if answer not in (REMOVE, KEEP, STORY) or (answer == STORY and mark.category not in STORY_GROUPS):
                raise Refused(400, "That answer isn't possible for this word.")
            self._may(mark.judged_by)

            def change() -> None:
                for m in [mark, *(alike(title, mark) if same else [])]:
                    m.verdict, m.judged_by = (KEEP if answer == STORY else answer), self.who
                    m.keep_kind = None if answer == REMOVE else STORY if answer == STORY else \
                        SINCERE if m.category == "blasphemy" else INNOCENT
                    m.ambiguous = ambiguous
                    m.judged_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
            self._change(title, f"/word?{urlencode({'t': key, 'm': mark_id})}", change)

    def add(self, key: str, when: str, text: str, category: str) -> None:
        """A listed word that a person heard and the page doesn't show."""
        with self.hold():
            title = self.title(key)
            start, text = read_clock(when), text.strip()
            if not normalise(text) or len(text) > 100 or category not in GROUPS:
                raise Refused(400, "Fill in the word and its group.")
            if title.duration and start > title.duration + 900:  # from a subtitle file, it ends at the last one
                raise Refused(400, "That is after the end.")
            heard = Mark(self.testset.new_id(title.marks, "m"), start, start + 1, text, category, "hand-count", "added",
                         ROUGH_SLACK, REMOVE, None, False, self.who,
                         datetime.now(timezone.utc).isoformat(timespec="seconds"))
            self._change(title, f"/title?t={key}", lambda: title.marks.append(heard))

    def count_done(self, key: str, done: bool) -> None:
        with self.hold():
            title = self.title(key)
            if not title.m1:
                raise Refused(400, "Only the M1 titles are counted by hand.")
            self._change(title, f"/title?t={key}", lambda: setattr(title, "count_done", done))

    def _edit(self, key: str, edit_id: str):
        title = self.title(key)
        if title.unmarked:
            raise Refused(409, "Mark every word of this title first.")
        if title.m1 and not title.count_done:  # the cuts would show which words the system found
            raise Refused(409, "Finish counting this title by hand first.")
        for e in title.edits:
            if e.id == edit_id:
                return title, e
        raise Refused(404, "No such cut.")

    def sense(self, key: str, edit_id: str, ok: bool) -> None:
        with self.hold():
            title, edit = self._edit(key, edit_id)
            self._may(edit.sense_by)

            def change() -> None:
                for e in title.edits:  # the same words left over at the same place: one answer
                    if (e.before, e.after) == (edit.before, edit.after) and abs(e.start - edit.start) < 1 \
                            and RANK[e.sense_by] <= RANK[self.who]:
                        e.sense, e.sense_by = ok, self.who
            self._change(title, f"/sentence?{urlencode({'t': key, 'e': edit_id})}", change)

    def rate(self, key: str, edit_id: str, score: int) -> None:
        with self.hold():
            title, edit = self._edit(key, edit_id)
            if score not in RATINGS:
                raise Refused(400, "Choose 1 to 5.")
            self._change(title, f"/listen?{urlencode({'t': key, 'e': edit_id})}",
                         lambda: edit.ratings.update({self.who: score}))

    def undo(self) -> str:
        with self.hold():
            if not self.past:
                return "/"
            step = self.past[-1]
            title = self.testset.load(step.title)
            now = {(kind, x.id): x for kind in ("marks", "edits") for x in getattr(title, kind)}
            if any(now.get(k) != x for k, x in step.after.items()) \
                    or (step.count_done and title.count_done != step.count_done[1]):
                self.past.pop()
                raise Refused(409, "Somebody has changed this since, so it can't be undone here.")
            for (kind, item_id), old in step.before.items():
                items = getattr(title, kind)
                n = next(n for n, x in enumerate(items) if x.id == item_id)
                items[n:n + 1] = [] if old is None else [deepcopy(old)]
            if step.count_done:
                title.count_done = step.count_done[0]
            self.testset.save(title)
            self.past.pop()
            return step.where


def alike(title: TestTitle, mark: Mark) -> list[Mark]:
    """Other unmarked words spelled the same. Never for listed words: those depend on what is being said."""
    if mark.how == "listed":
        return []
    return [m for m in title.unmarked if m.id != mark.id and m.how == mark.how
            and normalise(m.text) == normalise(mark.text)]


# ---------- pages ----------

def after(items: list, item_id: str | None, open_: list):
    """The next open item after this one, or the first open one."""
    ids = [x.id for x in items]
    wanted = {x.id for x in open_}
    start = ids.index(item_id) + 1 if item_id in ids else 0
    return next((i for i in ids[start:] + ids[:start] if i in wanted), None)


def name(title: TestTitle) -> str:
    return Path(title.title).stem


class Pages:
    def __init__(self, desk: Desk, csrf: str):
        self.desk, self.csrf = desk, csrf

    def shell(self, heading: str, body: str) -> str:
        return ("<!doctype html><html lang=en><head><meta charset=utf-8>"
                "<meta name=viewport content='width=device-width, initial-scale=1'>"
                f"<title>{escape(heading)}</title><link rel=stylesheet href=/page.css><script src=/page.js defer></script>"
                f"</head><body><main>{body}</main></body></html>")

    def form(self, action: str, inside: str, css: str = "", **hidden: str) -> str:
        fields = "".join(f'<input type="hidden" name="{escape(k)}" value="{escape(v)}">'
                         for k, v in {"csrf": self.csrf, **hidden}.items())
        return f'<form method="post" action="{escape(action)}" class="{escape(css)}">{fields}{inside}</form>'

    def undo(self) -> str:
        return self.form("/undo", "<button data-key=u>Undo <kbd>U</kbd></button>") if self.desk.past else "<span></span>"

    def progress(self, done: int, total: int, what: str) -> str:
        return f'<progress max="{max(total, 1)}" value="{done if total else 1}" aria-label="Progress"></progress>' \
               f'<div class=dim>{done} of {total} {escape(what)}</div>'

    def counts(self, title: TestTitle) -> tuple[int, int, int]:
        """Still to do: words, sentences, ratings."""
        return (len(title.unmarked), sum(e.sense is None for e in title.edits),
                sum(self.desk.who not in e.ratings for e in title.edits))

    def home(self) -> str:
        titles = list(self.desk.testset.all())
        total = sum(len(t.marks) for t in titles)
        body = "<h1>Marking</h1>" + self.progress(total - sum(len(t.unmarked) for t in titles), total, "words marked")
        body += "<p class=dim>Every answer is saved at once. You can stop at any time and carry on later. " \
                "Remove means the word should go. Keep means it should stay: an innocent use, a sincere one, or " \
                "not the word at all.</p>"
        if not titles:
            body += "<div class=card>Nothing to mark yet. Run a wide search first.</div>"
        for t in titles:
            key = Store.key(t.title)
            words, _, _ = self.counts(t)
            state = f"{words} of {len(t.marks)} words to go" if words else f"All {len(t.marks)} words marked"
            if t.m1 and not t.count_done:
                state += ", hand count not finished"
            body += f'<div class=card><a class=link href="/title?t={key}"><strong>{escape(name(t))}</strong></a>' \
                    f'<div class=dim>{escape(state)}</div></div>'
        return self.shell("Marking", body + f"<nav><span></span>{self.undo()}</nav>")

    def title(self, title: TestTitle) -> str:
        key = Store.key(title.title)
        words, sentences, ratings = self.counts(title)
        body = f"<h1>{escape(name(title))}</h1>" + self.progress(len(title.marks) - words, len(title.marks), "words marked")
        if words:
            first = after(title.marks, None, title.unmarked)
            body += f'<div class=card><a class=link data-key=Enter href="/word?t={key}&amp;m={first}">Mark the next word ' \
                    '<kbd>Enter</kbd></a></div>'
        if title.edits:
            body += "<h2>The cuts</h2>"
            if words or (title.m1 and not title.count_done):
                body += "<p class=dim>These open once every word is marked" \
                        f"{' and the hand count is finished' if title.m1 else ''}, so they can't influence you.</p>"
            else:
                for path, left, what in (("sentence", sentences, "Does the sentence still work?"),
                                         ("listen", ratings, "How does it sound?")):
                    first = after(title.edits, None, [e for e in title.edits if (
                        e.sense is None if path == "sentence" else self.desk.who not in e.ratings)]) or title.edits[0].id
                    body += f'<div class=card><a class=link href="/{path}?t={key}&amp;e={first}">{what}</a>' \
                            f'<div class=dim>{left} of {len(title.edits)} to go</div></div>'
        if title.m1:
            options = "".join(f'<option value="{g}">{escape(NAMES[g])}</option>' for g in GROUPS)
            body += "<h2>Counting by hand</h2><p class=dim>While you listen, add each listed word that isn't in the " \
                    "list below.</p><div class=card>" + self.form("/add", (
                        "<label>Time<input name=when required placeholder='12:34' autocomplete=off></label>"
                        "<label>Word<input name=text required maxlength=100 autocomplete=off></label>"
                        f"<label>Group<select name=category>{options}</select></label><button>Add this word</button>"),
                        "add", t=key) + "</div>"
            body += self.form("/count-done", "<button>" + ("Reopen the count" if title.count_done else
                              "I have listened to the end and counted every word") + "</button>", t=key,
                              done="" if title.count_done else "1")
        if title.marks:
            body += "<h2>All words</h2><div class='card lines'>"
            for m in title.marks:
                said = {None: "not marked", REMOVE: "remove", KEEP: "keep"}[m.verdict]
                said += " for the story" if m.keep_kind == STORY else ""
                body += f'<p><a href="/word?t={key}&amp;m={escape(m.id)}">{clock(m.start)} {escape(m.text)}</a> ' \
                        f'<span class=dim>{said}{", close call" if m.ambiguous else ""}</span></p>'
            body += "</div>"
        return self.shell(name(title), body + f"<nav><a href=/>All titles</a>{self.undo()}</nav>")

    def context(self, title: TestTitle, start: float, end: float, wanted: str = "") -> str:
        script = self.desk.testset.store.load_transcript(title.title)
        if script is None:
            return "<p class=dim>No dialogue saved for this title.</p>"
        tokens = dialogue.at(script, start, end)
        before, here, later = dialogue.around(script, tokens, 3)
        hit = {t.i for t in tokens}
        if wanted and not any(normalise(t.text) in normalise(wanted).split() for t in tokens):
            hit = set()  # added by ear: the nearest line is shown, but nothing in it is the word
        out = "<div class='card lines'>"
        for group, css in ((before, "dim"), (here, "here"), (later, "dim")):
            for line in group:
                parts, run = [], []
                for t in line:  # neighbouring hits share one highlight
                    if t.i in hit:
                        run.append(escape(t.text))
                        continue
                    parts += [f"<mark>{' '.join(run)}</mark>"] if run else []
                    run = []
                    parts.append(escape(t.text))
                parts += [f"<mark>{' '.join(run)}</mark>"] if run else []
                out += f"<p class={css}>{' '.join(parts)}</p>"
        return out + "</div>"

    def word(self, title: TestTitle, mark: Mark) -> str:
        key = Store.key(title.title)
        ids = [m.id for m in title.marks]
        n = ids.index(mark.id)
        chosen = STORY if mark.keep_kind == STORY else mark.verdict

        def button(value: str, css: str, shortcut: str, label: str) -> str:
            picked = " chosen" if chosen == value else ""
            return f'<button name=answer value={value} data-key={shortcut} class="{css}{picked}"' \
                   f'{" aria-pressed=true" if picked else ""}>{label} <kbd>{shortcut.upper()}</kbd></button>'

        fixed = RANK[mark.judged_by] > RANK[self.desk.who]  # the owner's answer, seen by someone else
        same = 0 if fixed else len(alike(title, mark))
        body = f'<a class=dim href="/title?t={key}">{escape(name(title))}</a>'
        body += self.progress(len(title.marks) - len(title.unmarked), len(title.marks), "words marked")
        body += f"<h1>&ldquo;{escape(mark.text)}&rdquo;</h1><div class=dim>{clock(mark.start)}, might be " \
                f"{escape(NAMES[mark.category])}</div>" + self.context(title, mark.start, mark.end, mark.text)
        inside = "<div class=answers>" + button(REMOVE, "go", "r", "Remove") + button(KEEP, "stay", "k", "Keep")
        if mark.category in STORY_GROUPS:
            inside += button(STORY, "story wide", "s", "Keep: the scene is about this word")
        inside += "</div><label class=check><input type=checkbox name=ambiguous value=1 data-key=c" \
                  f'{" checked" if mark.ambiguous else ""}><span>This is a close call <kbd>C</kbd></span></label>'
        if same:
            inside += "<label class=check><input type=checkbox name=same value=1 data-key=a><span>Same answer for the " \
                      f"other {same} spelled like this <kbd>A</kbd></span></label>"
        body += "<div class=card>The owner has already answered this one.</div>" if fixed else \
            self.form("/word", inside, t=key, m=mark.id)
        links = [(ids[n - 1], "ArrowLeft", "&larr; Previous") if n else None,
                 (ids[n + 1], "ArrowRight", "Next &rarr;") if n + 1 < len(ids) else None]
        left, right = (f'<a data-key={k} href="/word?t={key}&amp;m={escape(i)}">{label}</a>' if link else "<span></span>"
                       for link in links for i, k, label in [link or ("", "", "")])
        return self.shell(f"{mark.text} - {name(title)}", body + f"<nav>{left}{self.undo()}{right}</nav>")

    def cut(self, title: TestTitle, edit, listen: bool) -> str:
        key = Store.key(title.title)
        left = sum((self.desk.who not in e.ratings) if listen else e.sense is None for e in title.edits)
        body = f'<a class=dim href="/title?t={key}">{escape(name(title))}</a>' \
            + self.progress(len(title.edits) - left, len(title.edits), "cuts")
        if listen:
            body += f"<h1>How does it sound at {clock(max(0, edit.start))}?</h1><p class=dim>Play the clean track from " \
                    f"{clock(max(0, edit.start - 10))}.</p>"
            inside = "<div class=rate>" + "".join(
                f'<button name=score value={n} data-key={n} class="{"chosen" if edit.ratings.get(self.desk.who) == n else ""}">'
                f"{n}<br><span class=dim>{label}</span></button>" for n, label in RATINGS.items()) + "</div>"
        else:
            body += "<h1>Does this still make sense?</h1>"
            inside = "<div class=answers>" + "".join(
                f'<button name=ok value="{v}" data-key={k} class="{css}{" chosen" if edit.sense is want else ""}">{label} '
                f"<kbd>{k.upper()}</kbd></button>" for v, k, css, want, label in
                (("1", "y", "stay", True, "Yes"), ("", "n", "go", False, "No"))) + "</div>"
        body += f"<div class='card lines'><p class=dim>Before: {escape(edit.before)}</p>" \
                f"<p class=here>{escape(edit.after) or '(nothing left)'}</p></div>"
        body += self.form("/listen" if listen else "/sentence", inside, t=key, e=edit.id)
        return self.shell(name(title), body + f'<nav><a href="/title?t={key}">Back</a>{self.undo()}</nav>')


# ---------- HTTP ----------

class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, testset: TestSet, bind: str = "127.0.0.1", port: int = 0, who: str = OWNER,
                 public_origin: str | None = None):
        """`public_origin` is how the browser sees the page when it comes through a tunnel or proxy."""
        parts = urlsplit(public_origin or "")
        if public_origin and (parts.scheme not in ("http", "https") or not parts.netloc or parts.path not in ("", "/")):
            raise ValueError("the public origin looks like https://name:port")
        self.desk = Desk(testset, who)
        self.token: str | None = secrets.token_urlsafe(24)  # for the first visit only
        self.cookie = secrets.token_urlsafe(24)
        self.pages = Pages(self.desk, secrets.token_urlsafe(24))
        super().__init__((bind, port), Handler)
        port = self.server_address[1]
        names = {"127.0.0.1", "localhost"} | ({bind} if bind not in ("", "0.0.0.0") else set())
        self.origins = {f"http://{name}:{port}" for name in names}
        self.link = f"http://{bind if bind not in ('', '0.0.0.0') else '127.0.0.1'}:{port}"
        if public_origin:
            self.link = f"{parts.scheme}://{parts.netloc}".lower()
            self.origins.add(self.link)
        self.hosts = {urlsplit(o).netloc for o in self.origins}

    @property
    def url(self) -> str:
        return f"{self.link}/start?token={self.token}"


class Handler(BaseHTTPRequestHandler):
    server: Server
    protocol_version = "HTTP/1.1"
    timeout = 30
    server_version, sys_version = "marking", ""

    def log_message(self, *args) -> None:
        """Silent: the first address holds the token, and the others name titles."""

    def reply(self, status: int, body: str | bytes = b"", kind: str = "text/html; charset=utf-8", **headers: str) -> None:
        data = body.encode() if isinstance(body, str) else body
        self.send_response(status)
        for name, value in {"Content-Type": kind, "Content-Length": str(len(data)), "Content-Security-Policy": CSP,
                            "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Cache-Control": "no-store",
                            # Not no-referrer: browsers would then send "Origin: null" with our own forms.
                            "Referrer-Policy": "same-origin", **{k.replace("_", "-"): v for k, v in headers.items()},
                            }.items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def go(self, where: str) -> None:
        self.reply(303, Location=where)

    def handle_safely(self, work) -> None:
        try:
            if self.headers.get("Host", "").lower() not in self.server.hosts:
                raise Refused(421, "Unknown host name.")
            work()
        except (Refused, ValueError, OSError) as exc:
            if isinstance(exc, (BrokenPipeError, ConnectionError, TimeoutError)):
                self.close_connection = True
                return
            status = exc.status if isinstance(exc, Refused) else 400 if isinstance(exc, ValueError) else 500
            text = exc.message if isinstance(exc, Refused) else f"Nothing was saved: {exc}" \
                if isinstance(exc, (TestSetError, OSError)) else "That address or form couldn't be read."
            self.close_connection = True  # an unread body mustn't be taken for the next request
            self.reply(status, self.server.pages.shell("Not possible", f"<div class='card bad'>{escape(text)}</div>"
                                                       "<p><a href=/>All titles</a></p>"), Connection="close")

    def check_session(self) -> None:
        try:
            found = SimpleCookie(self.headers.get("Cookie", "")).get("marking")
        except CookieError:
            found = None
        if found is None or not hmac.compare_digest(found.value.encode(), self.server.cookie.encode()):
            raise Refused(403, "Open the link that the command printed. It works once; start the command again for "
                               "a new one.")

    def do_GET(self) -> None:
        self.handle_safely(self.get)

    def get(self) -> None:
        url = urlsplit(self.path)
        ask = {k: v[0] for k, v in parse_qs(url.query).items()}
        pages, desk = self.server.pages, self.server.desk
        if url.path == "/start":
            with desk.lock:
                token = self.server.token
                if token is None or not hmac.compare_digest(ask.get("token", "").encode(), token.encode()):
                    raise Refused(403, "This link has been used or isn't right. Start the command again for a new one.")
                self.server.token = None
            secure = "; Secure" if self.server.link.startswith("https:") else ""
            # Lax, not Strict: a Strict cookie isn't sent when the link was opened from another app or site.
            self.reply(303, Location="/", Set_Cookie=f"marking={self.server.cookie}; HttpOnly; SameSite=Lax; Path=/{secure}")
            return
        self.check_session()
        if url.path in FILES:
            kind, name = FILES[url.path]
            self.reply(200, (HERE / name).read_bytes(), kind)
        elif url.path == "/":
            self.reply(200, pages.home())
        elif url.path in ("/title", "/word", "/sentence", "/listen"):
            title = desk.title(ask.get("t", ""))
            if url.path == "/title":
                self.reply(200, pages.title(title))
            elif url.path == "/word":
                self.reply(200, pages.word(title, title.mark(ask.get("m", ""))))
            else:
                title, edit = desk._edit(ask.get("t", ""), ask.get("e", ""))
                self.reply(200, pages.cut(title, edit, url.path == "/listen"))
        else:
            raise Refused(404, "No such page.")

    def do_POST(self) -> None:
        self.handle_safely(self.post)

    def post(self) -> None:
        self.check_session()
        if self.headers.get("Origin", "").lower() not in self.server.origins:
            raise Refused(403, "This didn't come from the marking page.")
        length = self.headers.get("Content-Length", "")
        if not re.fullmatch(r"\d{1,9}", length, re.ASCII) or int(length) > MAX_BODY:
            raise Refused(413, "Too much data.")
        try:
            sent = {k: v[0] for k, v in parse_qs(self.rfile.read(int(length)).decode("utf-8"),
                                                 keep_blank_values=True, max_num_fields=20).items()}
        except ValueError:
            raise Refused(400, "That form couldn't be read.") from None
        if not hmac.compare_digest(sent.get("csrf", "").encode(), self.server.pages.csrf.encode()):
            raise Refused(403, "This page is out of date. Go back and reload it.")
        desk, path, key = self.server.desk, urlsplit(self.path).path, sent.get("t", "")
        if path == "/undo":
            self.go(desk.undo())
        elif path == "/word":
            desk.answer(key, sent.get("m", ""), sent.get("answer", ""), sent.get("ambiguous") == "1", sent.get("same") == "1")
            title = desk.title(key)
            nxt = after(title.marks, sent["m"], title.unmarked)
            self.go(f"/word?{urlencode({'t': key, 'm': nxt})}" if nxt else f"/title?t={key}")
        elif path == "/add":
            desk.add(key, sent.get("when", ""), sent.get("text", ""), sent.get("category", ""))
            self.go(f"/title?t={key}")
        elif path == "/count-done":
            desk.count_done(key, sent.get("done") == "1")
            self.go(f"/title?t={key}")
        elif path == "/sentence":
            if sent.get("ok") not in ("", "1"):
                raise Refused(400, "Choose yes or no.")
            desk.sense(key, sent.get("e", ""), sent["ok"] == "1")
            title = desk.title(key)
            nxt = after(title.edits, sent["e"], [e for e in title.edits if e.sense is None])
            self.go(f"/sentence?{urlencode({'t': key, 'e': nxt})}" if nxt else f"/title?t={key}")
        elif path == "/listen":
            score = sent.get("score", "")
            desk.rate(key, sent.get("e", ""), int(score) if score in "12345" and len(score) == 1 else 0)
            title = desk.title(key)
            nxt = after(title.edits, sent["e"], [e for e in title.edits if desk.who not in e.ratings])
            self.go(f"/listen?{urlencode({'t': key, 'e': nxt})}" if nxt else f"/title?t={key}")
        else:
            raise Refused(404, "No such page.")
