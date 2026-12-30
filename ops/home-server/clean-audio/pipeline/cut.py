"""Step 3: from word records to patches of new sound, and from patches to a finished track."""
from __future__ import annotations

import itertools
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

import numpy as np

from contract.interfaces import Span
from contract.record import ASR, REMOVE, Token, WordRecord

from . import audio, timing
from .audio import AudioStream, Patch, Wav
from .remove import Method, channel_groups, make_method, merge_spans
from .words import fold

REACH = 0.4                         # refined edges stay within this of the rough ones
TARGET = 5.7                        # window length: what the separation model takes in one go
CONTEXT = 1.0                       # at least this much sound on each side of a cut
LONGEST = 20.0                      # seconds handled together, to bound memory
OUTSIDE = 0.03                      # the centre's voice in another channel is cut too if louder than this (-30 dB)
ECHO = 0.15                         # how much later or earlier that voice may be, in seconds
JOIN = 0.05                         # cuts closer than this become one


class CutError(RuntimeError):
    pass


@dataclass
class _Group:
    words: list[WordRecord]
    low: float                      # edges may move between these
    high: float
    patches: list[Patch] = field(default_factory=list)
    details: list[dict] = field(default_factory=list)
    signature: tuple = ()


def _groups(words: Sequence[WordRecord], duration: float) -> list[_Group]:
    out: list[_Group] = []
    for w in sorted(words, key=lambda w: (w.cut_start, w.cut_end)):
        lo, hi = max(0.0, w.cut_start - REACH), min(duration, w.cut_end + REACH)
        if out and lo < out[-1].high:
            edge = max(x.cut_end for x in out[-1].words)
            if max(out[-1].high, hi) - out[-1].low <= LONGEST or w.cut_end <= edge:
                out[-1].words.append(w)
                out[-1].high = max(out[-1].high, hi)
                continue
            if w.cut_start < edge:  # the last group already covers the first part
                w.cut_start = edge
                w.start = max(w.start, edge)
                w.end = max(w.end, w.start)
            out[-1].high = lo = (edge + w.cut_start) / 2
        out.append(_Group([w], lo, hi))
    return out


