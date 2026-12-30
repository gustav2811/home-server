"""Shared by the tests that take whole titles through the pipeline on generated clips, with stand-ins for the speech and
voice models (see standins.py)."""
import atexit
import functools
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

import numpy as np

from contract.config import WordList, load_config
from contract.media import RATE, make_clip, read_audio

from pipeline.run import CleanPipeline
from pipeline.standins import Ear, FixedJudge, TrueBackground, remove_everything

WORDS = WordList.load(Path(__file__).parent.parent / "words.example.json")
LINES = ["We look at the garden.", "What the banana are you doing?", "Banana you, Tom."]
VOCABULARY = " ".join(LINES).split()


_clips = tempfile.TemporaryDirectory(prefix="clean-audio-clips-")
atexit.register(_clips.cleanup)


@functools.lru_cache(maxsize=None)
def shared(lines, kind, layout, options):
    folder = Path(tempfile.mkdtemp(dir=_clips.name))
    return make_clip(folder / f"a{kind}", lines, layout, **dict(options))


def clip_of(lines=LINES, kind=".mkv", layout="stereo", **options):
    """Clips are only read, so tests share them."""
    return shared(tuple(lines), kind, layout, tuple(options.items()))


def rewritten(clip, path):
    """The clip's own mix, after a test changed it, without subtitles."""
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "f32le", "-ar", str(RATE), "-ac", str(len(clip.mix)),
                    "-channel_layout", clip.layout, "-i", "-", "-c:a", "flac", "-sample_fmt", "s32", "-strict", "-2",
                    "-metadata:s:a:0", "language=eng", str(path)], input=clip.mix.T.astype("<f4").tobytes(), check=True)
    clip.path = path
    return clip


def keep(*groups):
    """A judge that keeps every word of these groups."""
    def answer(request):
        out = json.loads(remove_everything(request))
        for d, f in zip(out["decisions"], request["flagged"]):
            if f["category"] in groups:
                d |= {"decision": "keep", "cut": None,
                      "keep_kind": {"blasphemy": "sincere", "crude": "innocent"}.get(f["category"], "story")}
        return out
    return FixedJudge(answer)


def deaf_to(words, *deaf):
    return [w for w in words if w.lower().strip(".,!?") not in deaf]


def voice_left(clip, result, word, channel=0):
    """The share of the voice that is left where a word was said."""
    after, a, b = read_audio(result.clean_audio)[channel], int(word.start * RATE), int(word.end * RATE)
    voice = clip.voice[channel, a:b].astype(np.float64)
    return float((voice * (after[a:b] - clip.background[channel, a:b])).sum() / (voice ** 2).sum())


def rms(x):
    return float(np.sqrt(np.mean(np.square(x, dtype=np.float64))))


def cuts(request):
    """Takes the word before with it when that is "the", as a judge would."""
    texts = [t["text"].lower() for t in request["dialogue"]]
    answer = json.loads(remove_everything(request))
    for d in answer["decisions"]:
        if d["cut"][0] and texts[d["cut"][0] - 1] == "the":
            d["cut"][0] -= 1
    return answer


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def run_clip(self, clip, *, judge=None, first=None, checker=None, separator=None, config=None, store=None,
                 clock=None, vocabulary=VOCABULARY, kind="film", words=WORDS, **kw):
        self.first = first or Ear(vocabulary, "stand-in:first", early=0.15)
        self.checker = checker or Ear(vocabulary, "stand-in:checker", aligns=True)
        pipe = CleanPipeline(config or load_config(), words, self.first, self.checker, judge or FixedJudge(cuts),
                             separator or TrueBackground(clip), store,
                             **({"clock": clock} if clock else {}))
        return pipe.process(clip.path, clip.path.name, kind, self.tmp / "work", **kw)

    def assert_clean(self, clip, result, gone, spoiled=()):
        """`gone` words sound like the background, `spoiled` ones may be damaged, and all others are untouched."""
        before, after = read_audio(clip.path), read_audio(result.clean_audio)
        n = min(before.shape[1], after.shape[1], clip.mix.shape[1])
        speech = [2] if clip.layout == "5.1" else list(range(len(before)))
        for w in clip.words:
            a, b = int(w.start * RATE), min(n, int(w.end * RATE))
            now = after[speech, a:b]
            # AAC adds noise of its own, so "the same" is a small difference, not none.
            moved = 20 * np.log10(rms(now - before[speech, a:b]) / rms(clip.voice[speech, a:b]))
            voice = clip.voice[speech, a:b].astype(np.float64)
            left = 20 * np.log10(max(1e-5, abs((voice * (now - clip.background[speech, a:b])).sum()
                                               / (voice ** 2).sum())))
            with self.subTest(word=w.text, at=round(w.start, 2)):
                if w in gone:
                    self.assertLess(left, -26)
                    self.assertLess(rms(now), 1.6 * rms(clip.background[speech, a:b]))
                elif w not in spoiled:
                    self.assertLess(moved, -14)
