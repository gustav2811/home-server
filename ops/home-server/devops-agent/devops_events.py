"""Durable event inbox, follow-up timers and owner notes for the devops agent (root only).

Every reason to wake the agent becomes one row in events.db: alerts and the weekly review
(from devops_run.py), owner messages (from chat_root.py) and follow-ups the agent scheduled
(fired by the dispatcher). One worker (devops_run.py work, under the session flock) drains
the inbox, so events never race each other and a crashed run is retried once.

The worker records the run in progress in current-run.json, so `ops follow-up` and
`ops remember` know which session they belong to and whether the run was started by the owner.
"""
import json
import os
import re
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

VAR = Path(os.environ.get("DEVOPS_VAR", "/var/lib/home-server-devops"))
DB = VAR / "events.db"
CURRENT_RUN = VAR / "current-run.json"
NOTES = VAR / "owner-notes.md"

KINDS = {"alert", "weekly", "owner", "followup", "resume"}
MAX_ATTEMPTS = 2
FOLLOWUP_MIN, FOLLOWUP_MAX, FOLLOWUP_PENDING_MAX = 10, 240, 3
REASON = re.compile(r"^[\w .,:;()/'#%+-]{3,200}$")
NOTE_MAX_CHARS, NOTES_MAX_LINES = 200, 30
CURRENT_RUN_MAX_AGE = 25 * 60

SCHEMA = """
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY, kind TEXT NOT NULL, payload TEXT NOT NULL, dedup TEXT,
  status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
  created REAL NOT NULL, updated REAL NOT NULL, session TEXT, result TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS events_open_dedup ON events(dedup)
  WHERE dedup IS NOT NULL AND status IN ('pending', 'running');
CREATE INDEX IF NOT EXISTS events_status ON events(status, id);
CREATE TABLE IF NOT EXISTS timers(
  id INTEGER PRIMARY KEY, due REAL NOT NULL, session TEXT NOT NULL, notif TEXT,
  reason TEXT NOT NULL, created REAL NOT NULL, fired INTEGER NOT NULL DEFAULT 0);
"""


class Refused(Exception):
    pass


def connect() -> sqlite3.Connection:
    VAR.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DB, timeout=30, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript(SCHEMA)
    os.chmod(DB, 0o600)
    return db


@contextmanager
def opened():
    db = connect()
    try:
        yield db
    finally:
        db.close()


def enqueue(kind: str, payload: dict, dedup: str | None = None, now: float | None = None) -> int | None:
    """Add an event. Returns its id, or None if an open event with the same dedup key exists."""
    if kind not in KINDS:
        raise ValueError(kind)
    now = now or time.time()
    with opened() as db:
        try:
            cur = db.execute("INSERT INTO events(kind, payload, dedup, created, updated) VALUES (?,?,?,?,?)",
                             (kind, json.dumps(payload), dedup, now, now))
            return cur.lastrowid
        except sqlite3.IntegrityError:
            return None


def recover_stale(now: float | None = None) -> list[sqlite3.Row]:
    """Call with the session lock held: any 'running' row was left by a crashed worker.
    Retry it once; after MAX_ATTEMPTS mark it failed. Returns the rows that failed."""
    now = now or time.time()
    with opened() as db:
        rows = db.execute("SELECT * FROM events WHERE status='running'").fetchall()
        failed = []
        for r in rows:
            if r["attempts"] >= MAX_ATTEMPTS:
                db.execute("UPDATE events SET status='failed', updated=?, result=? WHERE id=?", (now, "worker crashed twice", r["id"]))
                failed.append(r)
            else:
                db.execute("UPDATE events SET status='pending', updated=? WHERE id=?", (now, r["id"]))
        return failed


def claim_next(now: float | None = None) -> list[sqlite3.Row]:
    """Claim the oldest pending event. Owner messages for the same conversation are batched
    into one run, so several quick messages get one answer. Returns [] when the inbox is empty."""
    now = now or time.time()
    with opened() as db:
        db.execute("BEGIN IMMEDIATE")
        first = db.execute("SELECT * FROM events WHERE status='pending' ORDER BY id LIMIT 1").fetchone()
        if first is None:
            db.execute("COMMIT")
            return []
        batch = [first]
        if first["kind"] == "owner":
            target = json.loads(first["payload"]).get("notif")
            for r in db.execute("SELECT * FROM events WHERE status='pending' AND kind='owner' AND id>? ORDER BY id LIMIT 9", (first["id"],)):
                if json.loads(r["payload"]).get("notif") == target:
                    batch.append(r)
        db.executemany("UPDATE events SET status='running', attempts=attempts+1, updated=? WHERE id=?", [(now, r["id"]) for r in batch])
        db.execute("COMMIT")
        return batch


def finish(ids: list[int], status: str, session: str | None = None, result: str | None = None) -> None:
    with opened() as db:
        db.executemany("UPDATE events SET status=?, session=?, result=?, updated=? WHERE id=?",
                       [(status, session, (result or "")[:500], time.time(), i) for i in ids])


def cancel_pending(reason: str) -> int:
    with opened() as db:
        return db.execute("UPDATE events SET status='cancelled', result=?, updated=? WHERE status='pending'",
                          (reason, time.time())).rowcount


def pending_count() -> int:
    with opened() as db:
        return db.execute("SELECT COUNT(*) FROM events WHERE status='pending'").fetchone()[0]


