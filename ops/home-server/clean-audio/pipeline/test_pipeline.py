"""Whole titles on generated clips, with stand-ins for the speech and voice models (see standins.py): the word must be
gone from the finished file, judged by the clip's true background, and nothing else may change."""
import functools
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from contract.config import WordList, load_config
from contract.interfaces import JudgeUnavailable
from contract.media import RATE, make_clip, read_audio
from contract.record import FAILED, HELD, KEEP, NOTHING, PROCESSING, REMOVE, Store

from pipeline import audio
from pipeline.cut import Cutter
from pipeline.remove import make_method
from pipeline.run import WAITING, CleanPipeline
from pipeline.standins import Ear, FixedJudge, TrueBackground, remove_everything

WORDS = WordList.load(Path(__file__).parent.parent / "words.example.json")
LINES = ["We look at the garden.", "What the banana are you doing?", "Banana you, Tom."]
VOCABULARY = " ".join(LINES).split()
LISTED = {"banana", "turnip", "pumpkin", "cucumber"}


def setUpModule():
    global _clips
    _clips = tempfile.TemporaryDirectory()
    unittest.addModuleCleanup(_clips.cleanup)
    unittest.addModuleCleanup(shared.cache_clear)


@functools.lru_cache(maxsize=None)
def shared(lines, kind, layout, options):
    folder = Path(tempfile.mkdtemp(dir=_clips.name))
    return make_clip(folder / f"a{kind}", lines, layout, **dict(options))


