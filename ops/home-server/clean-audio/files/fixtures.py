"""Shared by the tests: small generated clips, clean tracks, a library in a temporary folder, a quiet drive."""
from __future__ import annotations

import atexit
import functools
import hashlib
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import numpy as np

from contract import media
from contract.config import load_config
from contract.interfaces import Addition
from contract.record import Fingerprint

from .compare import compare, probe
from .drive import Drive
from .replacer import SafeReplacer

LINES = ["We like the banana garden.", "Nothing else."]
_CACHE = Path(tempfile.mkdtemp(prefix="files-tests-"))
_OWNER = os.getpid()
atexit.register(lambda: os.getpid() == _OWNER and shutil.rmtree(_CACHE, ignore_errors=True))


@functools.lru_cache(maxsize=None)
def clip(name: str) -> media.Clip:
    """`name` such as 5.1.mkv, stereo.mp4 or stereo.avi. laced-* is remuxed by mkvmerge, like most real MKVs."""
    if name.startswith("laced-"):
        base = clip(name.removeprefix("laced-"))
        path = _CACHE / name
        media.run(["mkvmerge", "-q", "-o", path, base.path])
        return media.Clip(**{**vars(base), "path": path})
    layout, _, ext = name.rpartition(".")
    return media.make_clip(_CACHE / name, LINES, layout)


@functools.lru_cache(maxsize=None)
def additions(name: str, code: str = "mis", title: str = "Clean") -> list[Addition]:
    """A stand-in clean track: the original's own sound, so its timing can be measured against it."""
    source = clip(name)
    audio, wav, srt = (_CACHE / f"{name}.{code}{ext}" for ext in (".m4a", ".wav", ".srt"))
    sound = media.read_audio(source.path)
    media.write_wav(wav, sound, {1: "mono", 2: "stereo", 6: "5.1"}[sound.shape[0]])
    media.run(["ffmpeg", "-v", "error", "-y", "-i", wav, "-c:a", "aac", audio])
    srt.write_text(media.srt([(a, b, t.replace("banana ", "")) for a, b, t in source.lines]), encoding="utf-8")
    return [Addition(audio, "audio", code, title), Addition(srt, "subtitle", code, "Clean")]


class Quiet:
    """An error source with nothing to report."""

    def __init__(self):
        self.now = {"boot": "b", "seq": 1, "counters": {"device errors": 0, "filesystem errors": 0}}
        self.lines: list[str] | None = []
        self.asked: list[float] = []       # from when on the log was wanted

    def snapshot(self, device):
        return {**self.now, "counters": dict(self.now["counters"])}

    def log(self, device, since, earlier):
        self.asked.append(since)
        return self.lines


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def decodes(path: Path) -> bool:
    """Every stream plays from start to end without a complaint."""
    res = subprocess.run(["ffmpeg", "-v", "error", "-xerror", "-copyts", "-i", str(path), "-map", "0:v", "-map", "0:a", "-f", "null",
                          "-"], capture_output=True, stdin=subprocess.DEVNULL)
    return res.returncode == 0 and not res.stderr.strip()


def lag(path: Path, a: int, b: int) -> int:
    """How many samples audio track b runs behind track a."""
    x, y = (media.read_audio(path, f"0:a:{n}") for n in (a, b))
    x, y = x[min(2, len(x) - 1)], y[min(2, len(y) - 1)]
    size = 1 << (len(x) + len(y)).bit_length()
    match = np.fft.irfft(np.fft.rfft(y, size) * np.conj(np.fft.rfft(x, size)), size)
    best = int(np.argmax(match))
    return best - size if best > size // 2 else best


class AnyDrive(Drive):
    """Counts as configured, because a temporary folder has no drive of its own to name in the config."""
    configured = True


class Library(unittest.TestCase):
    """A library, a holding folder and a state folder. `root` may be a mounted drive."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.lay_out(self.tmp / "drive")

    def shas(self, folder: Path) -> list[str]:
        return [sha(p) for p in sorted(folder.rglob("*")) if p.is_file()]

    def lay_out(self, root: Path) -> None:
        self.root = root
        self.lib, self.hold, self.state = root / "household", root / "holding", self.tmp / "state"
        (self.lib / "movies").mkdir(parents=True, exist_ok=True)
        self.errors = Quiet()
        self.cfg = load_config(library_root=str(self.lib), state_dir=str(self.state), holding_dir=str(self.hold),
                               files={"min_free_gb": 0})
        self.saved: list[tuple[Path, Fingerprint]] = []
        self.time = 1_000_000.0

    def put(self, name: str, as_name: str | None = None) -> Path:
        path = self.lib / "movies" / (as_name or f"Film{Path(name).suffix}")
        shutil.copyfile(clip(name).path, path)
        return path

    def replacer(self, downloads=None, on_step=lambda s: None) -> SafeReplacer:
        clock = lambda: self.time  # noqa: E731
        return SafeReplacer(self.cfg, downloads, on_step=on_step, clock=clock,
                            drive=AnyDrive(self.cfg, errors=self.errors, clock=clock))

    def save(self, path: Path, mark: Fingerprint) -> None:
        self.saved.append((path, mark))

    def swap(self, source: Path, name: str, replacer: SafeReplacer | None = None, dry_run: bool = False, **kw):
        return (replacer or self.replacer()).replace(source, additions(name, **kw), Fingerprint.of(source), self.save,
                                                     dry_run=dry_run)

    def visible(self) -> list[str]:
        return sorted(str(p.relative_to(self.lib)) for p in self.lib.rglob("*") if p.is_file())

    def assertComplete(self, original: Path, new: Path) -> None:
        """`new` plays, and holds everything from the original."""
        self.assertTrue(decodes(new), new)
        self.assertEqual(compare(original, new).differences, [])

    @staticmethod
    def languages(path: Path) -> list[str | None]:
        return [s.get("tags", {}).get("language") for s in probe(path).streams]
