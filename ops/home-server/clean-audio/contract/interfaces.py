"""What each area offers the others. Areas import from contract/ only, never from each other;
contract/job.py and the end-to-end tests join them up.

pipeline/   process(...)           -> PipelineResult     (Pipeline)
            decide(...)            -> [WordRecord]       (Decide)   also used by eval/ to replay transcripts
files/      replace(...)           -> ReplaceResult      (Replacer)
            finish_held(...)                             24 hours later
jellyfin/   is_ready, reconcile, playing, copy_history   (Releaser)
eval/       consumes TitleRecord and Transcript; needs no other area
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Protocol, Sequence

import numpy as np

from .config import WordList
from .record import Fingerprint, TitleRecord, Token, Transcript, WordRecord


# ---------- inside pipeline/ ----------

class Recogniser(Protocol):
    name: str                       # engine and model, such as "faster-whisper:base.en"

    def listen(self, wav: Path, language: str | None = None) -> list[Token]:
        """Words with times. `wav` is mono 16 kHz s16. Token.cue is None and Token.i counts from 0."""


class Judge(Protocol):
    model: str
    prompt_hash: str

    def ask(self, request: dict) -> Any:
        """The raw, untrusted answer. Raises JudgeUnavailable if Claude can't be reached."""


class JudgeUnavailable(Exception):
    pass


# The judge's request: {"kind": "film", "story_limit": 2,
#   "dialogue": [{"i": 0, "text": "What", "cue": 0}, ...],
#   "flagged": [{"id": "w0", "category": "strong", "tokens": [2]}, ...]}
# The judge's answer, and nothing else:
#   {"decisions": [{"id": "w0", "decision": "remove", "keep_kind": null, "cut": [1, 2], "reason": "..."}, ...]}
# `cut` is the first and last token to lift out, inclusive; null when kept. Code checks every field:
# every flagged id exactly once, no other ids, a cut that covers the flagged tokens and reaches no more than
# max_extra_cut_words further, keep_kind allowed for that category, story moments within the limit.


@dataclass(frozen=True)
class Span:
    start: float
    end: float


class Remover(Protocol):
    name: str                       # centre-mute, centre-separate or mix-separate

    def remove(self, audio: np.ndarray, rate: int, layout: str, spans: Sequence[Span]) -> np.ndarray:
        """float32 [channels, samples] in, the same shape out. Works on a short window, never a whole film.
        Span times are relative to the window. Samples outside every span must come back bit-identical;
        fades lie inside the span."""


class Separator(Protocol):
    """A voice separation model, so models are easy to swap."""
    name: str

    def background(self, audio: np.ndarray, rate: int) -> np.ndarray:
        """The same audio without the voice; same shape."""


# ---------- pipeline/ -> job ----------

@dataclass
class PipelineResult:
    record: TitleRecord             # status processing (files/ comes next), nothing-to-remove, held or failed
    transcript: Transcript
    clean_audio: Path | None = None      # finished, encoded track, same length and start as the original
    clean_subtitles: Path | None = None  # UTF-8 .srt; from the transcript if the file had no text subtitles
    heard: Transcript | None = None      # what the checker heard on the clean track, for the weekly reviewer
    audio_title: str = "Clean"      # track name, always starting with "Clean"; carries the very-sweary warning when it applies
    details: dict = field(default_factory=dict)  # per-edit sound measurements, timings


class Pipeline(Protocol):
    def process(self, source: Path, title: str, kind: str, workdir: Path) -> PipelineResult:
        """If Claude can't be reached the record is `held` with a reason starting JUDGE_AWAY; process it again
        later. After judge.fallback_after_hours the same call removes every flagged word instead."""


JUDGE_AWAY = "judge unavailable since "


Decide = Callable[[Transcript, WordList, Judge, dict], list[WordRecord]]


# ---------- files/ ----------

@dataclass(frozen=True)
class Addition:
    path: Path                      # audio in .m4a, .mp4, .mka or .mkv, within 1 s of the original's length
    kind: str                       # audio or subtitle
    language: str                   # mis, or qaa to qae
    title: str


@dataclass
class ReplaceResult:
    path: Path                      # the finished file; .mkv when the source was an AVI
    output: Fingerprint             # full hash included
    held: Path | None               # the linked original in the holding folder, if one was needed
    dry_run: bool
    differences: list[str] = field(default_factory=list)  # empty, or why it was refused
    left_out: list[str] = field(default_factory=list)     # subtitles in languages that files.keep_subtitles doesn't name


class DriveTrouble(Exception):
    """Stops the whole run, not just this title."""


class Busy(Exception):
    """Not now: someone is watching, Jellyfin can't say, or another job holds the lock. Not a failure of the title."""


class Downloads(Protocol):
    """qBittorrent. files/ never deletes a download itself."""

    def copy_of(self, path: Path) -> str | None:
        """The torrent whose files share storage (same inode) with this library file, or None."""

    def files_of(self, torrent: str) -> list[Path]:
        """Every file in the torrent, so a season pack stays until all of it has been rewritten."""

    def finished_seeding(self, torrent: str) -> bool: ...

    def remove(self, torrent: str) -> None: ...


class Replacer(Protocol):
    def replace(self, source: Path, additions: Sequence[Addition], expected: Fingerprint,
                before_rename: Callable[[Path, Fingerprint], None], dry_run: bool = True) -> ReplaceResult:
        """`expected` is the source the pipeline processed; anything else on disk is refused.
        `before_rename(final path, new fingerprint)` runs once the new file is verified and before it is
        visible, so the record can already describe it. It may raise to stop the swap."""

    def finish_held(self, now: float | None = None, dry_run: bool = True) -> list[str]: ...

    def recover(self, dry_run: bool = True) -> list[str]:
        """After a crash: throw away half-written files, finish or undo an interrupted swap."""


# ---------- jellyfin/ ----------

class Releaser(Protocol):
    def is_ready(self, title: str) -> bool:
        """From the record and the file on disk, never from the tag."""

    def reconcile(self, dry_run: bool = True) -> list[str]: ...

    def playing(self, title: str) -> bool:
        """Someone is watching it now. Raises if Jellyfin can't say."""

    def copy_history(self, old_title: str, new_title: str, dry_run: bool = True) -> None: ...
