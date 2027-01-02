"""The per-title record, the saved transcript, and the file fingerprint.

Times are seconds from the start of the file, as floats. All paths in records are relative to the library
root, so a record means the same inside and outside a container.
"""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, Iterator

SCHEMA = 1

# Word groups (section 3). Groups that aren't listed in the word list file are never flagged.
STRONG, SLUR, CRUDE, BLASPHEMY = "strong", "slur", "crude", "blasphemy"
GROUPS = (STRONG, SLUR, CRUDE, BLASPHEMY)
STORY_GROUPS = (STRONG, SLUR)  # the only groups a key story moment may keep
SINCERE_GROUPS = (BLASPHEMY,)  # kept when sincere
INNOCENT_GROUPS = (CRUDE,)     # kept when the meaning is innocent

REMOVE, KEEP = "remove", "keep"
STORY, SINCERE, INNOCENT = "story", "sincere", "innocent"  # why a word was kept

# Where a flagged word came from.
SUBTITLE, ASR, BOTH, MANUAL, SELF_CHECK = "subtitle", "asr", "both", "manual", "self-check"

FILM, EPISODE = "film", "episode"

# Title status.
PROCESSING = "processing"          # hidden
READY = "ready"                    # the file carries the clean track
NOTHING = "nothing-to-remove"      # no clean track needed
HELD = "held"                      # hidden until the owner releases it; see hold_reason
RELEASED = "released"              # the owner released a held title as it is
FAILED = "failed"                  # hidden; original untouched
SHOWABLE = (READY, NOTHING, RELEASED)


class ContractError(ValueError):
    pass


# ---------- fingerprint ----------

_BLOCK = 64 * 1024
_SAMPLES = 16