class Cutter:
    """Makes the patches for one file. Patches are remade only when their words change."""

    def __init__(self, source: Path, stream: AudioStream, duration: float, tokens: Sequence[Token], method: Method,
                 config: dict, workdir: Path, wav: Wav | None = None, aligner: Any = None, wide: Method | None = None):
        self.source, self.stream, self.duration, self.tokens = source, stream, duration, tokens
        self.method, self.config, self.workdir = method, config["audio"], workdir
        self.wav, self.aligner = wav, aligner if hasattr(aligner, "align") else None
        self.settled: set[str] = set()       # words whose edges are final
        self.wide = wide                     # for where the voice isn't only in the centre
        self.everywhere = False              # speech was heard outside the centre: never cut only the centre again
        self.strength: dict[str, int] = {}   # 1: separate twice, every channel; 2: silence
        self.known: dict[str, tuple[float, float]] = {}  # better times than the transcript's, from the checker
        self.narrow: dict[str, tuple[float, float]] = {}  # the cut as it was before it was widened
        self.guessed: set[str] = set()       # words no aligner could place: their edges are the least certain
        self._done: list[_Group] = []
        self._numbers = itertools.count()

    # ----- edges -----

    def _places(self, group: _Group) -> dict[int, tuple[float, float]]:
        """Aligned times for the transcript words around a group."""
        if self.aligner is None or self.wav is None:
            return {}
        around = [t for t in self.tokens if t.end > group.low - 1.2 and t.start < group.high + 1.2]
        if not around:
            return {}
        by_ear = {i for w in group.words if w.source == ASR for i in w.tokens}
        words, owner = [], []
        for t in around:
            for part in re.split(r"[\s\u2014\u2026]+|\.\.\.", (t.heard if t.i in by_ear else None) or t.text):
                if part:
                    words.append(fold(part))
                    owner.append(t.i)
        start = max(0.0, around[0].start - 0.35)
        sound = self.wav.read(int(start * audio.LISTEN_RATE), int((around[-1].end + 0.35) * audio.LISTEN_RATE))
        out: dict[int, tuple[float, float]] = {}
        broken = set()
        for i, place in zip(owner, self.aligner.align(sound, words)):
            if place is None:
                broken.add(i)
            else:
                a, b = place[0] + start, place[1] + start
                out[i] = (min(a, out[i][0]), max(b, out[i][1])) if i in out else (a, b)
        rough = {t.i: t for t in around}
        return {i: p for i, p in out.items() if i not in broken and abs(p[0] - rough[i].start) < 1.5}

    def _settle(self, w: WordRecord, group: _Group, level: timing.Level, offset: float,
                places: dict[int, tuple[float, float]]) -> None:
        """Sets the word's times and cut from the sound. `offset` is where the window starts."""
        settings = self.config
        if w.cut_tokens:
            a, b = w.cut_tokens[0], w.cut_tokens[-1]
            first, last = self.tokens[a], self.tokens[b]
            before = self.tokens[a - 1] if a else None
            after = self.tokens[b + 1] if b + 1 < len(self.tokens) else None

            def at(t: Token | None, side: int) -> float | None:
                return places[t.i][side] if t is not None and t.i in places else None
            # A word the aligner doesn't know still lies between two it does.
            start, end = at(first, 0), at(last, 1)
            sure = [start is not None, end is not None]
            if start is None and before is not None and at(before, 1) is not None and first.start - before.end < 0.4:
                start, sure[0] = at(before, 1), True
            if end is None and after is not None and at(after, 0) is not None and after.start - last.end < 0.4:
                end, sure[1] = at(after, 0), True
            start, end = first.start if start is None else start, last.end if end is None else end
            if w.id in self.known:
                (start, end), sure = self.known[w.id], [True, True]
            if not all(sure):
                self.guessed.add(w.id)
            if end <= start:
                start, end, sure = first.start, last.end, [False, False]
            low = high = None
            if before is not None:
                x = places.get(before.i, (before.start, before.end))
                low = (x[0] + min(x[1], start)) / 2
            if after is not None:
                x = places.get(after.i, (after.start, after.end))
                high = (max(x[0], end) + x[1]) / 2
        else:                       # heard only by the checker, whose times are good
            start, end, sure, low, high = w.start, w.end, [True, True], None, None
        low = group.low if low is None or w.id in self.known else max(group.low, low)
        high = group.high if high is None or w.id in self.known else min(group.high, high)
        x = timing.fit(level, start - offset, end - offset, aligned=(sure[0], sure[1]), low=min(low, start) - offset,
                       high=max(high, end) - offset, before=settings["margin_before"], after=settings["margin_after"],
                       fade=settings["fade"])
        cut_start, inner_start, inner_end, cut_end = (v + offset for v in x)
        if w.tokens and w.tokens != w.cut_tokens and w.id not in self.known:
            flagged = [places.get(i, (self.tokens[i].start, self.tokens[i].end)) for i in w.tokens]
            inner_start, inner_end = max(inner_start, flagged[0][0]), min(inner_end, flagged[-1][1])
        w.cut_start, w.cut_end = round(max(group.low, cut_start), 4), round(min(group.high, cut_end), 4)
        w.start = round(min(max(inner_start, w.cut_start), w.cut_end), 4)
        w.end = round(min(max(inner_end, w.start), w.cut_end), 4)

    # ----- sound -----

    def update(self, words: Sequence[WordRecord]) -> tuple[list[Patch], list[dict]]:
        """Patches for every removed word and measurements of each edit, in time order. Works out only what is new or
        changed, in one pass over the file."""
        removed = [w for w in words if w.decision == REMOVE]
        ids = {w.id for w in removed}
        kept, loose = [], {w.id: w for w in removed}
        for g in self._done:
            if {w.id for w in g.words} <= ids and g.signature == self._signature(g.words):
                kept.append(g)
                for w in g.words:
                    del loose[w.id]
        # A new or wider cut can reach into a finished group, which then has to be redone with it.
        while True:
            fresh = _groups(list(loose.values()), self.duration)
            hit = [g for g in kept if any(g.low < f.high and f.low < g.high for f in fresh)]
            if not hit:
                break
            kept = [g for g in kept if g not in hit]
            loose |= {w.id: w for g in hit for w in g.words}
        rate, wanted = self.stream.rate, []
        for g in fresh:
            size = max(TARGET, g.high - g.low + 2 * CONTEXT)
            start = max(0.0, (g.low + g.high - size) / 2)
            wanted.append((int(start * rate), int((start + size) * rate)))
        for g, (a, _), sound in zip(fresh, wanted, audio.windows(self.source, self.stream, wanted)):
            self._make(g, a, sound)
        self._done = sorted(kept + fresh, key=lambda g: g.low)
        patches = [p for g in self._done for p in g.patches]
        if any(p.end > q.start for p, q in zip(patches, patches[1:])):
            raise CutError("two edits overlap")
        return patches, [d for g in self._done for d in g.details]

    def _signature(self, words: Sequence[WordRecord]) -> tuple:
        return (self.everywhere, *((w.id, w.cut_start, w.cut_end, self.strength.get(w.id, 0)) for w in words))

    def _outside(self, voice: np.ndarray, sound: np.ndarray, centre: list[int]) -> float:
        """How loud the centre's voice is in the loudest other channel, 1 being as loud. It may be up to 150 ms away:
        an echo in the surrounds comes later."""
        rate, size = self.stream.rate, 1 << (2 * sound.shape[1] - 1).bit_length()
        power = float((voice[centre].astype(np.float64) ** 2).sum())
        others = {c for g in channel_groups(self.stream.layout, len(sound)) for c in g} - set(centre)
        if power < 1e-6 * sound.shape[1]:
            return 0.0
        spec, reach = np.conj(np.fft.rfft(voice[centre[0]], size)), int(ECHO * rate)
        loudest = 0.0
        for c in others:
            fits = np.abs(np.fft.irfft(np.fft.rfft(sound[c], size) * spec, size))
            loudest = max(loudest, float(max(fits[:reach].max(), fits[-reach:].max())) / power)
        return loudest

    def _make(self, g: _Group, first: int, sound: np.ndarray) -> None:
        rate, layout, began = self.stream.rate, self.stream.layout, time.monotonic()
        offset = first / rate
        method = self.method
        voice = sound - method.background(sound, rate, layout)
        speech = sorted({c for group in method.targets(layout, len(sound)) for c in group})
        new = [w for w in g.words if w.id not in self.settled]
        if new:
            level = timing.Level(voice[speech], rate)
            places = self._places(g)
            for w in new:
                self._settle(w, g, level, offset, places)
                self.settled.add(w.id)

        def spans(least: int) -> list[Span]:
            """Relative to the window, joined, for the words that need at least this strength."""
            return merge_spans([Span(w.cut_start - offset, w.cut_end - offset) for w in g.words
                                if self.strength.get(w.id, 0) >= least], JOIN)
        # Muting takes the centre's music for voice as well, so only a separated voice can be looked for elsewhere.
        outside = self._outside(voice, sound, speech) if self.wide and method.separator else None
        if self.wide and (self.everywhere or (outside or 0) > OUTSIDE):
            method = self.wide
            voice = sound - method.background(sound, rate, layout)
            speech = sorted({c for group in method.targets(layout, len(sound)) for c in group})
        out = method.remove(sound, rate, layout, spans(0))
        again = self.wide or method
        if again.separator is not None and spans(1):
            out = again.remove(out, rate, layout, spans(1))
        if spans(2):
            out = make_method("silence", None, self.config["fade"]).remove(out, rate, layout, spans(2))
        untouched = np.ones(sound.shape[1], bool)
        for s in spans(0):
            a, b = max(0, round(s.start * rate)), min(sound.shape[1], round(s.end * rate))
            untouched[a:b] = False
            if b <= a:
                raise CutError(f"the cut at {s.start + offset:.2f} s is outside the sound")
            path = self.workdir / f"patch-{next(self._numbers):05}.npy"
            np.save(path, out[:, a:b])
            g.patches.append(Patch(first + a, first + b, path))
            inside = [w for w in g.words if w.cut_start - offset < s.end and w.cut_end - offset > s.start]
            g.details.append(measure(sound, out, voice, speech, a, b, rate, self.config["fade"]) | {
                "start": round((first + a) / rate, 4), "end": round((first + b) / rate, 4),
                "words": [w.id for w in inside], "method": method.name,
                "outside": outside and round(outside, 3),
                "strength": max(self.strength.get(w.id, 0) for w in inside)})
        if not np.array_equal(out[:, untouched], sound[:, untouched]):
            raise CutError("sound outside the cuts changed")
        g.signature = self._signature(g.words)
        for d in g.details:
            d["seconds"] = round((time.monotonic() - began) / len(g.details), 2)


