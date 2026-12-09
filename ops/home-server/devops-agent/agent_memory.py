"""Agent memory: notes an agent keeps about the things it works with. One feature, shared by the house's agents
(Kino now; Marvin can move his house notes onto it); every agent has its own store, so nothing is shared between them.

Each note is about a subject: a kind the agent defines (Kino: viewer, title, creator, house; Marvin could use service,
host, house) and an id within it. Notes come from two sources, treated differently, after "Components of agent memory"
(a wrong note is trusted in every later run, and a hostile one is worse):

  owner  the owner's own words. Permanent until the owner forgets them; the agent follows them and can't remove them.
  agent  the agent's observations, each with the evidence it checked. They fade after `fade_days` unless the agent
         confirms them with fresh evidence, and the agent may unlearn its own. Two review policies:
           review="after"   kept at once; the owner sees each new one (with Forget) and can drop it later   (Kino)
           review="before"  proposed; only kept when the owner taps Keep                                    (Marvin's house notes)

An equal note about the same subject is never stored twice: it confirms the existing one. Notes are meant to be
surfaced where they matter (a viewer's history, a service's logs), not injected into every prompt; `index()` gives the
cheap overview first and `about()` the details (progressive disclosure).

Pure storage: no network, no model calls. The caller validates subjects and decides when to surface notes.
"""
import re
import sqlite3
import time

DAY = 86400
STATUSES = ("proposed", "active", "faded", "retired", "forgotten", "discarded")


class Refused(Exception):
    pass


