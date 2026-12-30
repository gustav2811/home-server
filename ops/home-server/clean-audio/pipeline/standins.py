"""Stand-ins for the speech models, for tests on generated clips (contract/media.py). Not for real films.

They work on the actual sound: the ear finds each word by its waveform, so a word that wasn't removed is heard, and one
that was isn't. The separator knows the clip's true background, so it shows what the rest of the code does with a
perfect model, not how good a model is.
"""
from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from pathlib import Path

import numpy as np

from contract.config import normalise
from contract.media import RATE, Clip, speak
from contract.record import Token

from .audio import LISTEN_RATE, Wav
from .remove import resample


def _match(sound: np.ndarray, part: np.ndarray) -> np.ndarray:
    """How well `part` fits at each place in `sound`, from -1 to 1."""
    size = 1 << (len(sound) + len(part)).bit_length()
    fits = np.fft.irfft(np.fft.rfft(sound, size) * np.conj(np.fft.rfft(part, size)), size)[:len(sound) - len(part) + 1]
    power = np.concatenate([[0.0], np.cumsum(sound.astype(np.float64) ** 2)])
    local = np.sqrt(np.maximum(power[len(part):] - power[:-len(part)], 1e-9))
    return fits / (local * np.sqrt((part.astype(np.float64) ** 2).sum()) + 1e-6)


class Ear:
    """Recognises the words it is given. `early` shifts its times, as whisper's are; `mishears` renames words."""

    def __init__(self, words: Sequence[str], name: str = "stand-in:ear", early: float = 0.0,
                 mishears: dict[str, str] | None = None, aligns: bool = False):
        self.name, self.early, self.mishears = name, early, mishears or {}
        self.words = sorted({normalise(w) for w in words})
        self.calls = 0
        if aligns:
            self.align = self._align

    def _hear(self, sound: np.ndarray) -> list[tuple[float, float, str, float]]:
        found = []
        for word in self.words:
            part = speak(word)
            part = resample(part[None, :len(part) // 3 * 3], len(part) // 3)[0]
            if len(part) >= len(sound):
                continue
            fits = _match(sound, part)
            while (at := int(fits.argmax())) >= 0 and fits[at] > 0.6:
                found.append((float(fits[at]), at, at + len(part), word))
                fits[max(0, at - len(part) // 2):at + len(part) // 2] = -1
        out: list[tuple[int, int, str, float]] = []
        for score, a, b, word in sorted(found, reverse=True):  # one word per moment, the best fit
            if all(min(b, y) - max(a, x) < 0.3 * min(b - a, y - x) for x, y, *_ in out):
                out.append((a, b, word, score))
        return [(a / LISTEN_RATE, b / LISTEN_RATE, w, s) for a, b, w, s in sorted(out)]

    def listen(self, wav: Path, language: str | None = None) -> list[Token]:
        self.calls += 1
        w = Wav(wav)
        return [Token(i, self.mishears.get(word, word), max(0.0, a - self.early), max(0.05, b - self.early), "asr",
                      round(min(1.0, s), 3))
                for i, (a, b, word, s) in enumerate(self._hear(w.read(0, w.samples)))]

    def _align(self, sound: np.ndarray, words: Sequence[str]) -> list[tuple[float, float] | None]:
        heard, out = self._hear(sound), []
        for word in words:
            at = next((i for i, h in enumerate(heard) if h[2] == normalise(word)), None)
            out.append(None if at is None else heard[at][:2])
            heard = heard if at is None else heard[at + 1:]
        return out


class TrueBackground:
    """The clip's own background, for whatever window and channels it is handed."""
    name = "stand-in:true-background"

    def __init__(self, clip: Clip, spoils: float = 0.0):
        self.clip, self.spoils, self.calls = clip, spoils, 0

    def background(self, audio: np.ndarray, rate: int) -> np.ndarray:
        self.calls += 1
        if rate != RATE:
            raise ValueError("the stand-in only works at the clip's own rate")
        out = np.empty_like(audio)
        for i, sound in enumerate(audio):
            if not np.any(sound):
                out[i] = 0
                continue
            # The loudest second is enough to find the place.
            n = min(len(sound), RATE)
            total = np.concatenate([[0.0], np.cumsum(sound.astype(np.float64) ** 2)])
            a = int((total[n:] - total[:-n]).argmax())
            channel, place = max(((c, _match(m, sound[a:a + n])) for c, m in enumerate(self.clip.mix)),
                                 key=lambda x: x[1].max())
            start = int(place.argmax()) - a
            truth = np.zeros(len(sound), np.float32)
            lo, hi = max(0, start), min(self.clip.mix.shape[1], start + len(sound))
            voice = self.clip.voice[channel, lo:hi]
            truth[lo - start:hi - start] = voice * (1 - self.spoils)
            out[i] = sound - truth
        return out


class FixedJudge:
    """Answers with a function of the request, or with recorded answers in turn."""
    model, prompt_hash = "stand-in:judge", "none"

    def __init__(self, answers: Callable[[dict], object] | Sequence[object] | None = None):
        self.answers, self.requests = answers, []

    def ask(self, request: dict) -> object:
        self.requests.append(request)
        if self.answers is None:
            return remove_everything(request)
        answer = self.answers(request) if callable(self.answers) else self.answers[len(self.requests) - 1]
        if isinstance(answer, Exception):
            raise answer
        return answer


def remove_everything(request: dict) -> str:
    return json.dumps({"decisions": [{"id": f["id"], "decision": "remove", "keep_kind": None,
                                      "cut": [f["tokens"][0], f["tokens"][-1]], "reason": "listed"}
                                     for f in request["flagged"]]})
