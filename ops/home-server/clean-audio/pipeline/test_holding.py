"""What waits instead of being released, and what a second run remembers."""
import shutil
import subprocess
import unittest
from datetime import datetime, timedelta, timezone

from contract.config import load_config
from contract.interfaces import JUDGE_AWAY, JudgeUnavailable
from contract.media import make_clip, srt
from contract.record import HELD, NOTHING, PROCESSING, Store

from pipeline.cases import LINES, VOCABULARY, WORDS, Case, clip_of, deaf_to, keep
from pipeline.run import CleanPipeline
from pipeline.standins import Ear, FixedJudge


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
        self.assertEqual((first.record.status, first.record.hold_reason), (HELD, JUDGE_AWAY + now.isoformat()))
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


class NothingToRemove(Case):
    """"Nothing to remove" releases the title as it is, so it has to be true."""

    def test_silence_is_suspicious(self):
        clip, deaf = clip_of(LINES, subtitles=False, extras=False), Ear([], "stand-in:deaf")
        r = self.run_clip(clip, first=deaf, checker=Ear([], "stand-in:deaf too"))
        self.assertEqual(r.record.status, HELD)
        self.assertRegex(r.record.hold_reason, "only 0 words")
        self.assertEqual(self.checker.calls, 0)  # known before any work is done

    def test_how_few_words_is_too_few_is_the_owners_to_say(self):
        clip = clip_of(LINES[:1], extras=False)
        self.assertEqual(self.run_clip(clip).record.status, NOTHING)
        r = self.run_clip(clip, config=load_config(hold={"min_words_per_minute": 500}))
        self.assertEqual((r.record.status, self.checker.calls), (HELD, 0))
        self.assertIn("only 5 words", r.record.hold_reason)

    def test_a_recogniser_that_heard_nothing_of_the_dialogue(self):
        clip = clip_of([LINES[0]] * 4 + ["Look at my friend Tom."], extras=False)
        for who in ("first", "checker"):
            for ear in (Ear([], "stand-in:deaf"), Ear(["friend"], "stand-in:nearly deaf")):
                r = self.run_clip(clip, **{who: ear})
                with self.subTest(who=who, ear=ear.name):
                    self.assertEqual(r.record.status, HELD)
                    self.assertIn(who, r.record.hold_reason)
        words = [*VOCABULARY, "my", "friend"]
        self.assertEqual(self.run_clip(clip, vocabulary=words).record.status, NOTHING)

    def test_a_listed_word_in_brackets_or_a_name_label(self):
        for cue in ("(You turnip!)", "[man yells: turnip!]", "TURNIP: get out", "You <turnip>", "You tur<i>nip</i>"):
            video = self.tmp / "a.mkv"
            clip = make_clip(video, ["We look at the garden.", "You turnip."], subtitles=False, extras=False)
            a, b = clip.lines[1][:2]
            video.with_suffix(".en.srt").write_text(srt([(*clip.lines[0][:2], "We look at the garden."), (a, b, cue)]))
            hears = "we look at the garden you".split()  # neither has ever heard the other word
            r = self.run_clip(clip, vocabulary=hears)
            with self.subTest(cue):
                self.assertEqual((r.record.status, [w.text.strip("!.:>").lower() for w in r.record.removed]),
                                 (PROCESSING, ["turnip"]))
                self.assertNotIn("nip", r.clean_subtitles.read_text("utf-8").lower())
            kept = self.run_clip(clip, vocabulary=hears, judge=keep("slur"))
            with self.subTest(cue, kept=True):
                self.assertEqual((kept.record.status, len(kept.record.words)), (NOTHING, 1))

    def test_song_lyrics_left_alone_still_leave_the_subtitles(self):
        video = self.tmp / "a.mkv"
        clip = make_clip(video, ["We look at the garden.", "You turnip."], subtitles=False, extras=False)
        video.with_suffix(".en.srt").write_text(srt([(*clip.lines[0][:2], "We look at the garden."),
                                                     (*clip.lines[1][:2], "\u266a You turnip \u266a")]))
        r = self.run_clip(clip, vocabulary="we look at the garden you".split(),
                          config=load_config(songs_as_speech=False))
        self.assertEqual((r.record.status, r.record.words), (PROCESSING, []))
        self.assertNotIn("turnip", r.clean_subtitles.read_text("utf-8"))

    def test_another_track_plays_by_default(self):
        clip, other = clip_of(LINES[:1], extras=False), clip_of(["Look at the banana."], extras=False)
        out = self.tmp / "both.mkv"
        subprocess.run(["ffmpeg", "-v", "error", "-i", other.path, "-i", clip.path, "-map", "1:v", "-map", "0:a",
                        "-map", "1:a", "-c", "copy", "-metadata:s:a:0", "title=Commentary", "-metadata:s:a:0",
                        "language=eng", "-metadata:s:a:1", "title=Main", "-metadata:s:a:1", "language=eng",
                        "-disposition:a:0", "default", "-disposition:a:1", "0", out], check=True)
        r = self.run_clip(type(clip)(out, *list(vars(clip).values())[1:]))
        self.assertEqual((r.record.status, r.details["audio_stream"]), (PROCESSING, 1))
        self.assertTrue(r.clean_audio.exists())

    def test_the_file_changed_meanwhile(self):
        for lines in (LINES[:1], LINES):
            clip = make_clip(self.tmp / "a.mkv", lines, extras=False)

            class Slow(Ear):
                def listen(self, wav, language=None):
                    with open(clip.path, "ab") as fh:
                        fh.write(b"new")
                    return super().listen(wav, language)
            with self.subTest(lines=len(lines)), self.assertRaisesRegex(RuntimeError, "changed"):
                self.run_clip(clip, checker=Slow(VOCABULARY, "stand-in:checker"))