def clip_of(lines=LINES, kind=".mkv", layout="stereo", **options):
    """Clips are only read, so tests share them."""
    return shared(tuple(lines), kind, layout, tuple(options.items()))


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
                 clock=None, vocabulary=VOCABULARY, kind="film", **kw):
        self.first = first or Ear(vocabulary, "stand-in:first", early=0.15)
        self.checker = checker or Ear(vocabulary, "stand-in:checker", aligns=True)
        pipe = CleanPipeline(config or load_config(), WORDS, self.first, self.checker, judge or FixedJudge(cuts),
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


class Checking(Case):
    def test_a_word_only_the_checker_hears(self):
        clip = clip_of(LINES, subtitles=False, extras=False)
        deaf = Ear([w for w in VOCABULARY if "anana" not in w], "stand-in:first")
        r = self.run_clip(clip, first=deaf)
        self.assertEqual(r.record.status, PROCESSING)
        self.assertEqual({(w.source, w.decided_by) for w in r.record.words}, {("self-check", "self-check")})
        self.assertEqual(r.details["guessed_times"], [])
        self.assert_clean(clip, r, clip.find("banana"), [w for w in clip.words if w.text.startswith("you")])

    def test_two_against_one(self):
        """The subtitles and the first recogniser agree on "garden"; only the checker makes something of it."""
        clip = clip_of(LINES[:1], extras=False)
        ear = Ear(VOCABULARY, "stand-in:checker", mishears={"garden": "turnip"})
        r = self.run_clip(clip, checker=ear)
        self.assertEqual(r.record.status, NOTHING)
        self.assertTrue(r.details["checks"][0][0]["outvoted"])

    def test_a_cut_in_the_wrong_place_is_moved(self):
        clip = clip_of(LINES, extras=False)
        r = self.run_clip(clip, first=Ear(VOCABULARY, "stand-in:first", early=0.7),
                          checker=Ear(VOCABULARY, "stand-in:checker"),  # can't align, so the first try misses
                          config=load_config(judge={"max_extra_cut_words": 0}), judge=FixedJudge())
        self.assertEqual(r.record.status, PROCESSING)
        self.assertGreater(len(r.details["checks"]), 1)
        after = read_audio(r.clean_audio)
        for w in clip.find("banana"):
            a, b = int(w.start * RATE), int(w.end * RATE)
            self.assertLess(rms(after[:, a:b]), 0.35 * rms(clip.voice[:, a:b]))

    def test_a_poor_separation_ends_in_silence(self):
        clip = clip_of(LINES, extras=False)
        r = self.run_clip(clip, separator=TrueBackground(clip, spoils=0.9))
        self.assertEqual(r.record.status, PROCESSING)
        self.assertEqual({e["strength"] for e in r.details["edits"]}, {2})
        after = read_audio(r.clean_audio)
        for w in clip.find("banana"):
            self.assertLess(rms(after[:, int(w.start * RATE):int(w.end * RATE)]), 0.003)

    def test_a_word_that_wont_go_fails_the_title(self):
        class Stubborn(Ear):
            def listen(self, wav, language=None):
                heard = super().listen(wav, language)
                heard[0].text = "banana"
                return heard
        clip = clip_of(LINES, subtitles=False, extras=False)
        r = self.run_clip(clip, checker=Stubborn(VOCABULARY, "stand-in:checker"))
        self.assertEqual((r.record.status, r.record.failures, r.clean_audio), (FAILED, 1, None))
        self.assertIn("still heard", r.record.error)
        self.assertEqual(len(r.details["checks"]), 3)

    def test_the_checker_must_differ(self):
        with self.assertRaises(ValueError):
            CleanPipeline(load_config(), WORDS, Ear([], "a"), Ear([], "a"), FixedJudge(), None)


class Holding(Case):
    def test_the_judge_is_away(self):
        clip = clip_of(LINES, extras=False)
        store, now = Store(self.tmp / "state"), datetime(2026, 1, 1, tzinfo=timezone.utc)
        away = FixedJudge(lambda r: JudgeUnavailable("down"))

        def attempt(hours, judge=away):
            r = self.run_clip(clip, judge=judge, store=store, clock=lambda: now + timedelta(hours=hours))
            store.save_transcript(r.transcript)
            if r.record.status != PROCESSING:
                store.save(r.record)
            return r
        first = attempt(0)
        self.assertEqual((first.record.status, first.record.hold_reason), (HELD, WAITING + now.isoformat()))
        self.assertIsNone(first.clean_audio)
        second = attempt(23)
        self.assertEqual((second.record.status, second.record.hold_reason), (HELD, first.record.hold_reason))
        self.assertEqual((self.first.calls, second.details["transcript"]), (0, "saved"))  # not listened to again
        back = attempt(23, FixedJudge())
        self.assertEqual((back.record.status, back.record.needs_rejudge), (PROCESSING, False))
        third = attempt(24.1)
        self.assertEqual((third.record.status, third.record.needs_rejudge), (PROCESSING, True))
        self.assertEqual({w.decided_by for w in third.record.words}, {"fallback"})

    def test_a_judge_that_talks_nonsense_is_away_too(self):
        clip = clip_of(LINES[:2], extras=False)
        r = self.run_clip(clip, judge=FixedJudge(["no", "still no"]))
        self.assertEqual(r.record.status, HELD)
        self.assertIn("two unusable answers", r.details["judge_error"])

    def test_foreign_dialogue_and_burned_in_subtitles(self):
        clip = clip_of(LINES[:2], extras=False, language="jpn")
        self.assertEqual(self.run_clip(clip).record.status, HELD)
        r = self.run_clip(clip, config=load_config(hold={"foreign_dialogue": False}))
        self.assertEqual(r.record.status, PROCESSING)
        clip = clip_of(LINES[:2], extras=False)
        r = self.run_clip(clip, burned_in=True)
        self.assertEqual((r.record.status, r.record.hold_reason), (HELD, "burned-in subtitles"))

    def test_the_version_follows_what_matters(self):
        def version(**kw):
            return CleanPipeline(load_config(**kw), WORDS, Ear([], "a"), Ear([], "b"), FixedJudge(), None).version.id
        self.assertEqual(version(), version(judge={"claude": "/elsewhere"}))
        self.assertNotEqual(version(), version(audio={"fade": 0.03}))
        self.assertNotEqual(version(), version(judge={"story_moments": False}))


if __name__ == "__main__":
    unittest.main()
