"""5.1 where the centre isn't the only place with a voice."""
import unittest

import numpy as np

from contract.config import load_config
from contract.media import RATE, make_clip, read_audio
from contract.record import PROCESSING

from pipeline.cases import LINES, VOCABULARY, WORDS, Case, rewritten, rms, voice_left
from pipeline.run import CleanPipeline
from pipeline.standins import Ear, FixedJudge


class OutsideTheCentre(Case):
    def clip(self, lines=LINES):
        return make_clip(self.tmp / "a.mkv", lines, "5.1", subtitles=False, extras=False)

    def test_a_copy_of_the_voice_in_the_front_speakers_goes_too(self):
        for share in (0.5, 0.1):
            clip = self.clip()
            clip.voice[:2] = share * np.roll(clip.voice[2], 480)  # 10 ms later
            clip.mix = clip.voice + clip.background
            rewritten(clip, self.tmp / "b.mkv")
            r = self.run_clip(clip)
            with self.subTest(share=share):
                self.assertEqual(r.record.status, PROCESSING)
                self.assertEqual({e["method"] for e in r.details["edits"]}, {"mix-separate"})
                for w in clip.find("banana"):
                    for channel in (0, 1, 2):
                        self.assertLess(abs(voice_left(clip, r, w, channel)), 0.1)

    def test_a_word_only_heard_outside_the_centre(self):
        """Somebody on the left while the centre is loud: lost in the main mix. After that no cut trusts the centre alone."""
        clip = self.clip([*LINES, "Turnip house"])
        w = clip.find("turnip")[0]
        a, b = int(w.start * RATE) - 100, int(w.end * RATE) + 100
        clip.voice[0, a:b], clip.voice[2, a:b] = clip.voice[2, a:b], 0
        clip.background[2, a:b] += np.random.default_rng(1).normal(0, 0.15, b - a).astype(np.float32)
        clip.mix = clip.voice + clip.background
        rewritten(clip, self.tmp / "b.mkv")
        r = self.run_clip(clip, vocabulary=[*VOCABULARY, "turnip", "house"])
        self.assertEqual(r.record.status, PROCESSING)
        self.assertLess(abs(voice_left(clip, r, w)), 0.2)
        self.assertEqual([(c["text"], c["outside"]) for c in r.details["checks"][0]], [("turnip", True)])
        self.assertEqual({e["method"] for e in r.details["edits"]}, {"mix-separate"})

    def test_without_a_voice_model_everything_goes_silent_there(self):
        clip = self.clip()
        clip.voice[:2] = 0.5 * clip.voice[2]
        clip.mix = clip.voice + clip.background
        rewritten(clip, self.tmp / "b.mkv")
        pipe = CleanPipeline(load_config(audio={"remover": "centre-mute"}), WORDS, Ear(VOCABULARY, "a"),
                             Ear(VOCABULARY, "b", aligns=True), FixedJudge(), None)
        r = pipe.process(clip.path, "b.mkv", "film", self.tmp / "work")
        self.assertEqual(r.record.status, PROCESSING)
        for w in clip.find("banana"):
            self.assertLess(rms(read_audio(r.clean_audio)[0, int(w.start * RATE):int(w.end * RATE)]), 0.003)


if __name__ == "__main__":
    unittest.main()
