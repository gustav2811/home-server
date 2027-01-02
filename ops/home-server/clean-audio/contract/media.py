"""Generated test media: synthetic speech over synthetic music, with exact word times.

Every word is spoken on its own by ffmpeg's flite voice (or espeak-ng), so its start and end are known to the
sample. The voice and background stems are returned too, so tests can compare against the truth.
"""
from __future__ import annotations

import functools
import re
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Sequence

import numpy as np

RATE = 48000
LAYOUTS = {"mono": 1, "stereo": 2, "5.1": 6}  # 5.1 order: FL FR FC LFE BL BR
CENTRE = 2


@dataclass(frozen=True)
class Word:
    text: str
    start: float
    end: float


@dataclass
class Clip:
    path: Path
    layout: str
    lines: list[tuple[float, float, str]]  # subtitle cues
    words: list[Word]
    mix: np.ndarray                 # float32 [channels, samples], before encoding
    voice: np.ndarray
    background: np.ndarray
    attachments: list[str] = field(default_factory=list)

    def find(self, text: str) -> list[Word]:
        return [w for w in self.words if re.sub(r"\W", "", w.text.lower()) == text.lower()]


def run(cmd: Sequence[object], **kw) -> subprocess.CompletedProcess:
    res = subprocess.run([str(c) for c in cmd], capture_output=True, stdin=subprocess.DEVNULL, **kw)
    if res.returncode:
        raise RuntimeError(f"{cmd[0]} failed: {res.stderr.decode(errors='replace')[-800:]}")
    return res


@functools.lru_cache(maxsize=1024)
def speak(word: str, voice: str = "slt") -> np.ndarray:
    """One word, mono float32 at RATE, with the silence around it trimmed."""
    plain = re.sub(r"[^\w' -]", "", word) or "a"
    to_raw = ["-ac", "1", "-ar", str(RATE), "-f", "f32le", "-"]
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".txt") as fh:
            fh.write(plain)
            fh.flush()
            raw = run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"flite=textfile={fh.name}:voice={voice}",
                       *to_raw]).stdout
    except RuntimeError:  # an ffmpeg without flite
        wav = run(["espeak-ng", "-s", "150", "--stdout", plain]).stdout
        raw = subprocess.run(["ffmpeg", "-v", "error", "-i", "-", *to_raw], input=wav, capture_output=True,
                             check=True).stdout
    audio = np.frombuffer(raw, dtype=np.float32)
    loud = np.flatnonzero(np.abs(audio) > 0.01)
    audio = audio[max(0, loud[0] - 240):loud[-1] + 240].copy()
    ramp = np.linspace(0, 1, 120, dtype=np.float32)
    audio[:120] *= ramp
    audio[-120:] *= ramp[::-1]
    return 0.4 * audio / np.max(np.abs(audio))


def _music(samples: int, seed: int) -> np.ndarray:
    t = np.arange(samples) / RATE
    rng = np.random.default_rng(seed)
    tones = sum(np.sin(2 * np.pi * f * t + rng.uniform(0, 6)) for f in (196, 247, 294, 392 + 7 * seed))
    swell = 0.75 + 0.25 * np.sin(2 * np.pi * 0.3 * t + seed)
    return (0.02 * tones * swell + 0.004 * rng.standard_normal(samples)).astype(np.float32)


def script_audio(lines: Sequence[str], layout: str = "stereo", gap: float = 0.09, pause: float = 0.7,
                 lead: float = 1.0) -> tuple[np.ndarray, np.ndarray, list[Word], list[tuple[float, float, str]]]:
    """(voice, background, words, cues) for spoken lines. In 5.1 the voice is only in the centre."""
    at, pieces, words, cues = int(lead * RATE), [], [], []
    for line in lines:
        first = at
        for word in line.split():
            audio = speak(word)
            pieces.append((at, audio))
            words.append(Word(word, at / RATE, (at + len(audio)) / RATE))
            at += len(audio) + int(gap * RATE)
        cues.append((first / RATE, at / RATE, line))
        at += int(pause * RATE)
    channels, samples = LAYOUTS[layout], at + RATE
    voice = np.zeros((channels, samples), np.float32)
    for start, audio in pieces:
        for ch in [CENTRE] if channels == 6 else range(channels):
            voice[ch, start:start + len(audio)] = audio
    background = np.stack([_music(samples, ch) for ch in range(channels)])
    if channels == 6:
        background[3] = (0.05 * np.sin(2 * np.pi * 45 * np.arange(samples) / RATE)).astype(np.float32)
    return voice, background, words, cues


def write_wav(path: Path, audio: np.ndarray, layout: str) -> None:
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "f32le", "-ar", str(RATE), "-ac", str(audio.shape[0]),
                    "-channel_layout", layout, "-i", "-", "-c:a", "pcm_f32le", str(path)],
                   input=audio.T.astype("<f4").tobytes(), check=True, capture_output=True)


def read_audio(path: Path, stream: str = "0:a:0", rate: int = RATE) -> np.ndarray:
    """Decode one audio stream to float32 [channels, samples], with sample 0 at time 0 of the file.

    -copyts matters: an encoder's priming samples sit before time 0 in an MKV, and without it ffmpeg moves the
    whole track by that much (1024 samples for AAC, 256 for AC-3).
    MKV timestamps are whole milliseconds, so a track may still sit up to 48 samples off."""
    probe = run(["ffprobe", "-v", "error", "-select_streams", stream.split(":", 1)[1], "-show_entries",
                 "stream=channels", "-of", "default=nk=1:nw=1", path]).stdout.split()
    raw = run(["ffmpeg", "-v", "error", "-copyts", "-i", path, "-map", stream, "-af",
               "aresample=async=1:first_pts=0", "-ar", rate, "-f", "f32le", "-"]).stdout
    return np.frombuffer(raw, np.float32).reshape(-1, int(probe[0])).T


