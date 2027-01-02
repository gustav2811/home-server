"""Finding listed words in text, and merging subtitles with speech."""
import unittest
from pathlib import Path

from contract.config import WordList
from contract.record import Cue, Token

from pipeline.find import flag, heard_in, merge, understood
from pipeline.words import Matcher

WORDS = WordList.load(Path(__file__).parent.parent / "words.example.json")
M = Matcher(WORDS)


def said(text, start=1.0, step=0.4):
    return [Token(i, w, start + i * step, start + i * step + 0.35, "asr", 0.9) for i, w in enumerate(text.split())]


def cue(text, start=1.0, end=None, i=0):
    return Cue(i, start, end or start + 0.4 * len(text.split()), text)


class Matching(unittest.TestCase):
    def test_words_in_every_guise(self):
        for text in ("banana", "Banana!", "\u201cBANANAS\u201d", "banana's", "b*nana", "b*****", "ba**na", "baaanana",
                     "superbananas", "banana-head", "half-banana", "bana\u2019na-banana", "what...banana"):
            with self.subTest(text):
                self.assertIn("strong", {h.category for h in M.find([text])})

    def test_disguises(self):
        for text in ("ban\u0430na", "b\u00e1n\u00e3na", "\uff42\uff41\uff4e\uff41\uff4e\uff41", "ban\u200bana",
                     "ban\u00adana", "b4n4na", "b@nana", "_banana_", "banana_what", "what,banana", "Banana.What?",
                     "banana;no", "banana&co", "banana*", "banana'd", "banana\u2019ll", "\u0392\u0391\u039d\u0391\u039d\u0391"):
            with self.subTest(text):
                self.assertEqual([h.category for h in M.find([text])], ["strong"])

    def test_a_mark_doesnt_make_any_long_word_match(self):
        for text in ("wonderful*", "good*night", "p*tato", "user@example.com", "h3llo", "5:30"):
            with self.subTest(text):
                self.assertEqual(M.find([text]), [])

    def test_a_phrase_ends_at_a_very_long_pause(self):
        slow = Matcher(WordList.parse({"blasphemy": {"phrases": ["oh my garden"]}}))
        for m, last, longest in ((slow, "garden", 6.5), (M, "pumpkin", 0.9)):  # stricter with a word listed by itself
            words, close = ["oh", "my", last], [(1.0, 1.3), (1.4, 1.7)]
            alone = [[2]] if m is M else []
            for pause, expected in ((longest, [[0, 1, 2]]), (longest + 5, alone)):
                times = [*close, (1.7 + pause, 2.2 + pause)]
                with self.subTest(last=last, pause=pause):
                    self.assertEqual([[*range(h.first, h.last + 1)] for h in m.find(words, times=times)], expected)
                    tokens = [Token(i, w, a, b, "asr", 0.9) for i, (w, (a, b)) in enumerate(zip(words, times))]
                    self.assertEqual([f.tokens for f in flag(tokens, [], m)], expected)

    def test_a_listed_word_doesnt_make_a_phrase_with_the_next_sentence(self):
        def found(*lines, gap=0.7):
            cues, at = [], 1.0
            for i, line in enumerate(lines):
                cues.append(cue(line, at, i=i))
                at = cues[-1].end + gap
            tokens, _ = merge(cues, [])
            return [f.text for f in flag(tokens, cues, M)]
        self.assertEqual(found("Look, banana you!"), ["banana you!"])
        self.assertEqual(found("Look, banana", "you there."), ["banana you"])
        self.assertEqual(found("Look, banana... you."), ["banana... you."])
        for lines in (["Look at the banana.", "You are here."], ["A banana? You are here."],
                      ["- A banana", "- You are here."], ["- A banana\n- You are here."], ["A banana", "TOM: You are here."],
                      ['"A banana!" You are here.'], ["A <i>banana.</i> You are here."]):
            with self.subTest(lines):
                self.assertEqual([t.strip('.?!"') for t in found(*lines)], ["banana"])
        self.assertEqual(found("Look, a banana", "you are here.", gap=3), ["banana"])
        heard = said("a banana you are")    # without subtitles
        self.assertEqual([f.tokens for f in flag(heard, [], M)], [[1, 2]])
        heard[1].text = "banana."
        self.assertEqual([f.tokens for f in flag(heard, [], M)], [[1]])

    def test_the_same_word(self):
        for a, b, same in (("Banana!", "banana's", True), ("bandana", "banana", True), ("pumpkin", "turnip", False),
                           ("b\u0430nana", "banana", True), ("", "", False)):
            with self.subTest(a=a, b=b):
                self.assertEqual(M.same(a, b), same)

    def test_innocent_neighbours(self):
        for text in ("bandana", "ban", "b", "***", "*", "pump", "oh my", "great", "cucumbers", "turn nip", "b-"):
            with self.subTest(text):
                self.assertEqual(M.find(text.split()), [])

    def test_a_phrase_is_one_hit(self):
        hits = M.find("Oh, my pumpkin! Great pumpkin".split())
        self.assertEqual([(h.first, h.last) for h in hits], [(0, 2), (3, 4)])
        self.assertEqual(len(M.find(["greatpumpkin"])), 1)

    def test_a_word_of_another_group_inside_a_phrase_counts_too(self):
        m = Matcher(WordList.parse({"strong": {"words": ["banana"]}, "blasphemy": {"phrases": ["great banana"]}}))
        self.assertEqual({h.category for h in m.find(["great", "banana"])}, {"strong", "blasphemy"})

    def test_mishearings_only_count_for_what_was_heard(self):
        self.assertEqual(M.find(["bandana"]), [])
        self.assertEqual(len(M.find(["bandana"], heard=True)), 1)
        m = Matcher(WordList.parse({"slur": {"words": ["turnip"], "misheard": {"turn of": "turnip"}}}))
        self.assertEqual([(h.first, h.last) for h in m.find("that turn of came".split(), heard=True)], [(1, 2)])


