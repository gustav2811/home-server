"""Reading and writing sound, always as a stream: a film's PCM is several GB and the server has under 3 GB free.

Sample 0 is time 0 of the file. Three things would break that if ignored:
- An encoder's priming samples sit before time 0 in an MKV, so everything is decoded with -copyts and
  aresample=async=1:first_pts=0, which also pads a track that starts late.
- Some tracks change on the way, such as a stereo ident before a 5.1 film. ffmpeg then starts its filters again, which
  would pad from 0 once more, and it keeps the first number of channels. So one ffmpeg makes the sound even, and a
  second one, which never sees a change, lines it up.
- Our own AAC gets priming samples too, and not every muxer passes on the note that says so. So the first 1024
  samples are left out and the priming takes their place. Any tool then lines the track up without knowing anything.
  (The idea is moviefilter's, MIT.) The price is the first 21 ms of the film.
"""
from __future__ import annotations

import contextlib
import functools
import itertools
import json
import re
import subprocess
import tempfile
import wave
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Iterator, Sequence

import numpy as np

PRIMING = 1024
LISTEN_RATE = 16000
HOP = LISTEN_RATE // 4
OPPOSITE = -0.5                     # correlation of two channels below which their sum loses what they share
MAX_RATE = 48000
AAC_RATES = (8000, 11025, 12000, 16000, 22050, 24000, 32000, 44100, 48000)
# AAC has one standard arrangement for each of these. Anything else needs a "PCE", which many players can't read,
# so the side-speaker variants of 5.x are labelled as the back-speaker ones. The channel order is the same.
AAC_LAYOUT = {"5.1(side)": "5.1", "5.0(side)": "5.0"}
DEFAULT_LAYOUT = {1: "mono", 2: "stereo", 3: "3.0", 4: "4.0", 5: "5.0", 6: "5.1", 7: "6.1", 8: "7.1"}
_COMMENTARY = re.compile(r"comment|descri", re.I)  # commentary, and audio description
ENGLISH = ("eng", "en")


class SoundError(RuntimeError):
    pass


class ModelMissing(RuntimeError):
    pass


def run(cmd: Sequence[object], **kw) -> bytes:
    res = subprocess.run([str(c) for c in cmd], capture_output=True, stdin=subprocess.DEVNULL, **kw)
    if res.returncode:
        raise SoundError(f"{cmd[0]} failed: {res.stderr.decode(errors='replace')[-600:]}")
    return res.stdout


def url(path: str | Path) -> str:
    """A path ffmpeg can't mistake for an option or another protocol."""
    return f"file:{Path(path).absolute()}"


@dataclass(frozen=True)
class AudioStream:
    index: int                      # n in ffmpeg's 0:a:n
    language: str                   # "und" when untagged
    title: str
    codec: str
    channels: int
    layout: str
    rate: int
    default: bool
    extra: bool                     # commentary or audio description

    @property
    def english(self) -> bool:
        return self.language in ENGLISH


@dataclass(frozen=True)
class TextStream:
    index: int                      # n in ffmpeg's 0:s:n
    language: str
    title: str
    codec: str
    default: bool
    forced: bool
    sdh: bool
    extra: bool


@dataclass(frozen=True)
class Probe:
    duration: float
    audio: list[AudioStream]
    subtitles: list[TextStream]

    @property
    def languages(self) -> set[str]:
        """Languages a player could fall back to. Commentary doesn't count; an untagged track does, to be safe."""
        return {"eng" if a.english else a.language for a in self.audio if not a.extra}


