import copy
import json
import tempfile
import unittest
from pathlib import Path

from contract.config import load_config
from contract.record import KEEP, READY, REMOVE, SINCERE, STORY, Fingerprint, Store, TitleRecord, WordRecord, to_dict

from . import dialogue
from .replay import REPLAY, Run, RunTitle
from .scoring import ELSEWHERE, FAIL, NOTHING_TO_CHECK, PASS, UNMEASURED, match, outcome, ratio_interval, \
    rate_interval, report, score
from .standins import WORDS, transcript
from .testset import DESIGN, HELD_BACK, OWNER, PERSON, REVIEWER, Edit, Mark, TestSet, TestSetError, TestTitle, \
    load_title
from .widesearch import WideSearch, distance, search_title


class Tmp(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.set = TestSet(self.tmp)
        self.config = load_config()


def mark(n, start, text="banana", verdict=REMOVE, category="strong", by=OWNER, end=None, **kw):
    kind = kw.pop("keep_kind", SINCERE if verdict == KEEP else None)
    return Mark(f"m{n}", start, start + 0.4 if end is None else end, text, category, "wide-search", verdict=verdict,
                keep_kind=kind, judged_by=by if verdict else None, **kw)


def rec(n, start, text="banana", decision=REMOVE, category="strong", end=None, cut=None, **kw):
    end = start + 0.4 if end is None else end
    a, b = cut or (max(0, start - 0.05), end + 0.05)
    return WordRecord(f"w{n}", start, end, category, "both", text, decision, "why",
                      keep_kind=None if decision == REMOVE else kw.pop("keep_kind", SINCERE),
                      cut_start=a if decision == REMOVE else None, cut_end=b if decision == REMOVE else None, **kw)


class Format(Tmp):
    def test_round_trip_is_deterministic(self):
        script = transcript("a.mkv", ["what the banana", "oh pumpkin"])
        t = self.set.add_title(script, DESIGN, m1=True)
        t.marks = [mark(1, 5), mark(0, 1)]
        t.edits = [Edit("e0", "v", 1, 2, "a b", "a", True, OWNER, {"owner": 5, "person": 3})]
        self.set.save(t)
        path = next((self.tmp / "testset" / "titles").iterdir())
        first = path.read_bytes()
        again = self.set.load("a.mkv")
        self.assertEqual([m.id for m in again.marks], ["m0", "m1"])
        self.set.save(again)
        self.assertEqual((again, first), (self.set.load("a.mkv"), path.read_bytes()))
        self.assertEqual((self.tmp / "testset").stat().st_mode & 0o777, 0o700)

    def test_strict_loading(self):
        t = self.set.add_title(transcript("a.mkv", ["banana"]), DESIGN)
        t.marks = [mark(0, 1), mark(1, 2, verdict=KEEP)]
        t.edits = [Edit("e0", "v", 1, 2, "a", "b")]
        good = to_dict(t)
        load_title(good)

        def bad(where, **change):
            data = copy.deepcopy(good)
            (data if where is None else data[where][0]).update(change)
            with self.subTest(where=where, change=change), self.assertRaises(TestSetError):
                load_title(data)
        for change in ({"schema": 2}, {"extra": 1}, {"role": "both"}, {"title": "../a"}, {"kind": "clip"},
                       {"duration": float("nan")}, {"m1": 1}, {"marks": {}}, {"source": None}, {"edits": None}):
            bad(None, **change)
        for change in ({"start": "1"}, {"end": 0}, {"end": float("inf")}, {"category": "mild"}, {"verdict": "maybe"},
                       {"judged_by": None}, {"judged_by": "robot"}, {"keep_kind": STORY}, {"text": " "}, {"id": "m1"},
                       {"ambiguous": 1}, {"origin": "x"}, {"slack": -1}, {"surprise": 1}, {"text": None}):
            bad("marks", **change)
        for change in ({"ratings": {"owner": 6}}, {"ratings": {"owner": True}}, {"ratings": {"reviewer": 4}},
                       {"sense": True}, {"sense": "yes", "sense_by": OWNER}):
            bad("edits", **change)
        missing = copy.deepcopy(good)
        del missing["marks"][0]["text"]
        with self.assertRaises(TestSetError):
            load_title(missing)

    def test_held_back_truth_comes_from_people(self):
        script = transcript("h.mkv", ["what the banana"])
        t = self.set.add_title(script, HELD_BACK)
        t.marks = [mark(0, 1, by=REVIEWER)]
        with self.assertRaisesRegex(TestSetError, "only people"):
            self.set.save(t)
        with self.assertRaisesRegex(TestSetError, "only people"):
            load_title(to_dict(t))  # nor by editing the file
        with self.assertRaisesRegex(TestSetError, "only people"):
            self.set.add_case(script, 1, 1.4, "banana", "strong", REMOVE, REVIEWER, "weekly-review")
        self.assertTrue(self.set.add_case(script, 1, 1.4, "banana", "strong", REMOVE, PERSON, "report"))
        t = self.set.load("h.mkv")
        t.edits = [Edit("e0", "v", 1, 2, "a", "b", True, REVIEWER)]
        with self.assertRaises(TestSetError):
            self.set.save(t)

    def test_roles_never_change(self):
        script = transcript("h.mkv", ["what the banana"])
        t = self.set.add_title(script, HELD_BACK)
        with self.assertRaises(TestSetError):
            self.set.add_title(script, DESIGN)
        t.role = DESIGN
        with self.assertRaises(TestSetError):
            self.set.save(t)
        with self.assertRaisesRegex(TestSetError, "file has changed"):
            self.set.add_title(transcript("h.mkv", ["x"], source=2), HELD_BACK)

    def test_design_material_never_shows_held_back(self):
        for name, role in (("open.mkv", DESIGN), ("secret.mkv", HELD_BACK)):
            script = transcript(name, [f"{name} says banana now"])
            self.set.add_title(script, role)
            self.set.add_case(script, 1, 1.4, "banana", "strong", REMOVE, OWNER, "report")
        shown = json.dumps(self.set.design_material())
        self.assertIn("open.mkv", shown)
        self.assertNotIn("secret", shown)

    def test_cases_and_who_overrules_whom(self):
        script = transcript("a.mkv", ["what the banana", "oh pumpkin"])
        case = (script, 1.0, 1.4, "banana", "strong")
        self.assertTrue(self.set.add_case(*case, REMOVE, REVIEWER, "weekly-review"))
        self.assertTrue(self.set.add_case(*case, KEEP, OWNER, "disagreement", keep_kind=STORY))
        self.assertFalse(self.set.add_case(*case, REMOVE, REVIEWER, "weekly-review"))
        t = self.set.load("a.mkv")
        self.assertEqual((len(t.marks), t.marks[0].verdict, t.role), (1, KEEP, DESIGN))
        self.set.add_unmarked("a.mkv", [dict(start=1.0, end=1.4, text="banana", category="strong"),
                                        dict(start=3.0, end=3.4, text="pumpkin", category="blasphemy")], "system")
        self.assertEqual([m.verdict for m in self.set.load("a.mkv").marks], [KEEP, None])


class Matching(unittest.TestCase):
    def ids(self, marks, words):
        return {k: w.id for k, w in match(marks, words).items()}

    def test_one_to_one_in_a_run_of_the_same_word(self):
        marks = [mark(n, n * 0.5) for n in range(4)]
        words = [rec(0, 0.02), rec(1, 0.55), rec(3, 1.52)]  # the third one was missed
        self.assertEqual(self.ids(marks, words), {"m0": "w0", "m1": "w1", "m3": "w3"})

    def test_text_beats_overlap_and_rough_times_still_match(self):
        self.assertEqual(self.ids([mark(0, 10, slack=3)], [rec(0, 10, "turnip"), rec(1, 12, "banana")]), {"m0": "w1"})
        self.assertEqual(self.ids([mark(0, 10)], [rec(0, 12, "banana")]), {})
        self.assertEqual(self.ids([mark(0, 10)], [rec(0, 10.05, "bandolier")]), {"m0": "w0"})
        self.assertEqual(self.ids([mark(0, 10, "great pumpkin", end=11)], [rec(0, 10.5, "pumpkin")]), {"m0": "w0"})

    def title(self, *marks, **kw):
        script = transcript("a.mkv", ["x"])
        return TestTitle("a.mkv", "film", DESIGN, script.source, 3600.0, marks=list(marks), **kw)

    def test_outcomes(self):
        t = self.title(mark(0, 1), mark(1, 5), mark(2, 9, verdict=KEEP), mark(3, 13, verdict=KEEP),
                       mark(4, 17, verdict=KEEP, keep_kind=STORY), mark(5, 21, verdict=None))
        o = outcome(t, [rec(0, 1), rec(1, 5, decision=KEEP), rec(2, 9), rec(4, 17), rec(5, 21), rec(6, 30)])
        get = lambda xs: [m.id for m in xs]
        self.assertEqual((get(o.caught), get(o.missed), get(o.kept), get(o.story_removed), get(o.pending)),
                         (["m0"], ["m1"], ["m3"], ["m4"], ["m5"]))
        self.assertEqual([m.id for m, _ in o.lost], ["m2"])
        self.assertEqual([w.id for w in o.unjudged], ["w6"])

    def test_a_neighbours_cut_counts(self):
        """The sound is what matters: a word inside another word's cut is gone, for better or worse."""
        t = self.title(mark(0, 1, "great"), mark(1, 1.5), mark(2, 3), mark(3, 3.5, "turnip", KEEP))
        o = outcome(t, [rec(1, 1.5, cut=(0.9, 1.95)), rec(2, 3, cut=(2.9, 3.95))])
        self.assertEqual((len(o.caught), len(o.missed), [m.id for m, _ in o.lost]), (3, 0, ["m3"]))
        rough = self.title(mark(0, 1, "great", slack=3), mark(1, 1.5))
        self.assertEqual(len(outcome(rough, [rec(1, 1.5, cut=(0.9, 1.95))]).missed), 1)

    def test_two_records_for_one_phrase(self):
        t = self.title(mark(0, 1, "oh my pumpkin", category="blasphemy", end=1.9), m1=True, count_done=True)
        o = outcome(t, [rec(0, 1, "oh"), rec(1, 1.5, "pumpkin")])
        self.assertEqual((len(o.caught), o.lost, o.unjudged), (1, [], []))

    def test_extra_removals_count_once_a_title_is_counted(self):
        words = [rec(0, 1), rec(1, 50, "garden")]
        self.assertEqual(len(outcome(self.title(mark(0, 1), m1=True), words).unjudged), 1)
        self.assertEqual(len(outcome(self.title(mark(0, 1), m1=True, count_done=True), words).lost), 1)


class Rows(Tmp):
    def build(self, marks, words, edits=(), titles=5, hours=1.0, **title):
        run = Run("v1", "1", {}, REPLAY)
        for n in range(titles):
            name = f"m{n}.mkv"
            t = self.set.add_title(transcript(name, ["one two"]), DESIGN, m1=True)
            t.duration, t.count_done = hours * 3600, True
            if n == 0:
                t.marks, t.edits = list(marks), list(edits)
                for k, v in title.items():
                    setattr(t, k, v)
            self.set.save(t)
            run.titles[name] = RunTitle(t.source, "film", t.duration, "x", "t", "c", list(words) if n == 0 else [],
                                        {}, {w.id: "after" for w in words})
        return run

    def score(self, *args, **kw):
        return score(self.set, self.build(*args, **kw), self.config)

    def edit(self, n, start, sense=True, **ratings):
        return Edit(f"e{n}", "v1", start - 0.05, start + 0.45, "before", "after", sense, None if sense is None else OWNER,
                    ratings)

    def test_everything_met(self):
        s = self.score([mark(0, 1, ambiguous=True)], [rec(0, 1)], [self.edit(0, 1, owner=5, person=4)])
        got = {r.key: r.status for r in s.rows}
        self.assertEqual(got, {"removed": PASS, "never_missed": PASS, "judge": PASS, "story": NOTHING_TO_CHECK,
                               "sentences": PASS, "innocent": PASS, "edit_scores": PASS, "playback": ELSEWHERE,
                               "visibility": ELSEWHERE, "throughput": ELSEWHERE, "file_unchanged": ELSEWHERE})
        self.assertTrue(s.met)
        self.assertIn("too few to prove it", s.row("removed").note)
        self.assertIn("1 of 1", report(s))

    def test_no_data_is_never_a_pass(self):
        s = score(self.set, Run("v1", "1", {}, REPLAY), self.config)
        self.assertFalse(s.met)
        self.assertFalse([r.key for r in s.rows if r.status in (PASS, NOTHING_TO_CHECK)])

    def test_incomplete_truth_is_never_a_pass(self):
        full = dict(marks=[mark(0, 1, ambiguous=True)], words=[rec(0, 1)], edits=[self.edit(0, 1, owner=5)])
        for change in ({"titles": 4}, {"count_done": False}, {"marks": [mark(0, 1), mark(1, 9, verdict=None)]}):
            with self.subTest(change):
                self.setUp()
                s = self.score(**{**full, **change})
                self.assertNotIn(PASS, [r.status for r in s.rows])
                self.assertFalse(s.met)

    def test_a_missing_title_is_never_a_pass(self):
        run = self.build([mark(0, 1)], [rec(0, 1)])
        del run.titles["m3.mkv"]
        self.assertNotIn(PASS, [r.status for r in score(self.set, run, self.config).rows])

    def test_misses(self):
        marks = [mark(n, n * 2, "turnip", category="slur") for n in range(200)]
        s = self.score(marks, [rec(n, n * 2, "turnip", category="slur") for n in range(199)])
        self.assertEqual((s.row("removed").status, s.row("removed").count, s.row("never_missed").status),
                         (PASS, 199, UNMEASURED))
        self.setUp()
        marks[7] = mark(7, 14)  # one strong word out of 200 is 99.5%, and still not good enough
        s = self.score(marks, [rec(n, n * 2, "turnip", category="slur") for n in range(200) if n != 7])
        self.assertEqual((s.row("removed").status, s.row("never_missed").status), (PASS, FAIL))

    def test_approved_story_moments_are_not_misses(self):
        yes = mark(0, 1, verdict=KEEP, keep_kind=STORY)
        s = self.score([yes, mark(1, 5)], [rec(0, 1, decision=KEEP, keep_kind=STORY), rec(1, 5)])
        self.assertEqual((s.row("removed").total, s.row("story").status), (1, PASS))
        for other, status in ((mark(0, 1), FAIL), (mark(0, 1, verdict=KEEP, keep_kind=SINCERE), FAIL),
                              (mark(0, 1, verdict=KEEP, keep_kind=STORY, by=PERSON), UNMEASURED)):
            with self.subTest(other):
                self.setUp()
                s = self.score([other], [rec(0, 1, decision=KEEP, keep_kind=STORY)])
                self.assertEqual(s.row("story").status, status)

    def test_judge_row_counts_only_the_owner_and_only_what_was_judged(self):
        marks = [mark(0, 1, ambiguous=True), mark(1, 3, ambiguous=True, by=PERSON), mark(2, 5, ambiguous=True),
                 mark(3, 7, ambiguous=True), mark(4, 9)]
        s = self.score(marks, [rec(0, 1, decision=KEEP), rec(1, 3), rec(2, 5, decided_by="fallback"), rec(4, 9)])
        self.assertEqual((s.row("judge").count, s.row("judge").total, s.row("judge").status), (0, 1, FAIL))

    def test_innocent_words(self):
        s = self.score([mark(n, n * 2, verdict=KEEP) for n in range(11)], [rec(n, n * 2) for n in range(11)])
        self.assertEqual((s.row("innocent").status, s.row("innocent").value), (FAIL, 2.2))
        self.setUp()
        s = self.score([mark(n, n * 2, verdict=KEEP) for n in range(10)], [rec(n, n * 2) for n in range(10)])
        self.assertEqual(s.row("innocent").status, PASS)
        self.assertIn("as high as", s.row("innocent").note)

    def test_sentences_and_ratings(self):
        words, marks = [rec(n, n * 2 + 1) for n in range(10)], [mark(n, n * 2 + 1) for n in range(10)]
        s = self.score(marks, words, [self.edit(n, n * 2 + 1, None, **({"owner": 5} if n else {})) for n in range(10)])
        self.assertEqual((s.row("sentences").status, s.row("edit_scores").status), (UNMEASURED, UNMEASURED))
        self.setUp()  # failing already, whatever the missing answers turn out to be
        s = self.score(marks, words, [self.edit(n, n * 2 + 1, False if n < 5 else None, owner=1 + 3 * (n > 1)) for n in range(10)])
        self.assertEqual((s.row("sentences").status, s.row("edit_scores").status), (FAIL, FAIL))
        self.setUp()  # another version's sound says nothing about this one, but the same sentence does
        edits = [self.edit(n, n * 2 + 1, True, owner=5) for n in range(10)]
        for e in edits:
            e.version = "v0"
        s = self.score(marks, words, edits)
        self.assertEqual((s.row("sentences").status, s.row("edit_scores").status), (PASS, UNMEASURED))

    def test_another_file_is_refused(self):
        run = self.build([mark(0, 1)], [rec(0, 1)])
        run.titles["m0.mkv"].source = transcript("m0.mkv", ["x"], source=9).source
        with self.assertRaises(TestSetError):
            score(self.set, run, self.config)

    def test_intervals(self):
        for (k, n), (low, high) in {(40, 40): (.9119, 1), (0, 10): (0, .3085), (95, 100): (.8872, .9836)}.items():
            got = ratio_interval(k, n)
            self.assertAlmostEqual(got[0], low, 3)
            self.assertAlmostEqual(got[1], high, 3)
        low, high = rate_interval(4, 2)
        self.assertAlmostEqual(low, 1.0899 / 2, 3)
        self.assertAlmostEqual(high, 10.2416 / 2, 3)


class Search(Tmp):
    def test_finds_every_disguise(self):
        search = WideSearch(WORDS)
        for word, how in {"Banana!": "listed", "bananas": "listed", "BANANA-HEAD": "contains", "motherbanana": "contains",
                          "banana's": "contains", "turnips": "contains", "turnipy": "contains", "baaanana": "contains",
                          "bandana": "misheard", "bananna": "contains", "bnaana": "near", "cucumbre": "near",
                          "b*****": "masked", "b----": "masked", "t@#$%p": "masked", "[bleep]": "masked",
                          "****": "masked", "pumpkins": "contains", "pumpkin,": "listed"}.items():
            with self.subTest(word):
                self.assertEqual((search.word(word) or ("nothing",))[0], how)
        for word in ("garden", "the", "my", "well-known", "—", "it's", "3-4"):
            with self.subTest(word):
                self.assertIsNone(search.word(word))

    def test_phrases_split_words_and_what_was_heard(self):
        script = transcript("a.mkv", ["oh my pumpkin that is great", "a ban ana for you", "nice hat"])
        script.tokens[-1].heard = "banana"
        hits = [(h["text"], h["how"]) for h in WideSearch(WORDS).hits(script)]
        self.assertEqual(hits, [("oh my pumpkin", "listed"), ("ban ana", "contains"), ("hat", "listed")])

    def test_distance(self):
        self.assertEqual([distance("abcd", x, 2) for x in ("abcd", "abdc", "abc", "xbcy", "wxyz", "abcdefg")],
                         [0, 1, 1, 2, 3, 3])

    def test_repeating_a_search_keeps_the_marks(self):
        script = transcript("a.mkv", ["what the banana", "a pumpkin pie"])
        title, added = search_title(self.set, script, WORDS, HELD_BACK)
        self.assertEqual((added, title.problems()), (2, ["2 of 2 words not marked"]))
        title.marks[0].verdict, title.marks[0].judged_by = REMOVE, OWNER
        self.set.save(title)
        title, added = search_title(self.set, script, WORDS, HELD_BACK)
        self.assertEqual((added, len(title.unmarked)), (0, 1))
        with self.assertRaisesRegex(TestSetError, "no dialogue"):
            search_title(self.set, transcript("b.mkv", []), WORDS, HELD_BACK)

    def test_subtitle_file(self):
        path = self.tmp / "a.srt"
        path.write_bytes("\ufeff1\r\n00:00:01,000 --> 00:00:03,000\r\n<i>What the banana</i>\r\n\r\n"
                         "2\r\n01:00:00.5 --> 01:00:01.500\r\n{\\an8}<script>x</script> pumpkin\r\n\r\njunk\r\n".encode())
        script = dialogue.read_srt(path, "a.mkv", "film", transcript("a.mkv", []).source)
        self.assertEqual([t.text for t in script.tokens], ["What", "the", "banana", "<script>x</script>", "pumpkin"])
        self.assertAlmostEqual(script.tokens[2].start, 2.333, 2)
        self.assertEqual((script.cues[1].start, script.duration), (3600.5, 3601.5))


class Cuts(Tmp):
    """What a cut really covers, and what else it takes."""

    def setUp(self):
        super().setUp()
        self.script = transcript("a.mkv", ["one two banana four five six seven"])  # banana is at 1.0 to 1.4

    def out(self, word, *marks, **kw):
        t = TestTitle("a.mkv", "film", DESIGN, self.script.source, self.script.duration, marks=list(marks) or [mark(0, 1)])
        return outcome(t, [word], self.script, **kw)

    def test_a_removal_counts_only_where_it_covers_the_word(self):
        for start, end, caught in ((0.95, 1.45, 1), (1.05, 1.5, 1), (1.1, 1.6, 0), (1.9, 2.4, 0)):
            with self.subTest(start):
                o = self.out(rec(0, start + .05, end=end - .05))
                self.assertEqual((len(o.caught), len(o.missed)), (caught, 1 - caught))
        for start, caught in ((1.15, 1), (1.3, 0)):  # another speech model: a small difference only
            self.assertEqual(len(self.out(rec(0, start, cut=(start, start + .4)), tolerance=0.2).caught), caught)
        moved = rec(0, 1.35, end=1.75)
        self.assertEqual(len(self.out(moved, tolerance=0.5).caught), 1)  # finished titles: times moved to the sound

    def test_impossible_cuts_are_refused(self):
        for cut in ((0.0, 0.0), (1.1, 1.45), (0.9, 1.2), (float("nan"), 2), (0.9, 99), (-1, 2), (None, None), ("0", 2)):
            with self.subTest(cut), self.assertRaises(TestSetError):
                self.out(rec(0, 1, cut=cut), duration=4.5)
        with self.assertRaises(TestSetError):
            self.out(rec(0, 1, tokens=[2], cut_tokens=[2, 4]))
        with self.assertRaises(TestSetError):
            self.out(rec(0, 1, tokens=[2], cut_tokens=[3]))

    def test_a_neighbours_cut_gets_no_tolerance(self):
        """Two short words in a row, the second not removed; the first one's cut only touches it."""
        pair = [mark(0, 1, end=1.2), mark(1, 1.2, end=1.4)]
        for tolerance in (0, 0.2):
            o = self.out(rec(0, 1, end=1.2, cut=(0.95, 1.26)), *pair, tolerance=tolerance)
            self.assertEqual([m.id for m in o.missed], ["m1"])
        late = rec(0, 1.2, end=1.4, cut=(1.2, 1.4))  # and a whole short word late is never close enough
        self.assertEqual(len(self.out(late, pair[0], tolerance=0.2).missed), 1)

    def test_other_words_in_a_cut_are_counted(self):
        extra = lambda *a, **kw: sum(x.count for x in self.out(*a, **kw).extras)
        self.assertEqual(extra(rec(0, 1)), 0)
        self.assertEqual(extra(rec(0, 1, cut=(0.45, 1.45))), 1)
        self.assertEqual(extra(rec(0, 1, cut=(0, 3.45))), 6)
        self.assertEqual(extra(rec(0, 1, cut=(0, 3.45)), mark(0, 1), mark(1, 1.5, "four", KEEP)), 5)  # that one is lost
        # Rough times can't say which words went, so there the cut's own list counts.
        self.assertEqual(extra(rec(0, 1, tokens=[2], cut_tokens=[1, 2, 3], cut=(0.45, 1.95)), mark(0, 1, slack=2.5)), 2)
        self.assertEqual(extra(rec(0, 1, tokens=[1, 2, 3], cut_tokens=[1, 2, 3], cut=(0.45, 1.95)), mark(0, 1, slack=2.5)), 2)

    def test_a_cut_beyond_the_limit_loses_innocent_words(self):
        for title, cut in (("a.mkv", (0, 3.45)), ("b.mkv", (0.45, 1.45))):
            t = self.set.add_title(transcript(title, ["one two banana four five six seven"]), DESIGN)
            t.marks = [mark(0, 1)]
            self.set.save(t)
            run = Run("v", "v", {}, REPLAY, {title: RunTitle(t.source, "film", t.duration, "x", "", "", [rec(0, 1, cut=cut)])})
            self.assertEqual(score(self.set, run, self.config, "all").row("innocent").count, 3 if title == "a.mkv" else 0)
            self.set._path(title).unlink()


class Repeats(Tmp):
    def test_every_spoken_word_gets_its_own_mark(self):
        script = transcript("a.mkv", ["banana banana banana"])
        for added in (3, 0):  # and searching again adds nothing
            title, n = search_title(self.set, script, WORDS, DESIGN)
            self.assertEqual((n, [m.start for m in title.marks]), (added, [0, 0.5, 1.0]))
        self.set.add_case(script, 0.5, 0.9, "banana", "strong", REMOVE, OWNER, "report")
        self.assertEqual([m.verdict for m in self.set.load("a.mkv").marks], [None, REMOVE, None])

    def test_two_words_never_share_one_mark(self):
        script = transcript("a.mkv", ["banana"])
        self.set.add_title(script, DESIGN)
        self.set.add_unmarked("a.mkv", [dict(start=0, end=0.4, text="banana", category="strong")], "system")
        both = [dict(start=0, end=0.4, text="banana", category="strong"), dict(start=0.1, end=0.4, text="banana", category="strong")]
        self.assertEqual(self.set.add_unmarked("a.mkv", both, "system"), 1)


class Identity(Tmp):
    """A title is its file, whatever it is called."""

    def finished(self, name, source, output, previous=None):
        Store(self.tmp).save(TitleRecord(name, "film", READY, "v", source, output, ["mis"], previous_title=previous))

    def setUp(self):
        super().setUp()
        self.old = transcript("old.avi", ["what the banana"])
        self.set.add_title(self.old, HELD_BACK)

    def refused(self, script):
        self.assertTrue(self.set.is_held_back(script.title, script.source))
        with self.assertRaises(TestSetError):
            self.set.add_case(script, 1, 1.4, "banana", "strong", KEEP, REVIEWER, "weekly-review", SINCERE)
        with self.assertRaisesRegex(TestSetError, "already held-back"):
            self.set.add_title(script, DESIGN)
        self.assertEqual(self.set.design_material(), [])

    def test_renamed(self):
        script = copy.deepcopy(self.old)
        script.title = "new name.avi"
        self.refused(script)
        # A person's report still lands on the title itself.
        self.assertTrue(self.set.add_case(script, 1, 1.4, "banana", "strong", REMOVE, PERSON, "report"))
        self.assertEqual([(t.title, len(t.marks)) for t in self.set.all()], [("old.avi", 1)])

    def test_finished_converted_and_renamed_again(self):
        done, again = Fingerprint(8, "done"), Fingerprint(9, "again")
        self.finished("old.mkv", self.old.source, done, "old.avi")
        self.finished("renamed.mkv", done, again)
        for name, source in (("old.mkv", done), ("renamed.mkv", again), ("third name.mkv", again)):
            with self.subTest(name):
                script = transcript(name, ["what the banana"])
                script.source = source
                self.refused(script)
        self.assertFalse(self.set.is_held_back("other.mkv", Fingerprint(7, "x")))

    def test_a_link_found_out_later_still_closes_design_material(self):
        done = Fingerprint(8, "done")
        script = transcript("other.mkv", ["secret banana here"])
        script.source = done
        self.set.add_case(script, 1, 1.4, "banana", "strong", REMOVE, OWNER, "report")
        self.assertEqual(len(self.set.design_material()), 1)
        self.finished("other.mkv", self.old.source, done, "old.avi")
        self.assertEqual(self.set.design_material(), [])
        self.assertEqual(self.set.conflicts(), ["other.mkv and old.avi"])


if __name__ == "__main__":
    unittest.main()
