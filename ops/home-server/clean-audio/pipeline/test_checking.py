"""The second listen: what it finds, what is done about it, and what it leaves alone."""
import unittest
from types import SimpleNamespace
from unittest import mock

from contract.config import WordList, load_config
from contract.media import RATE, make_clip, read_audio, script_audio, srt
from contract.record import FAILED, HELD, KEEP, NOTHING, PROCESSING, REMOVE, Token, WordRecord

from pipeline.cases import LINES, VOCABULARY, WORDS, Case, clip_of, deaf_to, keep, rms, voice_left
from pipeline.run import WIDER, CleanPipeline, _Heard
from pipeline.standins import Ear, FixedJudge, TrueBackground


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
        r = self.run_clip(clip, checker=ear, config=load_config(check={"outvote_checker": True}))
        self.assertEqual(r.record.status, NOTHING)
        self.assertTrue(r.details["checks"][0][0]["outvoted"])
        r = self.run_clip(clip, checker=ear, config=load_config(check={"max_rounds": 0}))
        self.assertEqual(r.record.status, FAILED)  # by default anything heard counts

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

    def test_the_silence_spares_the_words_beside_it(self):
        lines = ["We look at the banana garden here"]
        clip = clip_of(lines, extras=False, lossless=True)
        r = self.run_clip(clip, vocabulary=lines[0].split(), judge=FixedJudge(),
                          separator=TrueBackground(clip, spoils=0.9))
        self.assertEqual((r.record.status, {e["strength"] for e in r.details["edits"]}), (PROCESSING, {2}))
        for beside in ("the", "garden"):
            self.assertGreater(voice_left(clip, r, clip.find(beside)[0]), 0.95, beside)
        self.assertEqual(r.clean_subtitles.read_text("utf-8").split("\n")[2], "We look at the garden here")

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

    def test_a_misplaced_cut_of_several_words_is_moved_too(self):
        lines = ["We look at the garden and here we go again now my friend.",
                 "Great pumpkin what is that thing over there."]
        clip, words = clip_of(lines, subtitles=False, extras=False), " ".join(lines).split()
        r = self.run_clip(clip, first=Ear(words, "stand-in:first", early=2.0), checker=Ear(words, "stand-in:checker"),
                          judge=FixedJudge())
        self.assertEqual((r.record.status, len(r.record.words)), (PROCESSING, 1))
        self.assert_clean(clip, r, [*clip.find("great"), *clip.find("pumpkin")])

    def test_a_cut_that_left_something_grows_on_both_sides(self):
        pipe = CleanPipeline(load_config(), WORDS, Ear([], "a"), Ear([], "b"), FixedJudge(), None)
        w = WordRecord("w0", 5.0, 5.4, "strong", "both", "banana", REMOVE, "x", [3], cut_tokens=[3], cut_start=4.9,
                       cut_end=5.5)

        def redo(cutter, spared=(), heard=(5.0, 5.45)):
            h = _Heard("strong", "banana", *heard, 0.9, [3], "w0", False, heard, False)
            return pipe._redo([h], [w], cutter, spared, last=False)
        cutter = SimpleNamespace(settled=set(), known={}, strength={}, narrow={}, wide=None, everywhere=False)
        spots = redo(cutter)
        self.assertAlmostEqual(w.cut_start, 4.9 - WIDER)
        self.assertAlmostEqual(w.cut_end, 5.5 + WIDER)
        self.assertEqual((cutter.settled, cutter.strength), ({"w0"}, {"w0": 1}))
        self.assertTrue(spots[0][0] < 1 and spots[0][1] > 9)
        redo(cutter, spared=[SimpleNamespace(start=5.55, end=6.0), SimpleNamespace(start=4.4, end=4.85)])
        self.assertEqual((w.cut_start, w.cut_end), (4.85, 5.55))

    def test_what_was_heard_in_the_end_is_kept(self):
        clip = clip_of(LINES, subtitles=False, extras=False)
        r = self.run_clip(clip, first=Ear(deaf_to(VOCABULARY, "banana"), "stand-in:first"))
        self.assertEqual(len(r.details["checks"]), 2)
        said = [t.text for t in r.heard.tokens]
        self.assertEqual((said[:5], said[-1]), (["we", "look", "at", "the", "garden"], "tom"))
        self.assertNotIn("banana", said)
        self.assertEqual((r.heard.title, r.heard.recogniser), (r.record.title, "stand-in:checker"))
        self.assertEqual([t.i for t in r.heard.tokens], list(range(len(said))))
        self.assertEqual(len(self.run_clip(clip_of(LINES[:1], extras=False)).heard.tokens), 5)  # nothing to remove

        def said_at(*places):       # and in a long title, only what was heard again is replaced
            return [Token(0, text, at, at + 0.4, "asr") for text, at in places]
        r.heard.tokens = said_at(("one", 5.0), ("banana", 20.0), ("two", 24.7), ("three", 40.0))
        pipe = CleanPipeline(load_config(), WORDS, Ear([], "a"), Ear([], "b"), FixedJudge(), None)
        again = pipe._heard(r, said_at(("four", 21.0), ("half", 24.7)), [(15.0, 25.0)])
        self.assertEqual([t.text for t in again.tokens], ["one", "four", "two", "three"])


