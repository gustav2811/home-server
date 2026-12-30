"""Taking the voice out of a stretch of sound: three methods behind one interface, and the separation model.

centre-mute      silences the centre channel. Loses whatever else is in it. No model needed.
centre-separate  splits the centre channel into voice and background and keeps the background.
mix-separate     does the same for every channel except the subwoofer, in left/right pairs.
silence          silences everything. Not a candidate for M1: the self-check's last resort, and for hand-made cuts.

The model is UVR-MDX-NET-Voc_FT, from the Ultimate Vocal Remover project's public model files. It predicts the voice;
the background is the original minus that, so whatever the model doesn't call voice is kept exactly.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Callable, Sequence

import numpy as np

from contract.interfaces import Separator, Span

from .audio import ModelMissing, speakers

VOC_FT_SHA256 = "534b2070fcc7df514b13ef660dc8cbb328679c2374d04354a5c42bb14ecce111"


# ---------- separation ----------

def resample(audio: np.ndarray, samples: int) -> np.ndarray:
    """To `samples` samples, through the spectrum. Only for short windows; the edges ring a little."""
    if audio.shape[1] == samples:
        return audio
    spec = np.fft.rfft(audio, axis=1)
    out = np.zeros((audio.shape[0], samples // 2 + 1), spec.dtype)
    n = min(out.shape[1], spec.shape[1])
    out[:, :n] = spec[:, :n]
    return (np.fft.irfft(out, samples, axis=1) * (samples / audio.shape[1])).astype(np.float32)


class MdxSeparator:
    """An MDX-Net voice model through onnxruntime. Everything is float32 at 44.1 kHz inside."""
    RATE, FFT, HOP, BINS, FRAMES, GAIN = 44100, 7680, 1024, 3072, 256, 1.021
    CHUNK = HOP * (FRAMES - 1)      # samples the model sees at once, 5.9 s
    TRIM = FFT // 2                 # the edges of a chunk are unreliable

    def __init__(self, model: str | Path, sha256: str | None = VOC_FT_SHA256, threads: int | None = None):
        self.path, self.sha256, self.threads = Path(model), sha256, threads
        self.name = f"mdx:{self.path.stem}"
        self._session = None
        self._window = np.hanning(self.FFT + 1)[:-1].astype(np.float32)

    def _load(self):
        if self._session is None:
            if not self.path.is_file():
                raise ModelMissing(f"no voice model at {self.path}")
            if self.sha256:
                with open(self.path, "rb") as fh:
                    if hashlib.file_digest(fh, "sha256").hexdigest() != self.sha256:
                        raise ModelMissing(f"{self.path} isn't the pinned model")
            import onnxruntime
            options = onnxruntime.SessionOptions()
            options.intra_op_num_threads = self.threads or os.cpu_count() or 1
            options.enable_cpu_mem_arena = False  # give memory back between cuts
            self._session = onnxruntime.InferenceSession(str(self.path), options, providers=["CPUExecutionProvider"])
            self._input = self._session.get_inputs()[0].name
        return self._session

    def _spectrum(self, x: np.ndarray) -> np.ndarray:
        padded = np.pad(x, ((0, 0), (self.TRIM, self.TRIM)), mode="reflect")
        frames = np.lib.stride_tricks.sliding_window_view(padded, self.FFT, axis=1)[:, ::self.HOP]
        return np.fft.rfft(frames * self._window, axis=2).astype(np.complex64)  # [channel, frame, bin]

    def _sound(self, spec: np.ndarray) -> np.ndarray:
        frames = np.fft.irfft(spec, self.FFT, axis=2).astype(np.float32) * self._window
        total = self.CHUNK + 2 * self.TRIM
        out, weight = np.zeros((2, total), np.float32), np.zeros(total, np.float32)
        for i in range(frames.shape[1]):
            at = i * self.HOP
            out[:, at:at + self.FFT] += frames[:, i]
            weight[at:at + self.FFT] += self._window ** 2
        return (out / np.maximum(weight, 1e-6))[:, self.TRIM:-self.TRIM]

    def _voice_chunk(self, x: np.ndarray) -> np.ndarray:
        spec = self._spectrum(x)[:, :, :self.BINS].transpose(0, 2, 1)       # [channel, bin, frame]
        given = np.stack([spec[0].real, spec[0].imag, spec[1].real, spec[1].imag])[None].astype(np.float32)
        given[:, :, :3] = 0         # as in training: the lowest bins are blanked
        got = self._load().run(None, {self._input: given})[0][0]
        full = np.zeros((2, self.FRAMES, self.FFT // 2 + 1), np.complex64)
        full[0, :, :self.BINS] = (got[0] + 1j * got[1]).T
        full[1, :, :self.BINS] = (got[2] + 1j * got[3]).T
        return self._sound(full)

    def voice(self, audio: np.ndarray, rate: int) -> np.ndarray:
        channels, samples = audio.shape
        if channels > 2:
            raise ValueError("one or two channels at a time")
        # Chunks are joined where the model is reliable. A window that fits in one chunk costs one run.
        size = max(1, round(samples * self.RATE / rate))
        pair = resample(np.repeat(audio, 2, axis=0) if channels == 1 else audio, size)
        step = self.CHUNK - 2 * self.TRIM
        total = max(1, -(-size // step)) * step
        spare = total - size
        padded = np.pad(pair, ((0, 0), (self.TRIM + spare // 2, self.TRIM + spare - spare // 2)))
        out = np.concatenate([self._voice_chunk(padded[:, at:at + self.CHUNK])[:, self.TRIM:-self.TRIM]
                              for at in range(0, total, step)], axis=1)[:, spare // 2:spare // 2 + size]
        voice = resample(out * self.GAIN, samples)
        return voice.mean(0, keepdims=True) if channels == 1 else voice

    def background(self, audio: np.ndarray, rate: int) -> np.ndarray:
        if not np.any(audio):
            return audio.copy()
        return audio - self.voice(audio, rate)


class RememberLast:
    """Keeps the last few answers. Finding the exact edges of a word and removing it need the same separation, and
    each one costs seconds."""

    def __init__(self, inner: Separator, keep: int = 6):
        self.inner, self.keep, self.name = inner, keep, inner.name
        self._seen: dict[bytes, np.ndarray] = {}

    def background(self, audio: np.ndarray, rate: int) -> np.ndarray:
        key = hashlib.sha256(np.ascontiguousarray(audio).tobytes() + str((audio.shape, rate)).encode()).digest()
        if key not in self._seen:
            while len(self._seen) >= self.keep:
                self._seen.pop(next(iter(self._seen)))
            self._seen[key] = self.inner.background(audio, rate)
        return self._seen[key].copy()


# ---------- the methods ----------

def merge_spans(spans: Sequence[Span], gap: float = 0.0) -> list[Span]:
    out: list[Span] = []
    for s in sorted(spans, key=lambda s: s.start):
        if out and s.start <= out[-1].end + gap:
            out[-1] = Span(out[-1].start, max(out[-1].end, s.end))
        else:
            out.append(s)
    return out


def _splice(audio: np.ndarray, new: np.ndarray, rate: int, spans: Sequence[Span], fade: float) -> np.ndarray:
    """`new` inside the spans, `audio` outside, with the fades inside."""
    out = audio.copy()
    for s in merge_spans(spans):
        a, b = max(0, round(s.start * rate)), min(audio.shape[1], round(s.end * rate))
        if b <= a:
            continue
        w = np.ones(b - a, np.float32)
        n = min(round(fade * rate), (b - a) // 2)
        if n > 0:
            ramp = np.sin(np.linspace(0, np.pi / 2, n + 1, dtype=np.float32)[1:]) ** 2
            # A span that starts or ends the window has nothing to fade from.
            if a > 0:
                w[:n] = ramp
            if b < audio.shape[1]:
                w[-n:] = ramp[::-1]
        for c in range(len(audio)):
            if not np.array_equal(new[c, a:b], audio[c, a:b]):  # a channel the method left alone stays exact
                out[c, a:b] = audio[c, a:b] * (1 - w) + new[c, a:b] * w
    return out


PAIRS = (("FL", "FR"), ("BL", "BR"), ("SL", "SR"), ("FLC", "FRC"), ("TFL", "TFR"))


def channel_groups(layout: str, channels: int) -> list[list[int]]:
    """Channel indexes to separate together. The subwoofer carries no speech and is left alone."""
    names = speakers(layout, channels)
    if channels <= 2:
        return [list(range(channels))]
    out, used = [], set()
    for pair in PAIRS:
        if all(p in names for p in pair):
            out.append([names.index(p) for p in pair])
            used.update(out[-1])
    return out + [[i] for i, n in enumerate(names) if i not in used and not n.startswith("LFE")]


class Method:
    """A Remover. `silencer` methods need no separator."""

    def __init__(self, name: str, targets: Callable[[str, int], list[list[int]]], separator: Separator | None,
                 fade: float = 0.02):
        self.name, self.targets, self.separator, self.fade = name, targets, separator, fade

    def background(self, audio: np.ndarray, rate: int, layout: str) -> np.ndarray:
        """The whole window without its voice. audio minus this is what the method takes for the voice."""
        out = audio.copy()
        for group in self.targets(layout, audio.shape[0]):
            out[group] = self.separator.background(audio[group], rate) if self.separator else 0.0
        return out

    def remove(self, audio: np.ndarray, rate: int, layout: str, spans: Sequence[Span]) -> np.ndarray:
        if not spans:
            return audio.copy()
        return _splice(audio, self.background(audio, rate, layout), rate, spans, self.fade)


def wider(method: Method, layout: str, channels: int, separator: Separator | None) -> Method | None:
    """What to use where the voice turns out to be outside the centre too, or None if `method` covers that already or
    there is no voice model."""
    if not method.name.startswith("centre-") or separator is None:
        return None
    return make_method("mix-separate", separator, method.fade)


def has_centre(layout: str, channels: int) -> bool:
    return channels > 2 and "FC" in speakers(layout, channels)


def _centre(layout: str, channels: int) -> list[list[int]]:
    if not has_centre(layout, channels):
        raise ValueError(f"{layout} has no centre channel")
    return [[speakers(layout, channels).index("FC")]]


METHODS = ("centre-mute", "centre-separate", "mix-separate")


def make_method(name: str, separator: Separator | None, fade: float = 0.02) -> Method:
    if name == "centre-mute":
        return Method(name, _centre, None, fade)
    if name == "silence":
        return Method(name, lambda layout, n: [list(range(n))], None, fade)
    if name not in METHODS:
        raise ValueError(f"unknown removal method {name!r}")
    if separator is None:
        raise ModelMissing(f"{name} needs a voice model")
    return Method(name, _centre if name == "centre-separate" else channel_groups, separator, fade)


def method_for(config: dict, layout: str, channels: int, separator: Separator | None) -> Method:
    """The configured method, or the stereo one where there is no centre channel."""
    audio = config["audio"]
    name = audio["remover"]
    if name.startswith("centre-") and not has_centre(layout, channels):
        name = audio["stereo_remover"]
    return make_method(name, separator, audio["fade"])