class Merging(unittest.TestCase):
    def one(self, script, heard, **kw):
        cues = [cue(script, **kw)]
        tokens, _ = merge(cues, said(heard))
        self.assertEqual([t.i for t in tokens], list(range(len(tokens))))
        return tokens, flag(tokens, cues, M)

    def test_both_agree(self):
        tokens, flags = self.one("What the banana!", "what the banana")
        self.assertEqual((tokens[2].text, tokens[2].start, tokens[2].source), ("banana!", 1.8, "both"))
        self.assertEqual([(f.source, f.tokens) for f in flags], [("both", [2])])

    def test_misheard_by_the_recogniser(self):
        tokens, flags = self.one("That turnip came home", "that turn of came home")
        self.assertEqual((tokens[1].text, tokens[1].heard, tokens[1].start), ("turnip", "turn of", 1.4))
        self.assertEqual(flags[0].source, "subtitle")

    def test_softened_in_the_subtitles(self):
        tokens, flags = self.one("What the apple are you doing", "what the banana are you doing")
        self.assertEqual((flags[0].source, flags[0].text, flags[0].tokens), ("asr", "banana", [2]))

    def test_left_out_of_the_subtitles(self):
        tokens, flags = self.one("What are you doing", "what the banana are you doing")
        self.assertEqual((flags[0].source, tokens[flags[0].tokens[0]].cue), ("asr", None))

    def test_not_heard_at_all(self):
        cues = [cue("We went home banana today friend", 1.0, 3.35)]
        heard = [t for t in said("we went home X today friend") if t.text != "X"]
        tokens, _ = merge(cues, heard)
        f = flag(tokens, cues, M)[0]
        t = tokens[f.tokens[0]]
        self.assertEqual(f.source, "subtitle")
        self.assertTrue(2.1 < t.start < 2.3 and 2.4 < t.end < 2.7, t)

    def test_no_subtitles_and_no_speech(self):
        self.assertEqual([f.source for f in flag(merge([], said("oh banana"))[0], [], M)], ["asr"])
        tokens, _ = merge([cue("Oh banana", 5.0, 6.0)], [])
        self.assertTrue(all(4.5 <= t.start < t.end <= 6.5 for t in tokens))

    def test_a_long_film_with_late_subtitles(self):
        lines = [f"line number word{'abcdefghij'[i % 10]}{'klmnopqrst'[i // 10 % 10]}{'uvwxyz'[i // 100]} was said here"
                 for i in range(400)]
        lines[250] = "what the banana was said"
        cues, heard = [], []
        for i, line in enumerate(lines):
            cues.append(cue(line, 3.0 * i + 1, i=i))
            heard += said(line, 3.0 * i + 4.5)
        tokens, match = merge(cues, heard)
        self.assertGreater(match["agree"], 0.95)
        t = tokens[flag(tokens, cues, M)[0].tokens[0]]
        self.assertAlmostEqual(t.start, 3.0 * 250 + 4.5 + 0.8, places=2)

    def test_a_word_isnt_stretched_over_a_silence(self):
        tokens, _ = merge([], [Token(0, "banana", 3.0, 33.0, "asr", 0.9)])
        self.assertEqual((tokens[0].start, tokens[0].end), (30.0, 33.0))

    def test_what_was_heard_can_be_taken_back_out(self):
        cues = [cue("That turnip came home at last")]
        heard = said("that turn of came home")
        tokens, _ = merge(cues, heard)
        again = heard_in(tokens)
        self.assertEqual([t.text.lower() for t in again], [t.text for t in heard])
        self.assertTrue(all(abs(a.start - b.start) < 0.1 for a, b in zip(again, heard)))
        self.assertEqual([t.text for t in merge(cues, again)[0]], [t.text for t in tokens])

    def test_songs_can_be_left_alone(self):
        cues = [cue("\u266a my banana \u266a")]
        tokens, _ = merge(cues, said("my banana"))
        self.assertEqual(len(flag(tokens, cues, M)), 1)
        self.assertEqual(flag(tokens, cues, M, songs=False), [])

    def test_english_is_recognisable(self):
        self.assertGreater(understood(said("what are you doing in the garden with my friend")), 0.4)
        self.assertLess(understood(said("was machst du denn heute noch im garten mein freund")), 0.15)


if __name__ == "__main__":
    unittest.main()
