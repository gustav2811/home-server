"""The whole pipeline with the real speech and voice models. Only the judge is a stand-in. Skips without
CLEAN_AUDIO_MODELS."""
import json
import os
import tempfile
import unittest
from pathlib import Path

import numpy as np

from contract.config import WordList, load_config, normalise
from contract.media import RATE, make_clip, read_audio
from contract.record import PROCESSING

from pipeline import audio
from pipeline.build import make_pipeline, make_recogniser
from pipeline.standins import FixedJudge, remove_everything

MODELS = os.environ.get("CLEAN_AUDIO_MODELS")
WORDS = WordList.load(Path(__file__).parent.parent / "words.example.json")
# "turnip" is here because these small recognisers mishear it: only the subtitles know.
LINES = ["What the banana are you doing?", "I put the cucumber in the kitchen.", "That turnip came home late."]


@unittest.skipUnless(MODELS, "SKIPPED: needs CLEAN_AUDIO_MODELS, a folder with the speech and voice models")
class RealModels(unittest.TestCase):
    def check(self, layout, **clip_options):
        with tempfile.TemporaryDirectory() as tmp:
            clip = make_clip(Path(tmp) / "a.mkv", LINES, layout, **clip_options)
            pipe = make_pipeline(load_config(), WORDS, MODELS, FixedJudge(lambda r: json.loads(remove_everything(r))))
            r = pipe.process(clip.path, "a.mkv", "film", Path(tmp) / "work")
            self.assertEqual((r.record.status, r.record.error), (PROCESSING, None))
            before, after = read_audio(clip.path), read_audio(r.clean_audio)
            n = min(before.shape[1], after.shape[1])
            speech = [2] if layout == "5.1" else [0, 1]
            gone = [w for w in clip.words if normalise(w.text) in ("banana", "cucumber", "turnip")]
            self.assertEqual(len(r.record.removed), len(gone), r.record.words)
            for w, found in zip(gone, r.record.removed):
                self.assertTrue(-0.12 < found.cut_start - w.start < 0.02 and -0.02 < found.cut_end - w.end < 0.13,
                                (w, found))
            for w in clip.words:
                a, b = int(w.start * RATE), min(n, int(w.end * RATE))
                voice, truth = clip.voice[speech, a:b], clip.background[speech, a:b]
                if w in gone:       # what is left is the music, not the voice
                    off = after[speech, a:b] - truth
                    self.assertLess(10 * np.log10((off ** 2).sum() / (voice ** 2).sum()), -15, w)
                    self.assertGreater((after[speech, a:b] ** 2).sum(), 0.3 * (truth ** 2).sum(), w)
                else:
                    off = after[speech, a:b] - before[speech, a:b]
                    self.assertLess(10 * np.log10((off ** 2).sum() / (voice ** 2).sum()), -14, w)
            # And by ear: the second recogniser hears everything else.
            wav = audio.listening_wav(r.clean_audio, audio.probe(r.clean_audio).audio[0], Path(tmp) / "c.wav")
            heard = {normalise(t.text) for t in make_recogniser("checker", load_config(), MODELS).listen(wav)}
            self.assertFalse({"banana", "cucumber", "turnip"} & heard)
            self.assertTrue({"what", "are", "you", "doing", "put", "kitchen"} <= heard, heard)
            text = r.clean_subtitles.read_text("utf-8").lower()
            for word in ("banana", "cucumber", "turnip"):
                self.assertNotIn(word, text)
            return r

    def test_stereo(self):
        r = self.check("stereo")
        self.assertEqual([w.source for w in r.record.words], ["both", "both", "subtitle"])
        self.assertEqual(r.details["guessed_times"], [])

    def test_surround(self):
        r = self.check("5.1", extras=False)
        self.assertEqual({e["method"] for e in r.details["edits"]}, {"centre-separate"})


if __name__ == "__main__":
    unittest.main()
