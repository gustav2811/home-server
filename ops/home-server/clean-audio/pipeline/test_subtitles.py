"""Reading subtitles from generated files, and writing the clean ones."""
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from contract.config import WordList
from contract.media import make_clip, srt
from contract.record import Cue, Token

from pipeline import find, subtitles
from pipeline.audio import probe
from pipeline.subtitles import clean_text, listed_words, parse_srt, scrub, spoken
from pipeline.words import Matcher

M = Matcher(WordList.load(Path(__file__).parent.parent / "words.example.json"))
LISTED = {"banana", "bananas", "pumpkin", "turnip"}


class Reading(unittest.TestCase):
    def test_messy_srt(self):
        cues = parse_srt("\ufeff1\r\n00:00:01,000 --> 00:00:02,500\r\n<font color=\"red\">Hello</font> there\r\n\r\n"
                         "2\r\n00:00:01,000 --> 00:00:02,500\r\nHello there\r\n\r\n"
                         "3\n0:00:03.5 --> 0:00:04.25 X1:0\n{\\an8}Up <i>here</i>\n\n"
                         "4\n00:00:09,000 --> 00:00:08,000\nbackwards\n\n5\n00:00:10,000 --> 00:00:11,000\nm 0 0 l 10 5")
        self.assertEqual([(c.i, c.start, c.end, c.text) for c in cues],
                         [(0, 1.0, 2.5, "Hello there"), (1, 3.5, 4.25, "Up <i>here</i>")])

    def test_only_speech_counts_as_words(self):
        for text, words in {
            "[door slams] Hello (sighs) you": ["Hello", "you"],
            "TOM: No.\n- MRS. LEE: Yes.": ["No.", "Yes."],
            "<i>What</i>\u2014no...wait": ["What", "no...", "wait"],
            "\u266a la la \u266a": ["la", "la"],
            "- It's 5:30, you ****": ["It's", "5:30,", "you", "****"],
            "You tur<i>nip</i>, no<br>way": ["You", "turnip", "no", "way"],
            "Hello <you>": ["Hello", "you>"],
        }.items():
            with self.subTest(text):
                self.assertEqual(spoken(text), words)

    def test_the_full_english_track_is_chosen(self):
        with tempfile.TemporaryDirectory() as tmp:
            lines = ["We should look at this.", "What the banana are you doing?", "Nothing at all."]
            for kind in (".mkv", ".mp4"):
                clip = make_clip(Path(tmp) / f"a{kind}", lines)
                cues, name = subtitles.load(clip.path, probe(clip.path).subtitles)
                with self.subTest(kind):
                    self.assertEqual((name, [c.text for c in cues]), ("stream 0", lines))
                    self.assertAlmostEqual(cues[1].start, clip.lines[1][0], places=2)

    def test_ass_and_mislabelled_forced_tracks(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            clip = make_clip(tmp / "a.mkv", ["Hello my friend.", "What is this banana?"], subtitles=False, extras=False)
            (tmp / "short.srt").write_text(srt([(1.0, 2.0, "Signs")]))
            (tmp / "full.ass").write_text(
                "[Script Info]\nScriptType: v4.00+\n\n[V4+ Styles]\nFormat: Name, Fontname, Fontsize\nStyle: D,Arial,20\n"
                "\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
                "Dialogue: 0,0:00:01.00,0:00:02.00,D,,0,0,0,,{\\an8\\fad(1,1)}Hello\\Nmy {\\i1}friend{\\i0}.\n"
                "Dialogue: 0,0:00:03.00,0:00:04.00,D,,0,0,0,,What is this banana?\n")
            out = tmp / "b.mkv"
            subprocess.run(["ffmpeg", "-v", "error", "-i", clip.path, "-i", tmp / "short.srt", "-i", tmp / "full.ass",
                            "-map", "0", "-map", "1", "-map", "2", "-c", "copy", "-metadata:s:s:0", "language=eng",
                            "-metadata:s:s:1", "language=eng", "-disposition:s:0", "default", out], check=True)
            cues, name = subtitles.load(out, probe(out).subtitles)
            self.assertEqual(name, "stream 1")
            self.assertEqual(spoken(cues[0].text), ["Hello", "my", "friend"])
            self.assertNotIn("{", cues[0].text)

    def test_a_file_next_to_the_video(self):
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / "Film (2020).mkv"
            video.touch()
            Path(tmp, "Film (2020).en.srt").write_bytes("1\n00:00:01,000 --> 00:00:02,000\nCaf\u00e9 banana\n".encode("cp1252"))
            Path(tmp, "Film (2020).nl.srt").write_text(srt([(1, 2, "Hallo daar goede vriend van mij")]))
            Path(tmp, "Film (2020).en.forced.srt").write_text(srt([(1, 2, "Signs and more signs over here")]))
            cues, name = subtitles.load(video, [])
            self.assertEqual((name, cues[0].text), ("Film (2020).en.srt", "Caf\u00e9 banana"))


class Cleaning(unittest.TestCase):
    def test_the_words_go_quietly(self):
        for before, after in {
            "What the banana are you doing?": "What the are you doing?",
            "Banana you, Tom.": "You, Tom.",
            "Pumpkin, look at this.": "Look at this.",
            "Look at this banana.": "Look at this.",
            "<i>Look at this banana.</i>": "<i>Look at this.</i>",
            "Well banana, that's it.": "Well, that's it.",
            "Yes, banana, I know.": "Yes, I know.",
            "You banana?": "You?",
            "Oh, banana... no.": "Oh... no.",
            "Banana\u2014what?": "What?",
            "Shut it. Banana! go home.": "Shut it. Go home.",
            "I like bananas and\nbananas.": "I like and.",
            "- Banana!\n- What?": "- What?",
            "TOM: Banana!\nANN: No, banana, no.": "ANN: No, no.",
            "[sighs] Banana.": "[sighs]",
            "[sighs] Banana, no.": "[sighs] No.",
            '"Banana you all," he said.': '"You all," he said.',
            'He said "no banana."': 'He said "no."',
            "<i>Banana.</i>": "",
            "\u266a banana banana \u266a": "",
            "BANANA IT ALL": "IT ALL",
            "That's <i>banana</i> bad.": "That's bad.",
            "That's <i>banana</i>.": "That's.",
            "-Banana. -Yes.\n-No.": "-Yes.\n-No.",
        }.items():
            gone = [i for i, w in enumerate(spoken(before)) if re.sub(r"\W", "", w.lower()) in LISTED]
            with self.subTest(before):
                self.assertEqual(clean_text(before, gone), after)

    def test_tags_inside_a_word(self):
        self.assertEqual(clean_text("You tur<i>nip</i> there.", [1]), "You there.")
        self.assertEqual(clean_text("You tur<i>nip there</i>.", [1]), "You <i>there</i>.")
        self.assertEqual(scrub("You tur<i>nip</i> there.", M, []), "You there.")
        self.assertEqual(scrub("Tur<i>nip there</i>.", M, []), "<i> there</i>.")

    def test_brackets_and_labels(self):
        for text, gone, after in (("(You turnip!)", [1], "(You!)"), ("[turnip]", [0], ""),
                                  ("[man yells: turnip!]", [2], "[man yells:]"), ("TURNIP: get out", [0], "Get out")):
            with self.subTest(text):
                self.assertEqual(clean_text(text, gone, whole=True), after)
                self.assertGreater(len(listed_words(text, M)), len(spoken(text)))
        self.assertEqual(listed_words("[door slams] TOM: You turnip.", M), ["You", "turnip."])

    def test_untouched_cues_stay_exactly_as_they_are(self):
        text = "  <i>What ,  is\n this</i> "
        self.assertEqual(clean_text(text, []), text)

    def test_the_last_guard(self):
        self.assertEqual(scrub("[man shouts BANANA] Hello.", M, []), "[man shouts] Hello.")
        self.assertEqual(scrub("A banana, a banana.", M, ["banana,"]), "A banana, a")
        self.assertEqual(scrub("Turnip.", M, []), "")

    def test_kept_words_stay_and_removed_ones_go(self):
        cues = [Cue(0, 1, 3, "Banana banana hello."), Cue(1, 4, 5, "Pumpkin!"), Cue(2, 6, 7, "[a turnip falls]")]
        tokens, _ = find.merge(cues, [])
        lines = subtitles.clean_cues(cues, tokens, {0, 3}, {1}, M)
        self.assertEqual([x[2] for x in lines], ["Banana hello.", "[a falls]"])
        self.assertEqual(lines[0][:2], (1, 3))

    def test_made_from_the_transcript(self):
        text = "Hello there my friend. What the banana...pumpkin are you doing? Nothing at all today."
        tokens = [Token(i, w, 1 + 0.4 * i, 1.3 + 0.4 * i, "asr", 0.9) for i, w in enumerate(text.split())]
        gone = {i for i, t in enumerate(tokens) if "banana" in t.text}
        lines = subtitles.clean_cues([], tokens, gone, set(), M)
        whole = " ".join(x[2].replace("\n", " ") for x in lines)
        self.assertEqual(whole, "Hello there my friend. What the are you doing? Nothing at all today.")
        self.assertTrue(all(a < b for a, b, _ in lines))
        self.assertTrue(all(x[1] <= y[0] + 0.001 for x, y in zip(lines, lines[1:])))
        self.assertEqual(len(parse_srt(subtitles.to_srt(lines))), len(lines))


if __name__ == "__main__":
    unittest.main()