class SecondRun(Case):
    """What is remembered from the saved transcript, and what isn't."""

    def again(self, clip, store, **kw):
        r = self.run_clip(clip, store=store, **kw)
        store.save_transcript(r.transcript)
        store.save(r.record) if r.record.status == HELD else None
        return r

    def test_the_language_is_remembered(self):
        class Japanese(Ear):
            language = "ja"
        clip, store = clip_of(LINES[:1], subtitles=False, extras=False, language="und"), Store(self.tmp / "state")
        for calls in (1, 0):
            r = self.again(clip, store, first=Japanese(VOCABULARY, "stand-in:first"))
            self.assertEqual((r.record.status, self.first.calls), (HELD, calls))
            self.assertIn("sounds like ja", r.record.hold_reason)

    def test_subtitles_that_came_later_are_read(self):
        clip, store = make_clip(self.tmp / "a.mkv", ["We look.", "You turnip."], subtitles=False, extras=False), \
            Store(self.tmp / "state")
        hears = ["we", "look", "you"]
        self.assertEqual(self.again(clip, store, vocabulary=hears).record.status, NOTHING)
        (self.tmp / "a.en.srt").write_text(srt(clip.lines))
        r = self.again(clip, store, vocabulary=hears)
        self.assertEqual((r.record.status, [w.text for w in r.record.removed]), (PROCESSING, ["turnip."]))
        self.assertEqual(self.first.calls, 0)  # what was heard hasn't changed
        self.assertEqual([t.source for t in r.transcript.tokens], ["both"] * 3 + ["subtitle"])
        tokens = r.transcript.tokens
        self.assertEqual(self.again(clip, store, vocabulary=hears).transcript.tokens, tokens)
        (self.tmp / "a.en.srt").unlink()
        self.assertEqual(self.again(clip, store, vocabulary=hears).transcript.cues, [])

    def test_words_the_checker_doesnt_know_are_reported(self):
        checker = Ear(VOCABULARY, "stand-in:checker")
        checker.missing = lambda words: sorted(set(words) - {"banana", "great"})
        r = self.run_clip(clip_of(LINES[:1], extras=False), checker=checker)
        self.assertEqual(r.details["checker_cannot_hear"],
                         ["bananas", "cucumber", "my", "oh", "pumpkin", "turnip", "turnips", "you"])


if __name__ == "__main__":
    unittest.main()
