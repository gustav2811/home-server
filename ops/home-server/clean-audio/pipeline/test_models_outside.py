"""With the real models: a voice that is also in the front speakers, and what the checker's vocabulary lacks. Skips
without CLEAN_AUDIO_MODELS."""
import os
import tempfile
import unittest
from pathlib import Path

from contract.config import load_config, normalise
from contract.media import make_clip
from contract.record import PROCESSING

from pipeline import audio
from pipeline.build import make_pipeline, make_recogniser
from pipeline.cases import WORDS, rewritten, voice_left
from pipeline.standins import FixedJudge

MODELS = os.environ.get("CLEAN_AUDIO_MODELS")
LINES = ["What the banana are you doing?"]


@unittest.skipUnless(MODELS, "SKIPPED: needs CLEAN_AUDIO_MODELS, a folder with the speech and voice models")
class RealModels(unittest.TestCase):
    def test_surround_with_the_voice_in_the_front_speakers_too(self):
        with tempfile.TemporaryDirectory() as tmp:
            clip = make_clip(Path(tmp) / "a.mkv", LINES, "5.1", subtitles=False, extras=False)
            clip.voice[:2] = 0.25 * clip.voice[2]
            clip.mix = clip.voice + clip.background
            rewritten(clip, Path(tmp) / "b.mkv")
            r = make_pipeline(load_config(), WORDS, MODELS, FixedJudge()).process(clip.path, "b.mkv", "film",
                                                                                Path(tmp) / "work")
            self.assertEqual((r.record.status, {e["method"] for e in r.details["edits"]}),
                             (PROCESSING, {"mix-separate"}))
            for channel in (0, 1, 2):
                self.assertLess(abs(voice_left(clip, r, clip.find("banana")[0], channel)), 0.1)
            stream = audio.probe(r.clean_audio).audio[0]
            for mix in audio.listening_mixes(stream):
                wav = audio.listening_wav(r.clean_audio, stream, Path(tmp) / "c.wav", mix)
                for which in ("recogniser", "checker"):
                    heard = {normalise(t.text) for t in make_recogniser(which, load_config(), MODELS).listen(wav, "en")}
                    self.assertTrue("banana" not in heard and "doing" in heard, (mix, which, heard))

    def test_words_the_checker_can_never_hear(self):
        checker = make_recogniser("checker", load_config(), MODELS)
        self.assertEqual(checker.missing({"banana", "turnip", "bananaturnip"}), ["bananaturnip"])


if __name__ == "__main__":
    unittest.main()