def srt(cues: Sequence[tuple[float, float, str]]) -> str:
    def stamp(s: float) -> str:
        ms = round(s * 1000)
        return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"
    return "".join(f"{i}\n{stamp(a)} --> {stamp(b)}\n{text}\n\n" for i, (a, b, text) in enumerate(cues, 1))


def make_clip(path: str | Path, lines: Sequence[str], layout: str = "stereo", *, subtitles: bool = True,
              extras: bool = True, lossless: bool = False, language: str = "eng") -> Clip:
    """Write an .mkv, .mp4 or .avi.

    extras adds a French-tagged second audio track (default off), a commentary track, a forced and a
    hearing-impaired subtitle, three chapters and global tags; MKV also gets two attachments.
    lossless stores FLAC in the MKV instead of AC-3 (5.1) or AAC. AVI gets one MP3 track and nothing else.
    """
    path = Path(path)
    kind = path.suffix.lower()
    voice, background, words, cues = script_audio(lines, layout)
    mix = voice + background
    length = mix.shape[1] / RATE
    attachments: list[str] = []
    with tempfile.TemporaryDirectory() as tmp_name:
        tmp = Path(tmp_name)
        write_wav(tmp / "main.wav", mix, layout)
        cmd: list[object] = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                             f"testsrc2=size=320x180:rate=24:duration={length:.3f}", "-i", tmp / "main.wav"]
        if kind == ".avi":
            run([*cmd, "-map", "0:v", "-map", "1:a", "-c:v", "mpeg4", "-c:a", "libmp3lame", "-ac", "2", path])
            return Clip(path, layout, cues, words, mix, voice, background)
        maps: list[object] = ["-map", "0:v", "-map", "1:a"]
        meta: list[object] = ["-metadata:s:a:0", f"language={language}", "-metadata:s:a:0", "title=Main",
                              "-disposition:a:0", "default", "-metadata", "title=Generated clip"]
        main = "flac" if lossless and kind == ".mkv" else "ac3" if layout == "5.1" else "aac"
        codecs: list[object] = ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a:0", main]
        if main == "flac":
            codecs += ["-sample_fmt:a:0", "s32", "-strict", "-2"]
        inputs = 2
        if extras:
            for name, freq in (("fra", 330), ("commentary", 220)):
                write_wav(tmp / f"{name}.wav", np.stack([0.1 * np.sin(
                    2 * np.pi * freq * np.arange(mix.shape[1]) / RATE, dtype=np.float32)] * 2), "stereo")
                cmd += ["-i", tmp / f"{name}.wav"]
                maps += ["-map", f"{inputs}:a"]
                inputs += 1
            codecs += ["-c:a:1", "aac", "-c:a:2", "aac"]
            meta += ["-metadata:s:a:1", "language=fra", "-metadata:s:a:1", "title=Français", "-disposition:a:1", "0",
                     "-metadata:s:a:2", "language=eng", "-metadata:s:a:2", "title=Commentary",
                     "-disposition:a:2", "comment"]
        if subtitles:
            sets = [("full", cues, "English", "default")]
            if extras:
                sets += [("forced", cues[:1], "Forced", "forced"), ("sdh", cues, "SDH", "hearing_impaired")]
            for n, (name, part, title, flag) in enumerate(sets):
                (tmp / f"{name}.srt").write_text(srt(part), encoding="utf-8")
                cmd += ["-i", tmp / f"{name}.srt"]
                maps += ["-map", f"{inputs}:s"]
                inputs += 1
                meta += [f"-metadata:s:s:{n}", "language=eng", f"-metadata:s:s:{n}", f"title={title}",
                         f"-disposition:s:{n}", flag]
            codecs += ["-c:s", "mov_text" if kind == ".mp4" else "srt"]
        if extras:
            third = int(length * 1000 / 3)
            chapters = ";FFMETADATA1\ntitle=Generated clip\ncomment=synthetic\n" + "".join(
                f"[CHAPTER]\nTIMEBASE=1/1000\nSTART={third * i}\nEND={third * (i + 1)}\ntitle=Part {i + 1}\n"
                for i in range(3))
            (tmp / "meta.txt").write_text(chapters, encoding="utf-8")
            cmd += ["-i", tmp / "meta.txt"]
            maps += ["-map_metadata", inputs, "-map_chapters", inputs]
            if kind == ".mkv":
                for n, (name, mime) in enumerate((("Test Font.ttf", "font/ttf"), ("notes.txt", "text/plain"))):
                    (tmp / name).write_bytes(bytes(range(256)) * (8 + n))
                    maps += ["-attach", tmp / name, f"-metadata:s:t:{n}", f"mimetype={mime}",
                             f"-metadata:s:t:{n}", f"filename={name}"]
                    attachments.append(name)
        run([*cmd, *maps, *codecs, *meta, path])
    return Clip(path, layout, cues, words, mix, voice, background, attachments)


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 3:
        raise SystemExit("usage: python3 -m contract.media OUT.mkv|.mp4|.avi mono|stereo|5.1 [LINE...]")
    clip = make_clip(sys.argv[1], sys.argv[3:] or ["We should look at the garden today.",
                                                   "What the banana are you doing?",
                                                   "Nothing at all, my friend."], sys.argv[2])
    for w in clip.words:
        print(f"{w.start:8.3f} {w.end:8.3f} {w.text}")