def norm(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", " ".join((text or "").lower().split()))


class Memory:
    def __init__(self, kinds: tuple[str, ...], *, table: str = "memory", review: str = "after", fade_days: int = 30,
                 per_subject: int = 12, total: int = 300, max_text: int = 300,
                 owner_label: str = "owner (their words: follow them)", agent_label: str = "you (observation)"):
        if review not in ("after", "before"):
            raise ValueError("review is 'after' or 'before'")
        if not re.fullmatch(r"[a-z_]{1,40}", table):
            raise ValueError("bad table name")
        self.kinds, self.table, self.review = tuple(kinds), table, review
        self.fade_days, self.per_subject, self.total, self.max_text = fade_days, per_subject, total, max_text
        self.owner_label, self.agent_label = owner_label, agent_label

    # ----- schema -----
    def ensure(self, conn: sqlite3.Connection) -> None:
        conn.executescript(f"""
CREATE TABLE IF NOT EXISTS {self.table} (id INTEGER PRIMARY KEY, kind TEXT NOT NULL, subject TEXT NOT NULL, name TEXT,
  text TEXT NOT NULL, source TEXT NOT NULL, evidence TEXT, created REAL NOT NULL, confirmed REAL NOT NULL,
  confirmations INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'active', run TEXT, decided REAL);
CREATE INDEX IF NOT EXISTS {self.table}_subject ON {self.table}(kind, subject, status);""")

    def _row(self, conn, note_id: int) -> dict | None:
        conn.row_factory = sqlite3.Row
        r = conn.execute(f"SELECT * FROM {self.table} WHERE id=?", (note_id,)).fetchone()
        return dict(r) if r else None

    # ----- reading -----
    def fade(self, conn, now: float | None = None) -> int:
        cur = conn.execute(f"UPDATE {self.table} SET status='faded' WHERE source='agent' AND status='active' AND confirmed < ?",
                           ((now or time.time()) - self.fade_days * DAY,))
        conn.commit()
        return cur.rowcount

    def rows(self, conn, kind: str | None = None, subject: str | None = None, status: str = "active",
             now: float | None = None) -> list[dict]:
        self.fade(conn, now)
        conn.row_factory = sqlite3.Row
        sql, args = f"SELECT * FROM {self.table} WHERE status=?", [status]
        if kind:
            sql, args = sql + " AND kind=?", args + [kind]
        if subject is not None:
            sql, args = sql + " AND subject=?", args + [subject]
        return [dict(r) for r in conn.execute(sql + " ORDER BY source='agent', confirmed DESC", args)]

    def view(self, r: dict, now: float | None = None) -> dict:
        now = now or time.time()
        out = {"note_id": r["id"], "about": r["name"] or r["kind"], "note": r["text"],
               "source": self.owner_label if r["source"] == "owner" else self.agent_label}
        if r["source"] == "agent":
            out.update({"evidence": r["evidence"], "confirmed": r["confirmations"],
                        "fades_in_days": max(0, round((r["confirmed"] + self.fade_days * DAY - now) / DAY))})
        return out

    def about(self, conn, kind: str, subject: str) -> list[dict]:
        return [self.view(r) for r in self.rows(conn, kind, subject)]

    def index(self, conn, kind: str | None = None) -> list[dict]:
        """The cheap overview: which subjects have notes, and how many of each source."""
        subjects: dict[tuple, dict] = {}
        for r in self.rows(conn, kind):
            entry = subjects.setdefault((r["kind"], r["subject"]), {"kind": r["kind"], "id": r["subject"], "name": r["name"],
                                                                    "owner": 0, "agent": 0})
            entry[r["source"]] += 1
        return sorted(subjects.values(), key=lambda e: -(e["owner"] + e["agent"]))

    def fading(self, conn, within_days: int, now: float | None = None) -> list[dict]:
        now = now or time.time()
        return [r for r in self.rows(conn, now=now) if r["source"] == "agent" and r["confirmed"] < now - (self.fade_days - within_days) * DAY]

    # ----- writing -----
    def add(self, conn, kind: str, subject: str, name: str, text: str, source: str, evidence: str = "",
            run: str | None = None, now: float | None = None) -> tuple[int, bool]:
        """Store a note, or confirm an equal one about the same subject. Returns (id, new)."""
        if kind not in self.kinds:
            raise Refused(f"kind is one of {', '.join(self.kinds)}")
        if source not in ("owner", "agent"):
            raise Refused("source is owner or agent")
        text = " ".join((text or "").split())[: self.max_text]
        if not text:
            raise Refused("empty note")
        if source == "agent" and len((evidence or "").strip()) < 12:
            raise Refused("say how you verified it (which tool showed what)")
        now = now or time.time()
        live = self.rows(conn, kind, subject, now=now) + (self.rows(conn, kind, subject, "proposed", now) if source == "agent" else [])
        for r in live:
            if norm(r["text"]) == norm(text):
                if source == "owner" and r["source"] == "agent":  # the owner says what the agent noticed: now it's theirs
                    conn.execute(f"UPDATE {self.table} SET source='owner', evidence=NULL, status='active', confirmed=? WHERE id=?", (now, r["id"]))
                else:
                    conn.execute(f"UPDATE {self.table} SET confirmed=?, confirmations=confirmations+1, evidence=COALESCE(?, evidence) WHERE id=?",
                                 (now, (evidence or "")[: self.max_text] or None, r["id"]))
                conn.commit()
                return r["id"], False
        if source == "agent":
            if sum(1 for r in live if r["source"] == "agent") >= self.per_subject:
                raise Refused(f"you already keep {self.per_subject} notes about {name or kind}; unlearn one that no longer holds first")
            if conn.execute(f"SELECT COUNT(*) FROM {self.table} WHERE source='agent' AND status IN ('active', 'proposed')").fetchone()[0] >= self.total:
                raise Refused("your memory is full; unlearn notes that no longer hold")
        status = "proposed" if source == "agent" and self.review == "before" else "active"
        cur = conn.execute(f"INSERT INTO {self.table}(kind, subject, name, text, source, evidence, created, confirmed, status, run) "
                           "VALUES(?,?,?,?,?,?,?,?,?,?)",
                           (kind, subject, name, text, source, (evidence or "")[: self.max_text] or None, now, now, status, run))
        conn.commit()
        return cur.lastrowid, True

    def confirm(self, conn, note_id: int, evidence: str, now: float | None = None) -> dict:
        r = self._row(conn, note_id)
        if not r or r["status"] != "active":
            raise Refused("no such active note")
        if r["source"] == "agent":
            if len((evidence or "").strip()) < 12:
                raise Refused("say what showed it again")
            conn.execute(f"UPDATE {self.table} SET confirmed=?, confirmations=confirmations+1, evidence=? WHERE id=?",
                         (now or time.time(), evidence[: self.max_text], note_id))
            conn.commit()
        return r

    def unlearn(self, conn, note_id: int, reason: str, now: float | None = None) -> dict:
        """The agent drops one of its own notes. The owner's notes are theirs."""
        r = self._row(conn, note_id)
        if not r or r["status"] not in ("active", "proposed"):
            raise Refused("no such active note")
        if r["source"] == "owner":
            raise Refused("that is the owner's note; only they can forget it (mention the conflict in your report)")
        conn.execute(f"UPDATE {self.table} SET status='retired', evidence=?, decided=? WHERE id=?",
                     (f"retired: {reason}"[: self.max_text], now or time.time(), note_id))
        conn.commit()
        return r

    # ----- the owner's taps -----
    def forget(self, conn, note_id: int, now: float | None = None) -> dict:
        """Forget any note, the owner's or the agent's. Returns the row as it was (status shows if it was already gone)."""
        r = self._row(conn, note_id)
        if not r:
            raise Refused("no such note")
        if r["status"] in ("active", "proposed"):
            conn.execute(f"UPDATE {self.table} SET status=?, decided=? WHERE id=?",
                         ("forgotten" if r["status"] == "active" else "discarded", now or time.time(), note_id))
            conn.commit()
        return r

    def keep(self, conn, note_id: int, now: float | None = None) -> dict:
        """review='before': the owner keeps a proposed note."""
        r = self._row(conn, note_id)
        if not r or r["status"] != "proposed":
            raise Refused("no such proposal")
        now = now or time.time()
        conn.execute(f"UPDATE {self.table} SET status='active', confirmed=?, decided=? WHERE id=?", (now, now, note_id))
        conn.commit()
        return r
