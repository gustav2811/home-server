"""Moving the edges of a cut onto the actual sound, without eating the words beside it.

Whisper puts words up to 0.3 s from where they are, more than the margins. Two steps put that right:
1. A recogniser that can align (vosk) is told which words to expect and says where they are, to about 0.05 s.
2. Each edge then moves to the quietest moment nearby in the voice alone. moviefilter (MIT) does this too, walking
   outwards from the word; here the search is for the gap between two words, so that it also moves inwards.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

HOP = 0.005
ALIGNED, GUESSED = 0.09, 0.30       # how far an edge may move, by how the time was found


class Level:
    """How loud the voice is over time, in steps of HOP."""

    def __init__(self, voice: np.ndarray, rate: int):
        power = (voice.astype(np.float64) ** 2).mean(0)
        total = np.concatenate([[0.0], np.cumsum(power)])
        half = 0.0075 * rate
        at = np.arange(0, voice.shape[1] / rate, HOP) * rate
        a, b = np.maximum(0, at - half).astype(int), np.minimum(len(power), at + half).astype(int)
        self.rms = np.sqrt((total[b] - total[a]) / np.maximum(1, b - a))

    def index(self, seconds: float) -> int:
        return min(max(0, round(seconds / HOP)), len(self.rms) - 1)

    def part(self, a: float, b: float) -> np.ndarray:
        return self.rms[self.index(a):self.index(b) + 1]


@dataclass
class Edge:
    before: float                   # where the sound before the gap ends
    after: float                    # where the sound after it begins


def find_gap(level: Level, expected: float, low: float, high: float, peak: float, into: int = 0) -> Edge:
    """The gap between two words nearest to `expected`, looking from low to high. Where speech runs on without one,
    it is the quietest point and both sides are equal. `into` is the direction of the word being cut (1 later, -1
    earlier): moving that way costs double, because it would leave some of the word behind."""
    a, b = level.index(low), level.index(high)
    rms = level.rms[a:b + 1]
    if not len(rms) or peak <= 0:
        return Edge(expected, expected)
    db = 20 * np.log10(np.maximum(rms, peak * 1e-3) / peak)
    away = np.arange(a, b + 1) * HOP - expected
    away = np.where(away * into > 0, 2, 1) * np.abs(away)
    at = a + int(np.argmin(np.maximum(db, -32) + 60 * away))  # 0.1 s further must be 6 dB quieter
    quiet = max(peak * 10 ** (-26 / 20), level.rms[at] * 1.3)
    if level.rms[at] > peak * 10 ** (-16 / 20):
        return Edge(at * HOP, at * HOP)
    first = last = at
    while first > a and level.rms[first - 1] <= quiet:
        first -= 1
    while last < b and level.rms[last + 1] <= quiet:
        last += 1
    return Edge(first * HOP, last * HOP)


def fit(level: Level, start: float, end: float, *, aligned: tuple[bool, bool], low: float, high: float,
        before: float, after: float, fade: float) -> tuple[float, float, float, float]:
    """(cut start, word start, word end, cut end). `start` and `end` are the first and last word's expected edges;
    `low` and `high` are the middles of the neighbouring words, which no edge may pass."""
    peak = float(np.percentile(level.part(start, end), 90)) if len(level.part(start, end)) else 0.0
    middle = (start + end) / 2
    reach = [ALIGNED if a else GUESSED for a in aligned]
    left = find_gap(level, start, max(low, start - reach[0]), min(middle, start + reach[0]), peak,
                    int(aligned[0]))
    right = find_gap(level, end, max(middle, end - reach[1]), min(high, end + reach[1]), peak,
                     -int(aligned[1]))
    # The fades lie inside the cut, so an edge sits at least one fade outside the word, even in running speech.
    cut_start = min(max(left.after - before, left.before), left.after - fade)
    cut_end = max(min(right.before + after, right.after), right.before + fade)
    return max(0.0, cut_start), left.after, right.before, cut_end
