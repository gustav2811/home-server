"""The test set: what people decided, kept on disk in the private state folder and never in the repo.

One JSON file per title under <state_dir>/testset/titles, next to a copy of the transcript the marks were made
from. A title is either "design" (used to work out changes) or "held-back" (only ever used to judge them), and
that never changes. Two rules are enforced on every load and save:

- a held-back title's truth comes from people, never from the weekly reviewer;
- `design_material()` is the only helper for whoever designs a change, and it never returns a held-back title.

A title is recognised by its file as well as its path, because files get renamed and an AVI becomes an MKV. Everything
that reads, changes and saves does so under `locked()`, a file lock, so the marking page and the commands can run at
the same time.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import math
import os
import threading
import time
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any, Iterator

from contract.config import digest, normalise
from contract.record import (EPISODE, FILM, GROUPS, INNOCENT, KEEP, REMOVE, SINCERE, STORY, STORY_GROUPS, ContractError,
                             Fingerprint, Store, TitleRecord, Transcript, relative_title, to_dict, write_json)

from . import dialogue

SCHEMA = 1
DESIGN, HELD_BACK = "design", "held-back"
OWNER, PERSON, REVIEWER = "owner", "person", "reviewer"
PEOPLE = (OWNER, PERSON)
RANK = {None: 0, REVIEWER: 1, PERSON: 2, OWNER: 3}  # who overrules whom
ORIGINS = ("wide-search", "hand-count", "system", "report", "weekly-review", "disagreement")
HOWS = ("listed", "misheard", "contains", "part", "near", "masked", "added")  # how a word came to be on the page
SLACK = 1.0          # seconds a mark and a detection may lie apart
ROUGH_SLACK = 3.0    # for times noted by hand


class TestSetError(ValueError):
    __test__ = False


@dataclass
class Mark:
    """One spoken word or phrase, and what a person (or the reviewer) says should happen to it."""
    id: str
    start: float
    end: float
    text: str
    category: str
    origin: str
    how: str = "listed"
    slack: float = SLACK
    verdict: str | None = None      # remove, keep, or None while nobody has marked it
    keep_kind: str | None = None    # story means: the owner says yes to leaving this strong word in
    ambiguous: bool = False         # a close call; the judge is measured on these
    judged_by: str | None = None
    judged_at: str | None = None


@dataclass
class Edit:
    """One cut as a version made it: does the sentence still work, and how did it sound?"""
    id: str
    version: str
    start: float
    end: float
    before: str
    after: str
    sense: bool | None = None
    sense_by: str | None = None
    ratings: dict[str, int] = field(default_factory=dict)  # listener -> 1 to 5


@dataclass
class TestTitle:
    __test__ = False
    title: str
    kind: str
    role: str
    source: Fingerprint
    duration: float
    m1: bool = False                # one of the five hand-counted titles
    count_done: bool = False        # a person listened to the end and noted every listed word
    searched: str | None = None     # digest of the transcript the wide search covered
    marks: list[Mark] = field(default_factory=list)
    edits: list[Edit] = field(default_factory=list)
    schema: int = SCHEMA

    @property
    def unmarked(self) -> list[Mark]:
        return [m for m in self.marks if m.verdict is None]

    def mark(self, mark_id: str) -> Mark:
        for m in self.marks:
            if m.id == mark_id:
                return m
        raise TestSetError(f"no such word: {mark_id!r}")

    def problems(self) -> list[str]:
        """Why this title's truth isn't complete yet."""
        out = []
        if self.role == HELD_BACK and self.searched is None:
            out.append("no wide search done")
        if self.m1 and not self.count_done:
            out.append("the hand count isn't finished")
        if self.unmarked:
            out.append(f"{len(self.unmarked)} of {len(self.marks)} words not marked")
        return out

    def validate(self) -> None:
        def need(ok: bool, what: str) -> None:
            if not ok:
                raise TestSetError(f"{self.title}: {what}")

        relative_title(self.title)
        need(self.kind in (FILM, EPISODE), "bad kind")
        need(self.role in (DESIGN, HELD_BACK), "bad role")
        need(_number(self.duration) and self.duration >= 0, "bad duration")
        need(type(self.m1) is bool and type(self.count_done) is bool, "m1 and count_done are true or false")
        need(not (self.m1 and self.role == HELD_BACK), "a hand-counted M1 title can't be held back too")
        need(self.searched is None or isinstance(self.searched, str), "bad searched")
        need(len({m.id for m in self.marks}) == len(self.marks), "duplicate mark ids")
        need(len({e.id for e in self.edits}) == len(self.edits), "duplicate edit ids")
        for m in self.marks:
            at = f"mark {m.id}: "
            need(isinstance(m.id, str) and isinstance(m.text, str) and bool(m.text.strip()), at + "no text")
            need(all(_number(x) for x in (m.start, m.end, m.slack)) and m.end >= m.start >= 0 and m.slack >= 0,
                 at + "bad times")
            need(m.category in GROUPS and m.origin in ORIGINS and m.how in HOWS, at + "bad category or origin")
            need(m.verdict in (None, REMOVE, KEEP) and type(m.ambiguous) is bool, at + "bad verdict")
            need((m.verdict is None) == (m.judged_by is None) and m.judged_by in RANK, at + "a verdict needs its judge")
            need(m.keep_kind in ((STORY, SINCERE, INNOCENT) if m.verdict == KEEP else (None,)), at + "bad keep_kind")
            need(m.keep_kind != STORY or m.category in STORY_GROUPS, at + "that group can't be a story moment")
            need(m.judged_at is None or isinstance(m.judged_at, str), at + "bad judged_at")
            need(self.role != HELD_BACK or (m.judged_by != REVIEWER and m.origin != "weekly-review"),
                 at + "only people may judge a held-back title")
        for e in self.edits:
            at = f"edit {e.id}: "
            need(all(isinstance(x, str) for x in (e.id, e.version, e.before, e.after)), at + "bad text")
            need(_number(e.start) and _number(e.end) and e.end >= e.start >= 0, at + "bad times")
            need(e.sense in (None, True, False) and (e.sense is None) == (e.sense_by is None) and e.sense_by in RANK,
                 at + "bad sentence mark")
            need(self.role != HELD_BACK or e.sense_by != REVIEWER, at + "only people may judge a held-back title")
            need(isinstance(e.ratings, dict) and all(who in PEOPLE and type(n) is int and 1 <= n <= 5
                                                     for who, n in e.ratings.items()), at + "ratings are 1 to 5")


def _number(x: Any) -> bool:
    return type(x) in (int, float) and math.isfinite(x)


def build(cls: type, data: Any, nested: dict[str, type] | None = None) -> Any:
    """A dataclass from JSON; unknown or missing fields are an error."""
    if not isinstance(data, dict):
        raise TestSetError(f"{cls.__name__} must be an object")
    if unknown := set(data) - {f.name for f in fields(cls)}:
        raise TestSetError(f"unknown {cls.__name__} fields: {sorted(unknown)}")
    out = dict(data)
    for key, kind in (nested or {}).items():
        if isinstance(out.get(key), list):
            out[key] = [build(kind, v) for v in out[key]]
        elif out.get(key) is not None:
            out[key] = build(kind, out[key])
    try:
        return cls(**out)
    except TypeError as exc:
        raise TestSetError(str(exc)) from None


def load_title(data: Any) -> TestTitle:
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise TestSetError(f"unsupported test set schema {data.get('schema') if isinstance(data, dict) else None!r}")
    if not isinstance(data.get("marks"), list) or not isinstance(data.get("edits"), list):
        raise TestSetError("marks and edits must be lists")
    title = build(TestTitle, data, {"source": Fingerprint, "marks": Mark, "edits": Edit})
    if not isinstance(title.source, Fingerprint):
        raise TestSetError("a test title needs the fingerprint of its file")
    try:
        title.validate()
    except ContractError as exc:
        raise TestSetError(str(exc)) from None
    return title


def file_id(mark: Fingerprint) -> tuple[int, str]:
    return mark.size, mark.sampled


def same_place(mark: Mark, start: float, end: float, text: str) -> float | None:
    """How far apart a mark and a word are, or None if they aren't one spoken word. Being close isn't enough: in
    "banana banana" there are two."""
    if not same_text(mark.text, text):
        return None
    shorter = min(mark.end - mark.start, end - start)
    together = dialogue.overlap(mark.start, mark.end, start, end)
    if together < shorter / 2 or (together == 0 and max(mark.start - end, start - mark.end) > 0):
        return None
    return abs(mark.start - start) + abs(mark.end - end)


@dataclass
class Known:
    """Everything a test title has been called, and every file it has been."""
    title: "TestTitle"
    names: set[str]
    files: set[tuple[int, str]]


def same_text(a: str, b: str) -> bool:
    """The same spoken word, allowing for a phrase against one of its words and for small spelling differences."""
    from difflib import SequenceMatcher
    a, b = normalise(a), normalise(b)
    if not a or not b:
        return False
    short, long = sorted((a.split(), b.split()), key=len)
    return a == b or set(short) <= set(long) or SequenceMatcher(None, a, b).ratio() >= 0.8


class TestSet:
    __test__ = False

    def __init__(self, state_dir: str | Path):
        self.root = Path(state_dir) / "testset"
        self.store = Store(self.root)  # its own copy of each transcript, so the marks keep their context
        self.library = Store(state_dir)  # the finished titles' records, which know about renames
        self._records: tuple[int, list[TitleRecord]] | None = None
        self._guard, self._depth, self._fd = threading.RLock(), 0, -1

    @contextlib.contextmanager
    def locked(self) -> Iterator[None]:
        """Holds the test set against other threads and other processes. May be nested."""
        with self._guard:
            if not self._depth:
                self.root.mkdir(parents=True, exist_ok=True)
                os.chmod(self.root, 0o700)
                self._fd = os.open(self.root / ".lock", os.O_RDWR | os.O_CREAT, 0o600)
                fcntl.flock(self._fd, fcntl.LOCK_EX)
            self._depth += 1
            try:
                yield
            finally:
                self._depth -= 1
                if not self._depth:
                    os.close(self._fd)  # releases the lock

    # ---------- which title is this? ----------

    def _finished(self) -> list[TitleRecord]:
        """The library's records, read again only when that folder has changed."""
        try:
            stamp = os.stat(self.library.root / "records").st_mtime_ns
        except FileNotFoundError:
            return []
        if self._records is None or self._records[0] != stamp:
            found = list(self.library.all())
            if time.time_ns() - stamp < 1_000_000_000:  # too fresh: another write could share this timestamp
                return found
            self._records = stamp, found
        return self._records[1]

    def known(self) -> list[Known]:
        out, records = [], self._finished()
        for t in self.all():
            k = Known(t, {t.title}, {file_id(t.source)})
            grew = True
            while grew:  # a rename after a rename
                size = len(k.names) + len(k.files)
                for r in records:
                    names = {r.title, r.previous_title} - {None}
                    files = {file_id(f) for f in (r.source, r.output) if f}
                    if k.names & names or k.files & files:
                        k.names |= names
                        k.files |= files
                grew = len(k.names) + len(k.files) > size
            out.append(k)
        return out

    def identify(self, title: str, *files: Fingerprint | None, previous: str | None = None) -> list[Known]:
        """The test titles that this path, earlier path or file belongs to."""
        names, ids = {title, previous} - {None}, {file_id(f) for f in files if f}
        return [k for k in self.known() if k.names & names or k.files & ids]

    def _became(self, title: TestTitle) -> set[tuple[int, str]]:
        """The marked file and what the job made of it, by fingerprint alone. Narrower than `known()`, on purpose: an
        upgrade under the same name must stay just as secret, but its times don't fit the marks."""
        files, size = {file_id(title.source)}, 0
        while len(files) > size:
            size = len(files)
            for r in self._finished():
                linked = {file_id(f) for f in (r.source, r.output) if f}
                if files & linked:
                    files |= linked
        return files

    def is_file(self, title: TestTitle, source: Fingerprint) -> bool:
        """Whether this is the file that was marked, or what became of it."""
        return file_id(source) == file_id(title.source) or file_id(source) in self._became(title)

    def is_replaced(self, title: str, source: Fingerprint) -> bool:
        """Whether the test set holds this title as another file, so that no new verdict fits its times."""
        return any(not self.is_file(k.title, source) for k in self.identify(title, source))

    def in_run(self, title: TestTitle, run: Any) -> Any:
        """What a run did with this title, also after a rename. May be another file under the same name if the run
        has nothing better, so check `is_file`."""
        here = run.titles.get(title.title)
        if here is not None and file_id(here.source) == file_id(title.source):
            return here
        files = self._became(title)
        if here is not None and file_id(here.source) in files:
            return here
        return next((t for _, t in sorted(run.titles.items()) if file_id(t.source) in files), here)

    def conflicts(self) -> list[str]:
        """Files that are both design material and held back. Only a rename noticed later can cause this."""
        every = self.known()
        return [f"{a.title.title} and {b.title.title}" for a in every for b in every
                if a.title.role == DESIGN and b.title.role == HELD_BACK and (a.names & b.names or a.files & b.files)]

    def _path(self, title: str) -> Path:
        return self.root / "titles" / f"{Store.key(title)}.json"

    def _read(self, path: Path) -> TestTitle:
        try:
            title = load_title(json.loads(path.read_text(encoding="utf-8")))
        except (ValueError, TypeError) as exc:
            raise TestSetError(f"{path.name}: {exc}") from None
        if path != self._path(title.title):
            raise TestSetError(f"{path.name} holds another title: {title.title}")
        return title

    def load(self, title: str) -> TestTitle | None:
        path = self._path(title)
        return self._read(path) if path.exists() else None

    def by_key(self, key: str) -> TestTitle | None:
        for path in (self.root / "titles").glob("*.json"):
            if path.stem == key:
                return self._read(path)
        return None

    def save(self, title: TestTitle) -> None:
        """Atomic and durable. Refuses to move a title between design and held-back. Hold `locked()` from the load on."""
        title.marks.sort(key=lambda m: (m.start, m.end, m.id))
        title.edits.sort(key=lambda e: (e.start, e.end, e.id))
        title.validate()
        with self.locked():
            before = self.load(title.title)
            if before and before.role != title.role:
                raise TestSetError(f"{title.title} is {before.role}, and that never changes")
            write_json(self._path(title.title), to_dict(title))

    def all(self) -> Iterator[TestTitle]:
        """Every title, in a fixed order. For scoring and marking; never hand this to whoever designs a change."""
        yield from sorted((self._read(p) for p in (self.root / "titles").glob("*.json")), key=lambda t: t.title)

    def is_held_back(self, title: str, *files: Fingerprint | None, previous: str | None = None) -> bool:
        return any(k.title.role == HELD_BACK for k in self.identify(title, *files, previous=previous))

    def is_held_back_record(self, record: TitleRecord) -> bool:
        return self.is_held_back(record.title, record.source, record.output, previous=record.previous_title)

    def design_material(self) -> list[dict]:
        """Every judged design case with its dialogue. Held-back titles aren't in here, not even by name."""
        out, every = [], self.known()
        secret = [k for k in every if k.title.role == HELD_BACK]
        for k in every:
            title = k.title
            if title.role != DESIGN or any(k.names & s.names or k.files & s.files for s in secret):
                continue
            script = self.store.load_transcript(title.title)
            for m in title.marks:
                if m.verdict is None:
                    continue
                case = {k: getattr(m, k) for k in ("text", "category", "verdict", "keep_kind", "ambiguous", "origin",
                                                   "judged_by", "start", "end")}
                context = []
                if script:
                    parts = dialogue.around(script, dialogue.at(script, m.start, m.end), 2)
                    context = [dialogue.text(line) for part in parts for line in part]
                out.append({"title": title.title, **case, "context": context})
        return out

    def digest(self) -> str:
        return digest([to_dict(t) for t in self.all()])

    # ---------- adding ----------

    def add_title(self, transcript: Transcript, role: str, m1: bool = False) -> TestTitle:
        """Adds a title, or returns the existing one after checking that it is the same file and role. A renamed file
        gives the title it was added as, so look at the result's own name."""
        with self.locked():
            same = self.identify(transcript.title, transcript.source)
            for k in same:
                if k.title.role != role:
                    raise TestSetError(f"{transcript.title} is already {k.title.role}, as {k.title.title}")
            if same:
                k = next((k for k in same if k.title.title == transcript.title), same[0])
                if not self.is_file(k.title, transcript.source):
                    raise TestSetError(f"{k.title.title}: the file has changed since it was marked, so its times may "
                                       "not fit")
                if m1 and not k.title.m1:
                    k.title.m1 = True
                    self.save(k.title)
                return k.title
            new = TestTitle(transcript.title, transcript.kind, role, transcript.source, float(transcript.duration), m1)
            self.save(new)
            self.store.save_transcript(transcript)
            return new

    @staticmethod
    def find(title: TestTitle, start: float, end: float, text: str) -> Mark | None:
        """The existing mark for this spoken word, if there is one."""
        near = [(apart, m.id, m) for m in title.marks if (apart := same_place(m, start, end, text)) is not None]
        return min(near, default=(0, "", None))[2]

    @staticmethod
    def new_id(items: list, letter: str) -> str:
        return letter + str(1 + max((int(x.id[1:]) for x in items if x.id[1:].isdigit()), default=-1))

    def add_case(self, transcript: Transcript, start: float, end: float, text: str, category: str, verdict: str,
                 judged_by: str, origin: str, keep_kind: str | None = None, ambiguous: bool = False,
                 when: str | None = None) -> bool:
        """A verdict becomes a permanent test case. A title that isn't in the set yet joins as design.
        A lower-ranked judge never overrules a higher one; returns whether the verdict was taken."""
        with self.locked():
            held = self.is_held_back(transcript.title, transcript.source)
            if held and judged_by not in PEOPLE:
                raise TestSetError(f"{transcript.title} is held back: only people may judge it")
            title = self.add_title(transcript, HELD_BACK if held else DESIGN)
            found = self.find(title, start, end, text)
            if found and RANK[judged_by] < RANK[found.judged_by]:
                return False
            if found is None:
                found = Mark(self.new_id(title.marks, "m"), float(start), float(end), text, category, origin, "added")
                title.marks.append(found)
            found.verdict, found.judged_by, found.judged_at = verdict, judged_by, when
            found.keep_kind, found.ambiguous = keep_kind if verdict == KEEP else None, ambiguous
            self.save(title)
            return True

    def add_unmarked(self, name: str, words: list[dict], origin: str) -> int:
        """Queues words for marking: dicts with start, end, text, category and optionally how and slack.
        Words that already have a mark are left alone, so this can be repeated. One mark stands for one word: two
        words from the same list never share one."""
        with self.locked():
            title = self.load(name)
            if title is None:
                raise TestSetError(f"{name} isn't in the test set")
            words = sorted(words, key=lambda w: (w["start"], w["end"], w["text"]))
            pairs = sorted((apart, n, m.id) for n, w in enumerate(words) for m in title.marks
                           if (apart := same_place(m, w["start"], w["end"], w["text"])) is not None)
            have: dict[int, str] = {}
            for _, n, mark_id in pairs:
                if n not in have and mark_id not in have.values():
                    have[n] = mark_id
            new = [w for n, w in enumerate(words) if n not in have]
            for w in new:
                title.marks.append(Mark(self.new_id(title.marks, "m"), float(w["start"]), float(w["end"]), w["text"],
                                        w["category"], origin, w.get("how", "listed"), w.get("slack", SLACK)))
            self.save(title)
            return len(new)