def probe(path: str | Path) -> Probe:
    data = json.loads(run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", url(path)]))
    audio, subs = [], []
    for s in data.get("streams", []):
        tags = {k.lower(): str(v) for k, v in s.get("tags", {}).items()}
        flags = s.get("disposition", {})
        title = tags.get("title") or tags.get("handler_name", "")
        lang = tags.get("language", "und").lower() or "und"
        extra = bool(flags.get("comment") or flags.get("visual_impaired") or _COMMENTARY.search(title))
        if s.get("codec_type") == "audio" and int(s.get("channels") or 0):
            n = int(s["channels"])
            layout = s.get("channel_layout") or DEFAULT_LAYOUT.get(n, "")
            audio.append(AudioStream(len(audio), lang, title, s.get("codec_name", ""), n, layout,
                                     int(s["sample_rate"]), bool(flags.get("default")), extra))
        elif s.get("codec_type") == "subtitle":
            subs.append(TextStream(
                len(subs), lang, title, s.get("codec_name", ""), bool(flags.get("default")),
                bool(flags.get("forced")) or bool(re.search(r"forced|signs|foreign", title, re.I)),
                bool(flags.get("hearing_impaired")) or bool(re.search(r"\b(sdh|cc|hi)\b|hearing", title, re.I)),
                extra))
    return Probe(float(data.get("format", {}).get("duration") or 0.0), audio, subs)


def choose_audio(streams: Sequence[AudioStream]) -> AudioStream:
    """The track to clean: English before untagged before foreign, then the default, then the most channels."""
    if not streams:
        raise SoundError("the file has no audio")
    main = [s for s in streams if not s.extra] or list(streams)
    return max(main, key=lambda s: (s.english, s.language == "und", s.default, s.channels, -s.index))


def plays_by_default(streams: Sequence[AudioStream]) -> AudioStream:
    """The track a player picks without a preference: the first one flagged default, or else the first."""
    return next((s for s in streams if s.default), streams[0])


@functools.lru_cache(maxsize=None)
def _layouts() -> dict[str, tuple[str, ...]]:
    out = {}
    for line in run(["ffmpeg", "-v", "error", "-layouts"]).decode().splitlines():
        parts = line.split()
        if len(parts) == 2 and "+" in parts[1] or parts[:1] == ["mono"]:
            out[parts[0]] = tuple(parts[1].split("+"))
    return out


def speakers(layout: str, channels: int) -> tuple[str, ...]:
    """Speaker names in channel order, such as FL FR FC LFE SL SR. Unknown layouts get names nothing matches."""
    names = _layouts().get(layout, ())
    return names if len(names) == channels else tuple(f"?{i}" for i in range(channels))


# ---------- decoding ----------

def _decode_cmds(path: str | Path, stream: AudioStream) -> tuple[list[str], list[str]]:
    """The second reads what the first writes. NUT keeps the times exactly, but none before 0."""
    even = f"aformat=sample_rates={stream.rate}" + (f":channel_layouts={stream.layout}" if stream.layout else "")
    return (["ffmpeg", "-v", "error", "-nostdin", "-copyts", "-i", url(path), "-map", f"0:a:{stream.index}", "-af",
             f"{even},atrim=start=0", "-c:a", "pcm_f32le", "-f", "nut", "-"],
            ["ffmpeg", "-v", "error", "-copyts", "-f", "nut", "-i", "-", "-af", "aresample=async=1:first_pts=0",
             "-ar", str(stream.rate), "-f", "f32le", "-"])


def blocks(path: str | Path, stream: AudioStream, seconds: float = 10.0) -> Iterator[np.ndarray]:
    """The whole track as float32 [channels, samples] blocks, at its own rate. Decoding twice gives equal samples."""
    size = int(seconds * stream.rate) * stream.channels * 4
    first, second = _decode_cmds(path, stream)
    with tempfile.TemporaryFile() as err:
        even = subprocess.Popen(first, stdout=subprocess.PIPE, stdin=subprocess.DEVNULL, stderr=err)
        proc = subprocess.Popen(second, stdout=subprocess.PIPE, stdin=even.stdout, stderr=err)
        even.stdout.close()         # so that the first one stops when the second does
        try:
            while data := proc.stdout.read(size):
                yield np.frombuffer(data, "<f4").reshape(-1, stream.channels).T
            if any([proc.wait(), even.wait()]):
                err.seek(0)
                raise SoundError(f"decoding failed: {err.read().decode(errors='replace')[-600:]}")
        finally:
            proc.stdout.close()
            for p in (proc, even):
                if p.poll() is None:
                    p.kill()
                p.wait()


def windows(path: str | Path, stream: AudioStream, wanted: Sequence[tuple[int, int]]) -> Iterator[np.ndarray]:
    """The sample ranges asked for, in order, in one pass. Ranges are sorted and may overlap. Holds only as much
    sound as the ranges still need."""
    kept: list[np.ndarray] = []
    first = at = 0                  # `kept` covers samples first..at
    source = blocks(path, stream)
    try:
        for start, end in wanted:
            while at < end and (block := next(source, None)) is not None:
                kept.append(block)
                at += block.shape[1]
                while kept and first + kept[0].shape[1] <= start:
                    first += kept.pop(0).shape[1]
            while kept and first + kept[0].shape[1] <= start:
                first += kept.pop(0).shape[1]
            joined = np.concatenate(kept, axis=1) if kept else np.zeros((stream.channels, 0), np.float32)
            yield joined[:, max(0, start - first):max(0, end - first)].copy()
    finally:
        source.close()


MAIN, DOWNMIX, OUTSIDE = "main", "downmix", "outside"


def listening_mixes(stream: AudioStream) -> dict[str, list[float]]:
    """Ways to fold the channels into one for the recognisers, as a weight for each channel:
    main     mostly the centre, where the speech is. The first recogniser hears only this one
    downmix  what a stereo device plays, both sides together: the front speakers count for more
    outside  everything but the centre, where a cut in the centre alone leaves any copy of the voice
    Sound without a centre channel has only `main`, the plain average."""
    names = speakers(stream.layout, stream.channels)
    rest = [n for n in names if n not in ("FC", "LFE", "LFE2")]
    if "FC" not in names or not rest:
        return {MAIN: [1 / stream.channels] * stream.channels}

    def pan(weights: dict[str, float]) -> list[float]:
        return [weights.get(n, 0.0) for n in names]
    fold = {"FC": 1.414} | {n: 1.0 if n in ("FL", "FR") else 0.707 for n in rest}
    return {MAIN: pan({"FC": 0.7} | {n: 0.5 / len(rest) for n in rest}),
            DOWNMIX: pan({n: w / sum(fold.values()) for n, w in fold.items()}),
            OUTSIDE: pan({n: 1 / len(rest) for n in rest})}


def listening_wav(path: str | Path, stream: AudioStream, out: Path, mix: str = MAIN) -> Path:
    """Mono 16 kHz s16, for the recognisers."""
    weights = np.array(listening_mixes(stream)[mix], np.float32)
    with contextlib.closing(wave.open(str(out), "wb")) as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(LISTEN_RATE)
        for block in _mixed(blocks(path, replace(stream, rate=LISTEN_RATE)), weights):
            w.writeframes((block * 32768).round().clip(-32768, 32767).astype("<i2").tobytes())
    return out


def _mixed(source: Iterator[np.ndarray], weights: np.ndarray) -> Iterator[np.ndarray]:
    """The channels folded into one. A voice that is upside down in one of two channels would vanish in the sum, so
    while two channels are clearly opposites only the louder one is used. This costs no extra listening."""
    nothing = np.zeros((len(weights), 0), np.float32)
    empty = np.zeros((len(weights), len(weights)))
    hops, alike = [nothing, nothing], [empty, empty]    # the last few; hops[-3] is the one to write
    gains = [weights, weights]                          # up to that of hops[-2]
    for hop in itertools.chain(_hops(source), [nothing, nothing]):
        hops.append(hop)
        alike.append(_likeness(hop) if hop.shape[1] > 1 else empty)
        # A hop follows its neighbours too, so that a change comes ahead of the word.
        gains.append(_gains(alike[-3:], weights, gains[-1]))
        before, now, after = gains[-3:]
        out = hops[-3]
        if np.array_equal(before, now) and np.array_equal(now, after):
            yield now @ out
        elif n := out.shape[1]:
            at = [0, n / 2, n]
            ramp = [np.interp(np.arange(n), at, [(b + g) / 2, g, (g + a) / 2]) for b, g, a in zip(before, now, after)]
            yield (np.array(ramp, np.float32) * out).sum(0)
        del hops[0], alike[0], gains[0]


def _hops(source: Iterator[np.ndarray]) -> Iterator[np.ndarray]:
    rest: np.ndarray | None = None
    for block in source:
        rest = block if rest is None else np.concatenate([rest, block], axis=1)
        while rest.shape[1] >= HOP:
            yield rest[:, :HOP]
            rest = rest[:, HOP:]
    if rest is not None and rest.shape[1]:
        yield rest


def _likeness(sound: np.ndarray) -> np.ndarray:
    """How much every two channels have in common, below 0 when one is the other upside down. From the differences
    between samples, because that is where speech stands out from bass."""
    d = np.diff(sound).astype(np.float64)
    return d @ d.T / HOP


def _gains(alike: Sequence[np.ndarray], weights: np.ndarray, previous: np.ndarray) -> np.ndarray:
    """The weights, with every channel that would cancel a louder one in any of these hops left out."""
    power = np.diag(sum(alike))

    def opposite(i: int, j: int) -> bool:
        return any(a[i, j] < OPPOSITE * np.sqrt(a[i, i] * a[j, j]) - 1e-10 for a in alike)
    # Of two equally loud ones, stay with the same one: a change from one to the other cancels halfway.
    order = np.argsort(-power * weights ** 2 * np.where(previous > weights, 2, 1), kind="stable")
    kept: list[int] = []
    for i in order:
        if weights[i] and not any(opposite(i, j) for j in kept):
            kept.append(i)
    if len(kept) == np.count_nonzero(weights):
        return weights
    out = np.zeros_like(weights)
    out[kept] = weights[kept] * weights.sum() / weights[kept].sum()
    return out


class Wav:
    """A listening wav, read in pieces."""

    def __init__(self, path: str | Path):
        with contextlib.closing(wave.open(str(path), "rb")) as w:
            if (w.getnchannels(), w.getsampwidth(), w.getframerate()) != (1, 2, LISTEN_RATE):
                raise SoundError("expected mono 16 kHz s16")
            self.samples = w.getnframes()
        self.path = str(path)

    def read(self, start: int, end: int) -> np.ndarray:
        start, end = max(0, start), min(self.samples, end)
        with contextlib.closing(wave.open(self.path, "rb")) as w:
            w.setpos(min(start, self.samples))
            return np.frombuffer(w.readframes(max(0, end - start)), "<i2").astype(np.float32) / 32768

    def pieces(self, seconds: float = 300.0) -> Iterator[tuple[float, np.ndarray]]:
        """(offset, samples), split at the quietest moment near each boundary so that no word is cut in two.
        Recognisers work out features for all the sound they get at once, so a whole film would fill the memory."""
        at, frame = 0, LISTEN_RATE // 50
        while at < self.samples:
            end = at + int(seconds * LISTEN_RATE)
            if end < self.samples:
                look = self.read(end - 20 * LISTEN_RATE, end)
                level = (look[:len(look) // frame * frame].reshape(-1, frame) ** 2).mean(1)
                smooth = np.convolve(level, np.ones(15) / 15, "same")[15:-15]
                end = end - len(look) + (int(smooth.argmin()) + 15) * frame
            yield at / LISTEN_RATE, self.read(at, end)
            at = end


# ---------- encoding ----------

@dataclass(frozen=True)
class Patch:
    """New sound for one stretch, kept on disk. Everything outside the patches is the original, sample for sample."""
    start: int                      # sample
    end: int
    path: Path                      # .npy, float32 [channels, end - start]


def patched(path: str | Path, stream: AudioStream, patches: Sequence[Patch]) -> Iterator[np.ndarray]:
    """The track with the patches in place. Patches are sorted and don't overlap."""
    at, todo = 0, list(patches)
    for block in blocks(path, stream):
        end = at + block.shape[1]
        if todo and todo[0].start < end:
            block = block.copy()
            for p in todo:
                if p.start >= end:
                    break
                a, b = max(p.start, at), min(p.end, end)
                if a < b:
                    block[:, a - at:b - at] = np.load(p.path, mmap_mode="r")[:, a - p.start:b - p.start]
            todo = [p for p in todo if p.end > end]
        yield block
        at = end


def bitrate(config: dict, channels: int) -> int:
    """The configured bitrate for this channel count, or for the next larger one listed."""
    table = {int(k): int(v) for k, v in config["audio"]["bitrate_kbps"].items()}
    return table[min((n for n in table if n >= channels), default=max(table))]


def encode(sound: Iterator[np.ndarray], stream: AudioStream, out: Path, kbps: int, codec: str = "aac") -> Path:
    """A finished .m4a whose sample n is the source's sample n, in any muxer. See the module docstring."""
    if codec != "aac":
        raise SoundError(f"unsupported codec {codec!r}")
    layout = AAC_LAYOUT.get(stream.layout, stream.layout) or DEFAULT_LAYOUT[stream.channels]
    rate = stream.rate if stream.rate in AAC_RATES else MAX_RATE
    raw = out.with_suffix(".aac")   # plain ADTS: it has nowhere to note the priming, which is the point
    with tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(
            ["ffmpeg", "-v", "error", "-y", "-f", "f32le", "-ar", str(stream.rate), "-ac", str(stream.channels),
             "-channel_layout", layout, "-i", "-", "-ar", str(rate), "-c:a", "aac", "-b:a", f"{kbps}k",
             "-f", "adts", str(raw)], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=err)
        skip = round(PRIMING * stream.rate / rate)
        try:
            for block in sound:
                drop = min(skip, block.shape[1])
                skip -= drop
                proc.stdin.write(block[:, drop:].T.astype("<f4").tobytes())
            proc.stdin.close()
        except BrokenPipeError:
            pass                    # ffmpeg says why below
        except BaseException:
            proc.kill()
            proc.wait()
            raise
        if proc.wait():
            err.seek(0)
            raise SoundError(f"encoding failed: {err.read().decode(errors='replace')[-600:]}")
    run(["ffmpeg", "-v", "error", "-y", "-i", url(raw), "-c", "copy", "-movflags", "+faststart", str(out)])
    raw.unlink()
    return out
