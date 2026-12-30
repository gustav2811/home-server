"""Hand-made cuts for M0, and the three removal methods side by side for M1. No recognition and no judge.

The cuts come as lines of "START END [WORDS]", times in seconds or h:mm:ss.sss:

    61.42 61.90 banana
    1:02:03.40 1:02:04.10 banana you

The words are only for the subtitles, so that they lose the same ones. Times are used exactly as given.
"""
from __future__ import annotations

import json
import re
import subprocess
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from contract.config import WordList, normalise
from contract.interfaces import Separator, Span
from contract.record import MANUAL, REMOVE, Token, WordRecord

from . import audio, cut, find, subtitles
from .audio import AudioStream
from .remove import METHODS, has_centre, make_method, merge_spans
from .words import Matcher


class CutsError(ValueError):
    pass


@dataclass(frozen=True)
class HandCut:
    start: float
    end: float
    words: str = ""


def _seconds(text: str) -> float:
    if not re.fullmatch(r"(\d+:){0,2}\d+(\.\d+)?", text):
        raise CutsError(f"not a time: {text!r}")
    out = 0.0
    for part in text.split(":"):
        out = out * 60 + float(part)
    return out


def parse_cuts(text: str) -> list[HandCut]:
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split(None, 2)
        if len(parts) < 2:
            raise CutsError(f"line {n}: expected START END [WORDS]")
        a, b = _seconds(parts[0]), _seconds(parts[1])
        if b <= a:
            raise CutsError(f"line {n}: the end is not after the start")
        out.append(HandCut(a, b, parts[2] if len(parts) > 2 else ""))
    return sorted(out, key=lambda c: c.start)


def _find_words(c: HandCut, tokens: Sequence[Token]) -> list[int]:
    """The subtitle words meant by a cut: these words in this order, nearest to its time."""
    want = [normalise(w) for w in c.words.split() if normalise(w)]
    if not want:
        return []
    best: tuple[float, list[int]] | None = None
    for i in range(len(tokens) - len(want) + 1):
        run = tokens[i:i + len(want)]
        away = abs((run[0].start + run[-1].end) / 2 - (c.start + c.end) / 2)
        if [normalise(t.text) for t in run] == want and away < 3 and (best is None or away < best[0]):
            best = (away, [t.i for t in run])
    return best[1] if best else []


def make_cuts(source: Path, cuts: Sequence[HandCut], method: str, out: Path, config: dict,
              separator: Separator | None) -> dict:
    """Writes clean.m4a and clean.srt into `out`. Returns what was done, with a warning for anything to look at."""
    if not cuts:
        raise CutsError("no cuts given")
    out.mkdir(parents=True, exist_ok=True)
    info = audio.probe(source)
    stream = audio.choose_audio(info.audio)
    if last := next((c for c in cuts if c.end > info.duration), None):
        raise CutsError(f"the cut at {last.start} s is past the end of the file")
    warnings = []
    loaded = subtitles.load(source, info.subtitles)
    cues, name = loaded or ([], None)
    tokens, _ = find.merge(cues, [])
    words, gone = [], set()
    for n, c in enumerate(cuts):
        mine = _find_words(c, tokens)
        if cues and not mine:
            warnings.append(f"cut at {c.start} s: " + (f"{c.words!r} isn't in the subtitles near it" if c.words else
                                                       "no words given, so the subtitles keep them"))
        gone |= set(mine)
        words.append(WordRecord(f"w{n}", c.start, c.end, "strong", MANUAL, c.words, REMOVE, "By hand",
                                cut_start=c.start, cut_end=c.end, decided_by="owner"))
    cutter = cut.Cutter(source, stream, info.duration, [], make_method(method, separator, config["audio"]["fade"]),
                        config, out)
    cutter.settled = {w.id for w in words}
    patches, edits = cutter.update(words)
    track = audio.encode(audio.patched(source, stream, patches), stream, out / "clean.m4a",
                         audio.bitrate(config, stream.channels))
    for p in patches:
        p.path.unlink()
    result = {"audio": str(track), "subtitles": None, "stream": stream.index, "method": method, "edits": edits,
              "warnings": warnings}
    if cues:
        lines = subtitles.clean_cues(cues, tokens, gone, set(range(len(tokens))), Matcher(WordList()))
        (out / "clean.srt").write_text(subtitles.to_srt(lines), encoding="utf-8")
        result |= {"subtitles": str(out / "clean.srt"), "from": name}
    else:
        warnings.append("the file has no English text subtitles, so there are no clean ones")
    return result


def compare(source: Path, cuts: Sequence[HandCut], out: Path, config: dict, separator: Separator | None,
            around: float = 5.0) -> dict:
    """Each scene as it was and through every method, as FLAC, with measurements and time taken."""
    out.mkdir(parents=True, exist_ok=True)
    stream = audio.choose_audio(audio.probe(source).audio)
    methods = [m for m in METHODS if m == "mix-separate" or has_centre(stream.layout, stream.channels)]
    scenes: list[list[HandCut]] = []
    for c in cuts:                  # cuts close together are one scene
        if scenes and c.start - around < scenes[-1][-1].end + around:
            scenes[-1].append(c)
        else:
            scenes.append([c])
    rate, wanted = stream.rate, [(int(max(0.0, s[0].start - around) * stream.rate),
                                  int((s[-1].end + around) * stream.rate)) for s in scenes]
    report: dict = {"layout": stream.layout, "methods": methods, "scenes": []}
    for n, (scene, (first, _), sound) in enumerate(
            zip(scenes, wanted, audio.windows(source, stream, wanted)), 1):
        spans = merge_spans([Span(c.start - first / rate, c.end - first / rate) for c in scene], cut.JOIN)
        if spans[-1].end * rate > sound.shape[1]:
            raise CutsError(f"the cut at {scene[-1].start} s is past the end of the file")
        files = {"original": _flac(out / f"scene{n:02}-original.flac", sound, stream)}
        results = {}
        for name in methods:
            method = make_method(name, separator, config["audio"]["fade"])
            began = time.monotonic()
            clean = method.remove(sound, rate, stream.layout, spans)
            took = time.monotonic() - began
            speech = sorted({c for g in method.targets(stream.layout, len(sound)) for c in g})
            files[name] = _flac(out / f"scene{n:02}-{name}.flac", clean, stream)
            results[name] = {"seconds": round(took, 2), "edits": [
                cut.measure(sound, clean, sound - clean, speech, round(s.start * rate), round(s.end * rate), rate,
                            config["audio"]["fade"]) for s in spans]}
        report["scenes"].append({"start": round(first / rate, 3), "cuts": [[c.start, c.end, c.words] for c in scene],
                                 "files": files, "results": results})
    (out / "compare.json").write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
    return report


def _flac(path: Path, sound: np.ndarray, stream: AudioStream) -> str:
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "f32le", "-ar", str(stream.rate), "-ac", str(len(sound)),
                    "-channel_layout", audio.AAC_LAYOUT.get(stream.layout, stream.layout), "-i", "-",
                    "-c:a", "flac", "-sample_fmt", "s32", str(path)], input=sound.T.astype("<f4").tobytes(),
                   check=True, capture_output=True)
    return path.name