@dataclass(frozen=True)
class Fingerprint:
    """Identifies one exact file. `sampled` is a hash of the size plus the first and last MiB and 16 spread
    blocks: cheap enough to recheck often. `sha256` is the full hash, set by whoever read the whole file."""
    size: int
    sampled: str
    sha256: str | None = None

    @classmethod
    def of(cls, path: str | Path, full: bool = False) -> "Fingerprint":
        with open(path, "rb") as fh:
            size = os.fstat(fh.fileno()).st_size
            digest = hashlib.sha256(str(size).encode())
            mib = 1024 * 1024
            offsets = [(0, mib), (max(0, size - mib), mib)]
            offsets += [(size * i // (_SAMPLES + 1), _BLOCK) for i in range(1, _SAMPLES + 1)]
            for offset, length in offsets:
                fh.seek(offset)
                digest.update(fh.read(length))
            whole = None
            if full:
                fh.seek(0)
                h = hashlib.sha256()
                while chunk := fh.read(4 * mib):
                    h.update(chunk)
                whole = h.hexdigest()
        return cls(size, digest.hexdigest(), whole)

    def matches(self, path: str | Path, full: bool = False) -> bool:
        """False for a missing or different file. full=True also compares the full hash and needs one stored."""
        try:
            if os.stat(path).st_size != self.size:
                return False
            other = Fingerprint.of(path, full=full)
        except OSError:
            return False
        if full:
            return self.sha256 is not None and other.sha256 == self.sha256
        return other.sampled == self.sampled


# ---------- transcript (saved, so a new version can be replayed without listening again) ----------

@dataclass
class Token:
    """One spoken or written word. `i` is its index in Transcript.tokens and is how the judge refers to it."""
    i: int
    text: str                       # as written, with punctuation
    start: float
    end: float
    source: str                     # subtitle, asr or both
    confidence: float | None = None  # the recogniser's, 0 to 1
    cue: int | None = None          # index in Transcript.cues, if the word is in a subtitle
    heard: str | None = None        # what the recogniser heard where it differs from `text`


@dataclass
class Cue:
    i: int
    start: float
    end: float
    text: str                       # original text, with formatting


@dataclass
class Transcript:
    title: str                      # library-relative path of the source file
    kind: str                       # film or episode
    source: Fingerprint
    duration: float
    language: str | None
    recogniser: str | None          # name and model, or None for subtitles only
    tokens: list[Token] = field(default_factory=list)
    cues: list[Cue] = field(default_factory=list)
    schema: int = SCHEMA


# ---------- the record ----------

@dataclass
class WordRecord:
    """One flagged word or phrase, and what was done about it."""
    id: str                         # "w0", "w1", ... unique within the title
    start: float                    # of the flagged word itself
    end: float
    category: str                   # one of GROUPS; a later scene record uses its own category
    source: str                     # subtitle, asr, both, manual or self-check
    text: str                       # the flagged word or phrase
    decision: str                   # remove or keep
    reason: str
    tokens: list[int] = field(default_factory=list)      # flagged token indexes in the transcript
    keep_kind: str | None = None    # story, sincere or innocent when kept
    cut_tokens: list[int] = field(default_factory=list)  # consecutive tokens lifted out; includes `tokens`
    cut_start: float | None = None  # the span lifted from the sound, margins included
    cut_end: float | None = None
    confidence: float | None = None  # how sure the detection is; the weekly reviewer samples the lowest
    decided_by: str = "judge"       # judge, fallback, limit, owner or self-check


@dataclass
class TitleRecord:
    title: str                      # library-relative path of the file as it is now
    kind: str
    status: str
    version: str                    # Version.id that made it
    source: Fingerprint             # the original file
    output: Fingerprint | None = None  # the exact finished file; equals source when nothing was added
    clean_codes: list[str] = field(default_factory=list)  # language codes of the clean tracks inside
    words: list[WordRecord] = field(default_factory=list)
    duration: float = 0.0
    very_sweary: bool = False
    needs_rejudge: bool = False     # Claude was unreachable, so every flagged word went
    hold_reason: str | None = None
    failures: int = 0               # the owner gets a card after the second
    error: str | None = None
    previous_title: str | None = None  # the old path when an AVI became an MKV
    history_pending: bool = False   # watch history not yet copied from previous_title
    updated: str | None = None      # ISO 8601, UTC
    schema: int = SCHEMA

    @property
    def removed(self) -> list[WordRecord]:
        return [w for w in self.words if w.decision == REMOVE]

    def validate(self) -> None:
        if self.kind not in (FILM, EPISODE):
            raise ContractError(f"unknown kind {self.kind!r}")
        if self.status not in (PROCESSING, READY, NOTHING, HELD, RELEASED, FAILED):
            raise ContractError(f"unknown status {self.status!r}")
        if self.status in SHOWABLE and self.output is None:
            raise ContractError("a showable title needs the fingerprint of its finished file")
        if self.status == READY and not self.clean_codes:
            raise ContractError("a ready title needs a clean track")
        if self.status == NOTHING and self.removed:
            raise ContractError("a title with removals can't have nothing to remove")
        seen = set()
        for w in self.words:
            if w.id in seen:
                raise ContractError(f"duplicate word id {w.id}")
            seen.add(w.id)
            if w.category not in GROUPS or w.decision not in (REMOVE, KEEP) or not w.end >= w.start >= 0:
                raise ContractError(f"bad word record {w.id}")
            if w.decision == KEEP and w.keep_kind not in (STORY, SINCERE, INNOCENT):
                raise ContractError(f"kept word {w.id} has no kind")
            if w.decision == REMOVE and (w.cut_start is None or w.cut_end is None
                                         or w.cut_start > w.start or w.cut_end < w.end):
                raise ContractError(f"the cut for {w.id} doesn't cover the word")


# ---------- JSON ----------

_NESTED: dict[tuple[str, str], type] = {
    ("Transcript", "source"): Fingerprint, ("Transcript", "tokens"): Token, ("Transcript", "cues"): Cue,
    ("TitleRecord", "source"): Fingerprint, ("TitleRecord", "output"): Fingerprint,
    ("TitleRecord", "words"): WordRecord,
}


def to_dict(obj: Any) -> dict:
    return asdict(obj)


def from_dict(cls: type, data: dict) -> Any:
    """Strict: an unknown or missing field, or another schema number, is an error."""
    if not isinstance(data, dict):
        raise ContractError(f"{cls.__name__} must be an object")
    unknown = set(data) - {f.name for f in fields(cls)}
    if unknown:
        raise ContractError(f"unknown {cls.__name__} fields: {sorted(unknown)}")
    if data.get("schema", SCHEMA) != SCHEMA:
        raise ContractError(f"unsupported schema {data['schema']!r}")
    out = {}
    for key, value in data.items():
        nested = _NESTED.get((cls.__name__, key))
        if nested and value is not None:
            value = [from_dict(nested, v) for v in value] if isinstance(value, list) else from_dict(nested, value)
        out[key] = value
    try:
        return cls(**out)
    except TypeError as exc:
        raise ContractError(str(exc)) from None


def write_json(path: str | Path, data: Any) -> None:
    """Atomic and durable: a crash leaves the old file or the new one."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def relative_title(title: str) -> str:
    """Refuses absolute paths and anything that climbs out of the library."""
    parts = Path(title).parts
    if not parts or Path(title).is_absolute() or ".." in parts:
        raise ContractError(f"not a library-relative path: {title!r}")
    return str(Path(title))


class Store:
    """Records and transcripts under the state folder, one JSON file per title, keyed by relative path."""

    def __init__(self, state_dir: str | Path):
        self.root = Path(state_dir)

    @staticmethod
    def key(title: str) -> str:
        return hashlib.sha256(relative_title(title).encode()).hexdigest()[:32]

    def _path(self, folder: str, title: str) -> Path:
        return self.root / folder / f"{self.key(title)}.json"

    def save(self, record: TitleRecord) -> None:
        record.validate()
        write_json(self._path("records", record.title), to_dict(record))

    def load(self, title: str) -> TitleRecord | None:
        return self._load("records", TitleRecord, title)

    def delete(self, title: str) -> None:
        self._path("records", title).unlink(missing_ok=True)

    def all(self) -> Iterator[TitleRecord]:
        for path in sorted((self.root / "records").glob("*.json")):
            yield from_dict(TitleRecord, json.loads(path.read_text(encoding="utf-8")))

    def save_transcript(self, transcript: Transcript) -> None:
        write_json(self._path("transcripts", transcript.title), to_dict(transcript))

    def load_transcript(self, title: str) -> Transcript | None:
        return self._load("transcripts", Transcript, title)

    def save_heard(self, transcript: Transcript) -> None:
        """What is still audible on the clean track; the weekly reviewer reads whole titles from it."""
        write_json(self._path("heard", transcript.title), to_dict(transcript))

    def load_heard(self, title: str) -> Transcript | None:
        return self._load("heard", Transcript, title)

    def _load(self, folder: str, cls: type, title: str) -> Any:
        try:
            data = json.loads(self._path(folder, title).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        return from_dict(cls, data)
