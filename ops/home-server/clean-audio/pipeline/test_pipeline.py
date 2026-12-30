"""Whole titles on generated clips, with stand-ins for the speech and voice models: the word must be gone from the
finished file, judged by the clip's true background, and nothing else may change."""
import json
import unittest

import numpy as np

from contract.config import load_config
from contract.media import RATE
from contract.record import KEEP, NOTHING, PROCESSING, REMOVE

from pipeline import audio
from pipeline.cases import LINES, Case, clip_of
from pipeline.cut import Cutter
from pipeline.remove import make_method
from pipeline.standins import FixedJudge, TrueBackground, remove_everything


class Titles(Case):
    def test_stereo_and_surround(self):
        for layout, kind in (("stereo", ".mkv"), ("5.1", ".mkv"), ("stereo", ".mp4")):
            with self.subTest(layout=layout, kind=kind):
                clip = clip_of(LINES, kind, layout)
                r = self.run_clip(clip)
                self.assertEqual((r.record.status, r.record.error), (PROCESSING, None))
                gone = [*clip.find("banana"), clip.words[clip.words.index(clip.find("banana")[0]) - 1],
                        clip.words[clip.words.index(clip.find("banana")[1]) + 1]]  # "banana you" is a phrase
                self.assert_clean(clip, r, gone)
                info = audio.probe(r.clean_audio)
                source = audio.probe(clip.path).audio[0]
                self.assertEqual((info.audio[0].codec, info.audio[0].channels), ("aac", source.channels))
                self.assertLess(abs(info.duration - clip.mix.shape[1] / RATE), 0.1)
                text = r.clean_subtitles.read_text("utf-8")
                self.assertIn("What are you doing?", text)
                self.assertIn("\nTom.\n", text)
                self.assertNotIn("banana", text.lower())
                self.assertRegex(r.record.version, r"^[0-9a-f]{12}$")
                for w in r.record.words:
                    self.assertTrue(w.cut_start <= w.start < w.end <= w.cut_end)
                for edit in r.details["edits"]:
                    self.assertTrue(0.2 < edit["gap"] < 1.5)
                    self.assertLess(edit["leftover"], -30)
                self.assertEqual(r.details["guessed_times"], [])

    def test_pcm_outside_the_cuts_is_bit_identical(self):
        clip = clip_of(LINES, ".mkv", "5.1")
        r = self.run_clip(clip)
        stream = audio.probe(clip.path).audio[0]
        cutter = Cutter(clip.path, stream, r.record.duration, r.transcript.tokens,
                        make_method("centre-separate", TrueBackground(clip)), load_config(), self.tmp)
        cutter.settled = {w.id for w in r.record.words}
        patches, _ = cutter.update(r.record.words)
        before = np.concatenate(list(audio.blocks(clip.path, stream)), axis=1)
        after = np.concatenate(list(audio.patched(clip.path, stream, patches)), axis=1)
        same = np.ones(before.shape[1], bool)
        for w in r.record.removed:
            same[round(w.cut_start * RATE) - 2:round(w.cut_end * RATE) + 2] = False
        self.assertEqual(before.shape, after.shape)
        self.assertTrue(np.array_equal(before[:, same], after[:, same]))
        others = [0, 1, 3, 4, 5]    # only the centre was touched
        self.assertTrue(np.array_equal(before[others], after[others]))
        self.assertFalse(np.array_equal(before[2], after[2]))
        self.assertEqual(cutter.update(r.record.words)[0], patches)  # nothing changed, nothing redone

    def test_no_subtitles(self):
        clip = clip_of(LINES, subtitles=False, extras=False)
        r = self.run_clip(clip)
        self.assertEqual({w.source for w in r.record.words}, {"asr"})
        text = r.clean_subtitles.read_text("utf-8")
        self.assertNotIn("banana", text)
        self.assertIn("doing", text)

    def test_nothing_to_remove(self):
        lines = LINES[:1]
        r = self.run_clip(clip_of(lines, extras=False))
        self.assertEqual((r.record.status, r.record.words, r.clean_audio, r.clean_subtitles), (NOTHING, [], None, None))
        self.assertEqual(self.checker.calls, 1)  # the second opinion is asked all the same
        r = self.run_clip(clip_of(lines))  # has a French track too
        self.assertEqual((r.record.status, r.record.words), (PROCESSING, []))
        self.assertTrue(r.clean_audio.exists() and r.clean_subtitles.exists())

    def test_kept_words_stay_and_dont_count_against_it(self):
        def keep_first(request):
            answer = json.loads(remove_everything(request))
            answer["decisions"][0] |= {"decision": "keep", "keep_kind": "story", "cut": None}
            return answer
        clip = clip_of(LINES, extras=False)
        r = self.run_clip(clip, judge=FixedJudge(keep_first))
        self.assertEqual([w.decision for w in r.record.words], [KEEP, REMOVE])
        self.assertEqual(r.record.status, PROCESSING)
        self.assertIn("banana are", r.clean_subtitles.read_text("utf-8"))
        second = clip.find("banana")[1]
        self.assert_clean(clip, r, [second, clip.words[clip.words.index(second) + 1]])

    def test_very_sweary(self):
        clip = clip_of(LINES, extras=False)
        r = self.run_clip(clip)
        self.assertTrue(r.record.very_sweary)
        self.assertRegex(r.audio_title, r"^Clean version: heavily edited, about [\d.]+ gaps a minute\.$")
        r = self.run_clip(clip, config=load_config(warning={"very_sweary_per_minute": 100}))
        self.assertEqual((r.record.very_sweary, r.audio_title), (False, "Clean"))


if __name__ == "__main__":
    unittest.main()