class LongPauses(Case):
    """A phrase of words that aren't listed on their own, said slowly."""
    LIST = WordList.parse({"blasphemy": {"phrases": ["oh my garden"]}})
    LINES = ["We look at the kitchen.", "Oh my", "garden here you are."]

    def slow(self, pause, one_cue=False):
        def spoken(lines, layout="stereo", **kw):
            return script_audio(lines, layout, **kw | {"pause": pause})
        with mock.patch("contract.media.script_audio", spoken):
            clip = make_clip(self.tmp / "a.mkv", self.LINES, subtitles=False, extras=False)
        first, (a, _, x), (_, b, y) = clip.lines
        (self.tmp / "a.en.srt").write_text(srt([first, (a, b, f"{x}... {y}")] if one_cue else clip.lines))
        return clip

    def go(self, clip, **kw):
        return self.run_clip(clip, vocabulary=" ".join(self.LINES).split(), words=self.LIST, judge=FixedJudge(), **kw)

    def test_both_parts_go_and_the_pause_stays(self):
        for one_cue in (True, False):
            clip = self.slow(2.6, one_cue)
            r = self.go(clip)
            with self.subTest(one_cue=one_cue):
                self.assertEqual((r.record.status, len(r.record.removed)), (PROCESSING, 2))
                self.assertLess(max(w.cut_end - w.cut_start for w in r.record.removed), 1.2)
                self.assert_clean(clip, r, clip.words[5:8])
                self.assertNotRegex(r.clean_subtitles.read_text("utf-8").lower(), "oh|my|garden")

    def test_the_checker_cuts_it_in_parts_too(self):
        clip = self.slow(2.6)
        (self.tmp / "a.en.srt").unlink()
        r = self.go(clip, first=Ear("we look at the kitchen here you are".split(), "stand-in:first"))
        self.assertEqual((r.record.status, [w.text for w in r.record.removed]), (PROCESSING, ["oh my", "garden"]))
        self.assertLess(max(w.cut_end - w.cut_start for w in r.record.removed), 1.2)

    def test_a_word_only_the_subtitles_would_lose_holds_the_title(self):
        """Too far apart for a phrase, but the subtitles have them side by side."""
        r = self.go(self.slow(12.0, one_cue=True))
        self.assertEqual((r.record.status, r.clean_audio), (HELD, None))
        self.assertIn("still in the sound", r.record.hold_reason)
        self.assertEqual(self.go(self.slow(12.0)).record.status, NOTHING)


class Kept(Case):
    """Only the very word that was kept is let through, and nothing is cut out of it."""
    LINES = ["We look at the garden.", "Oh pumpkin turnip you are here."]
    WORDS = " ".join(LINES).split()

    def test_another_listed_word_right_beside_it_still_goes(self):
        clip = clip_of(self.LINES, subtitles=False, extras=False)
        r = self.run_clip(clip, vocabulary=self.WORDS, judge=keep("blasphemy"),
                          first=Ear(deaf_to(self.WORDS, "turnip"), "stand-in:first"))
        self.assertEqual([(w.text, w.decision) for w in r.record.words], [("pumpkin", KEEP), ("turnip", REMOVE)])
        self.assert_clean(clip, r, clip.find("turnip"))

    def test_the_kept_word_is_known_by_its_neighbours_not_its_time(self):
        lines = ["We look at the garden.", "Dear pumpkin you are here."]
        clip, words = clip_of(lines, subtitles=False, extras=False), " ".join(lines).split()
        r = self.run_clip(clip, vocabulary=words, judge=keep("blasphemy"),
                          first=Ear(words, "stand-in:first", early=1.0))
        self.assertEqual((r.record.status, [w.decision for w in r.record.words]), (NOTHING, [KEEP]))

    def test_the_self_check_doesnt_widen_a_cut_into_it(self):
        lines = ["We look at the turnip pumpkin now"]
        clip, words = clip_of(lines, extras=False, lossless=True), " ".join(lines).split()
        r = self.run_clip(clip, vocabulary=words, judge=keep("blasphemy"), separator=TrueBackground(clip, spoils=0.9))
        self.assertEqual((r.record.status, len(r.details["checks"])), (PROCESSING, 3))
        self.assertGreater(voice_left(clip, r, clip.find("pumpkin")[0]), 0.9)

    def test_the_next_speaker_isnt_part_of_it(self):
        lines = ["We look at the banana.", "You are here my friend."]
        words = " ".join(lines).split()
        clip = clip_of(lines, extras=False, lossless=True)
        r = self.run_clip(clip, vocabulary=words, judge=FixedJudge())
        self.assertEqual([w.text for w in r.record.removed], ["banana."])
        self.assertGreater(voice_left(clip, r, clip.find("you")[0]), 0.95)
        self.assertIn("You are here my friend.", r.clean_subtitles.read_text("utf-8"))
        r = self.run_clip(clip, vocabulary=words, judge=keep("strong"))  # and the checker, which hears no full stop
        self.assertEqual((r.record.status, len(r.record.words)), (NOTHING, 1))

    def test_only_the_rest_of_a_phrase_goes(self):
        lines = ["We look at the great pumpkin now"]
        clip = clip_of(lines, subtitles=False, extras=False, lossless=True)
        words = " ".join(lines).split()
        r = self.run_clip(clip, vocabulary=words, judge=keep("blasphemy"),
                          first=Ear(words, "stand-in:first", mishears={"great": "grey"}))
        self.assertEqual([(w.text, w.decision) for w in r.record.words], [("pumpkin", KEEP), ("great", REMOVE)])
        self.assertGreater(voice_left(clip, r, clip.find("pumpkin")[0]), 0.9)


if __name__ == "__main__":
    unittest.main()