def _db(a: np.ndarray, b: np.ndarray) -> float | None:
    x, y = (float(np.sqrt(np.mean(np.square(v, dtype=np.float64)))) if v.size else 0.0 for v in (a, b))
    return round(20 * float(np.log10(max(x, 1e-7) / max(y, 1e-7))), 1)


def measure(before: np.ndarray, after: np.ndarray, voice: np.ndarray, speech: list[int], a: int, b: int, rate: int,
            fade: float) -> dict:
    """What software can say about how an edit sounds, for the weekly reviewer:
    gap        its length in seconds
    jump_in,   the change in level across each edge in the finished sound, in dB: 60 ms inside, after the fade,
    jump_out   against 60 ms outside
    dip        how much quieter the stretch became. A big dip means the background went with the voice
    leftover   how much of the separated voice is still in the result, in dB. It relies on the same separation as the
               cut, so it finds a failed splice, not a voice the model never recognised"""
    n, f = int(0.06 * rate), int(fade * rate)
    inside = slice(a + f, max(a + f + 1, b - f))
    v, out = voice[speech][:, inside], after[speech][:, inside]
    power = float(np.sum(v.astype(np.float64) ** 2))
    left = abs(float(np.sum(v.astype(np.float64) * out))) / power if power > 1e-9 else 0.0
    return {"gap": round((b - a) / rate, 3),
            "jump_in": _db(after[:, a + f:a + f + n], after[:, max(0, a - n):a]),
            "jump_out": _db(after[:, max(0, b - f - n):b - f], after[:, b:b + n]),
            "dip": _db(after[:, inside], before[:, inside]),
            "leftover": round(20 * float(np.log10(max(left, 1e-4))), 1)}