def count_since(kind: str, since: float, statuses=("done", "running")) -> int:
    with opened() as db:
        q = f"SELECT COUNT(*) FROM events WHERE kind=? AND updated>=? AND status IN ({','.join('?' * len(statuses))})"
        return db.execute(q, (kind, since, *statuses)).fetchone()[0]


def week_summary(now: float | None = None) -> dict:
    now = now or time.time()
    with opened() as db:
        rows = db.execute("SELECT kind, result FROM events WHERE updated>=? AND status='done'", (now - 7 * 86400,)).fetchall()
    out = {"alerts": 0, "resolved": 0, "unresolved": 0, "owner": 0, "followups": 0}
    for r in rows:
        if r["kind"] == "alert":
            out["alerts"] += 1
            out["resolved" if (r["result"] or "").startswith(("RESOLVED", "NO-ACTION")) else "unresolved"] += 1
        elif r["kind"] == "owner":
            out["owner"] += 1
        elif r["kind"] == "followup":
            out["followups"] += 1
    return out


# ---------- the run in progress ----------

def set_current_run(session: str, kind: str) -> None:
    tmp = CURRENT_RUN.with_suffix(".tmp")
    tmp.write_text(json.dumps({"session": session, "kind": kind, "started": time.time()}))
    tmp.replace(CURRENT_RUN)


def clear_current_run() -> None:
    CURRENT_RUN.unlink(missing_ok=True)


def current_run(now: float | None = None) -> dict | None:
    try:
        run = json.loads(CURRENT_RUN.read_text())
    except (OSError, ValueError):
        return None
    if (now or time.time()) - float(run.get("started", 0)) > CURRENT_RUN_MAX_AGE:
        return None
    return run


# ---------- follow-up timers ----------

def add_followup(minutes: str, reason: str, now: float | None = None) -> str:
    """Schedule a follow-up for the session in progress (called by `ops follow-up`)."""
    now = now or time.time()
    run = current_run(now)
    if run is None:
        raise Refused("no agent run in progress")
    if not minutes.isdigit() or not FOLLOWUP_MIN <= int(minutes) <= FOLLOWUP_MAX:
        raise Refused(f"minutes must be {FOLLOWUP_MIN} to {FOLLOWUP_MAX}")
    if not REASON.fullmatch(reason):
        raise Refused("reason must be 3 to 200 plain characters")
    with opened() as db:
        if db.execute("SELECT COUNT(*) FROM timers WHERE fired=0").fetchone()[0] >= FOLLOWUP_PENDING_MAX:
            raise Refused(f"at most {FOLLOWUP_PENDING_MAX} follow-ups may be pending")
        db.execute("INSERT INTO timers(due, session, reason, created) VALUES (?,?,?,?)",
                   (now + int(minutes) * 60, run["session"], reason, now))
    return time.strftime("%H:%M", time.localtime(now + int(minutes) * 60))


def attach_notif(session: str, notif: str) -> None:
    """After a run: follow-ups it scheduled will answer in the thread of the notification it produced."""
    with opened() as db:
        db.execute("UPDATE timers SET notif=? WHERE session=? AND notif IS NULL AND fired=0", (notif, session))


def fire_due_timers(now: float | None = None) -> int:
    now = now or time.time()
    with opened() as db:
        due = db.execute("SELECT * FROM timers WHERE fired=0 AND due<=?", (now,)).fetchall()
        for t in due:
            db.execute("UPDATE timers SET fired=1 WHERE id=?", (t["id"],))
    for t in due:
        enqueue("followup", {"session": t["session"], "notif": t["notif"], "reason": t["reason"]}, dedup=f"timer-{t['id']}", now=now)
    return len(due)


# ---------- owner notes ----------

def read_notes() -> list[str]:
    try:
        return [line for line in NOTES.read_text().splitlines() if line.strip()][:NOTES_MAX_LINES]
    except OSError:
        return []


def write_notes(lines: list[str]) -> None:
    tmp = NOTES.with_suffix(".tmp")
    tmp.write_text("".join(f"{line}\n" for line in lines))
    os.chmod(tmp, 0o644)
    tmp.replace(NOTES)


def remember(text: str) -> int:
    """Append an owner note (called by `ops remember`). Only during runs the owner started:
    an alert run reading hostile logs must never be able to plant a lasting instruction."""
    run = current_run()
    if run is None or run.get("kind") != "owner":
        raise Refused("notes can only be written while answering an owner message")
    text = " ".join(text.split())
    if not 3 <= len(text) <= NOTE_MAX_CHARS or any(ord(c) < 32 for c in text):
        raise Refused(f"a note must be 3 to {NOTE_MAX_CHARS} plain characters")
    lines = read_notes()
    if len(lines) >= NOTES_MAX_LINES:
        raise Refused(f"notes are full ({NOTES_MAX_LINES} lines); ask the owner which to forget")
    write_notes(lines + [text])
    return len(lines) + 1


def forget_note(number: str) -> str:
    run = current_run()
    if run is None or run.get("kind") != "owner":
        raise Refused("notes can only be changed while answering an owner message")
    lines = read_notes()
    if not number.isdigit() or not 1 <= int(number) <= len(lines):
        raise Refused(f"note number must be 1 to {len(lines)}")
    removed = lines.pop(int(number) - 1)
    write_notes(lines)
    return removed
