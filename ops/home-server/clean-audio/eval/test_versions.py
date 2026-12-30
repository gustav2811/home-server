import contextlib
import copy
import io
import json
import tempfile
import unittest
from pathlib import Path

from contract.config import load_config
from contract.record import KEEP, NOTHING, READY, REMOVE, SINCERE, Store, TitleRecord

from . import __main__ as cli
from .compare import compare, held_back_problems
from .replay import RECORDS, CachedJudge, ReplayError, Run, choose_sample, from_records, import_run, preview, replay
from .standins import WORDS, StandInJudge, decide, save, transcript, version, words
from .testset import DESIGN, HELD_BACK, OWNER, TestSet
from .widesearch import search_title

# Each held-back title: a listed word, a mishearing only a better version knows, and innocent words close to both.
LINES = ["what the banana is that", "you complete savanna mate", "we pray to the pumpkin", "a nice bonanza today",
         "pass the cucumber please"]
TRUTH = {"banana": REMOVE, "savanna": REMOVE, "pumpkin": KEEP, "bonanza": KEEP, "cucumber": REMOVE}


class Library(unittest.TestCase):
    """Two held-back titles, one design title and one film outside the test set."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.store, self.set = Store(self.tmp), TestSet(self.tmp)
        self.config = load_config(state_dir=str(self.tmp), tuning={"held_back_titles": 2})
        self.scripts = {n: transcript(n, [*LINES, f"title {n}"]) for n in ("h1.mkv", "h2.mkv", "d.mkv")}
        self.scripts["other.mkv"] = transcript("other.mkv", ["hello savanna", "good bye"])
        save(self.store, *self.scripts.values())
        wide = words(savanna="banana")  # as wide as the page would be: every candidate is found
        for name, role in (("h1.mkv", HELD_BACK), ("h2.mkv", HELD_BACK), ("d.mkv", DESIGN)):
            search_title(self.set, self.scripts[name], wide, role)

    def mark(self, *names, leave=0):
        for name in names or ("h1.mkv", "h2.mkv", "d.mkv"):
            t = self.set.load(name)
            for m in t.marks[leave:]:
                m.verdict, m.judged_by = TRUTH[m.text], OWNER
                m.keep_kind = SINCERE if m.verdict == KEEP else None
            self.set.save(t)

    def run_version(self, name, judge=None, titles=None, store=None, **misheard):
        return replay(store or self.store, titles or list(self.scripts), decide, words(**misheard),
                      judge or StandInJudge(), self.config, version(name), self.tmp / "cache", name)

    def codes(self, current, new, **kw):
        result = compare(self.set, current, new, self.config, **kw)
        self.assertEqual(result.accepted, not result.reasons)
        return sorted({r.code for r in result.reasons})


class Comparing(Library):
    def test_better_passes_and_the_way_back_is_refused(self):
        self.mark()
        old, better = self.run_version("7"), self.run_version("8", savanna="banana")
        self.assertEqual(self.codes(old, better), [])
        result = compare(self.set, old, better, self.config)
        self.assertEqual(result.counts[HELD_BACK]["missed"], [2, 0])
        self.assertIn("weak evidence", result.text())  # two words are not proof, and it says so
        self.assertEqual(self.codes(better, old), ["more-missed", "not-better", "strong-word-lost"])

    def test_nothing_passes_until_every_held_back_title_is_marked(self):
        old, better = self.run_version("7"), self.run_version("8", savanna="banana")
        self.assertEqual(self.codes(old, better), ["held-back-unmarked"])
        self.mark("d.mkv", "h1.mkv")
        self.assertEqual(self.codes(old, better), ["held-back-unmarked"])
        self.mark("h2.mkv", leave=1)  # a single word short
        result = compare(self.set, old, better, self.config)
        self.assertFalse(result.accepted)
        self.assertIn("1 of 5 words not marked", result.text())
        self.assertEqual(result.counts, {})  # and it gives no figures either
        self.mark("h2.mkv")
        self.assertEqual(self.codes(old, better), [])
        self.config["tuning"]["held_back_titles"] = 3
        self.assertEqual(self.codes(old, better), ["held-back-missing"])
        self.config["tuning"]["held_back_titles"] = 0  # never fewer than one
        for name in ("h1.mkv", "h2.mkv"):
            self.set._path(name).unlink()
        self.assertEqual([r.code for r in held_back_problems(self.set, self.config)], ["held-back-missing"])

    def test_worse_in_each_way(self):
        self.mark()
        old = self.run_version("7", savanna="banana")
        cases = {
            "loses innocent words": (dict(savanna="banana", bonanza="banana"), ["more-innocent-lost", "not-better"]),
            "a tie": (dict(savanna="banana", somethingelse="banana"), ["not-better"]),
        }
        for name, (misheard, codes) in cases.items():
            with self.subTest(name):
                self.assertEqual(self.codes(old, self.run_version(name, **misheard)), codes)
        strict = self.run_version("strict", StandInJudge("p2", keep_blasphemy=False), savanna="banana")
        self.assertEqual(self.codes(old, strict), ["more-innocent-lost", "not-better"])

    def test_catching_more_doesnt_pay_for_losing_a_strong_word(self):
        self.mark()
        old = self.run_version("7")
        swap = self.run_version("8", savanna="banana")
        for name in ("h1.mkv",):
            t = swap.titles[name]
            t.words = [w for w in t.words if w.text != "banana"]
        self.assertEqual(self.codes(old, swap), ["strong-word-lost"])

    def test_a_design_regression_blocks_and_a_design_gain_isnt_enough(self):
        self.mark()
        old, new = self.run_version("7"), self.run_version("8", savanna="banana")
        worse = copy.deepcopy(new)
        worse.titles["d.mkv"].words = [w for w in worse.titles["d.mkv"].words if w.text != "cucumber"]
        self.assertEqual(self.codes(old, worse), [])  # one more caught and one fewer: no more missed in total
        worse.titles["d.mkv"].words = [w for w in worse.titles["d.mkv"].words if w.text != "savanna"]
        self.assertEqual(self.codes(old, worse), ["more-missed"])
        memorised = copy.deepcopy(old)
        memorised.version, memorised.titles["d.mkv"] = "9", new.titles["d.mkv"]
        self.assertEqual(self.codes(old, memorised), ["not-better"])

    def test_runs_that_cant_be_compared(self):
        self.mark()
        old, new = self.run_version("7"), self.run_version("8", savanna="banana")
        self.assertEqual(self.codes(old, old), ["same-version"])
        for name, code in (("h1.mkv", "title-missing"), ("other.mkv", "different-titles")):
            short = copy.deepcopy(new)
            del short.titles[name]
            with self.subTest(name):
                self.assertIn(code, self.codes(old, short))
                self.assertIn(code, self.codes(short, old))
        real = copy.deepcopy(new)
        real.origin = RECORDS
        self.assertEqual(self.codes(old, real), ["different-origin"])

    def test_different_transcripts(self):
        self.mark()
        old = self.run_version("7")
        elsewhere = Store(self.tmp / "new-model")

        def listen(recogniser, line=0, source=1):
            for name in self.scripts:
                script = transcript(name, [*LINES, f"title {name}"] if name != "other.mkv" else ["hello savanna", "good bye"], source, recogniser)
                if line:
                    script.tokens[line].text = "thing"
                    script.tokens[line].source = "asr"
                elsewhere.save_transcript(script)
            return self.run_version("8", store=elsewhere, savanna="banana")
        self.assertEqual(self.codes(old, listen("stand-in", line=3)), ["different-transcript"])
        self.assertEqual(self.codes(old, listen("better-model", line=3)), ["different-transcript"])
        self.assertEqual(self.codes(old, listen("better-model", line=3), new_recogniser=True), [])
        self.assertEqual(self.codes(old, listen("stand-in", line=3), new_recogniser=True), ["different-transcript"])
        self.assertIn("different-file", self.codes(old, listen("better-model", source=2), new_recogniser=True))

    def test_unmarked_finds_on_held_back_titles_block_until_marked(self):
        self.mark()
        old, new = self.run_version("7"), self.run_version("8", savanna="banana", mate="banana")
        self.assertIn("held-back-unmarked", self.codes(old, new))
        self.assertEqual(import_run(self.set, new)[0], 3)
        for name in ("h1.mkv", "h2.mkv", "d.mkv"):
            t = self.set.load(name)
            self.assertEqual([m.text for m in t.unmarked], ["mate"])
            t.unmarked[0].judged_by, t.unmarked[0].keep_kind, t.unmarked[0].verdict = OWNER, SINCERE, KEEP
            self.set.save(t)
        self.assertEqual(self.codes(old, new), ["more-innocent-lost"])

    def test_the_designer_learns_nothing_about_held_back_titles(self):
        self.mark()
        old, better = self.run_version("7"), self.run_version("8", savanna="banana")
        shown = json.dumps(compare(self.set, better, old, self.config).for_designer())
        for secret in ("h1.mkv", "h2.mkv", "savanna"):
            self.assertNotIn(secret, shown)


class Replaying(Library):
    def test_rerun_costs_nothing_and_a_word_list_change_only_what_changed(self):
        judge = StandInJudge()
        first = self.run_version("7", judge)
        self.assertEqual(judge.asked, 3)  # "other" has nothing flagged
        self.assertEqual(self.run_version("7", judge), first)
        self.assertEqual(judge.asked, 3)
        self.run_version("8", judge, savanna="banana")
        self.assertEqual(judge.asked, 7)
        self.run_version("9", StandInJudge("p2"), savanna="banana")  # other instructions: asked again
        self.assertEqual(len(list((self.tmp / "cache").iterdir())), 3 + 4 + 4)

    def test_a_retry_after_a_bad_answer_isnt_served_the_same_answer(self):
        class Moody(StandInJudge):
            def ask(self, request):
                self.asked += 1
                return self.asked
        inner = Moody()
        judge = CachedJudge(inner, self.tmp / "c")
        self.assertEqual([judge.ask({"a": 1}), judge.ask({"a": 1})], [1, 2])
        again = CachedJudge(inner, self.tmp / "c")
        self.assertEqual([again.ask({"a": 1}), again.ask({"a": 1}), inner.asked], [1, 2, 2])

    def test_an_unreachable_judge_fails_the_title(self):
        run = self.run_version("7", StandInJudge(reachable=False))
        self.assertEqual(sorted(run.failed), ["d.mkv", "h1.mkv", "h2.mkv"])
        self.assertEqual(list(run.titles), ["other.mkv"])
        self.mark()
        self.assertIn("title-missing", self.codes(self.run_version("8"), run))

    def test_run_file(self):
        run = self.run_version("7")
        run.save(self.tmp / "run.json")
        self.assertEqual(Run.load(self.tmp / "run.json"), run)
        data = json.loads((self.tmp / "run.json").read_text())
        for change in ({"schema": 2}, {"extra": 1}, {"origin": "guess"}, {"titles": {"x": {}}}, {"titles": []}):
            (self.tmp / "bad.json").write_text(json.dumps({**data, **change}))
            with self.subTest(change), self.assertRaises(ReplayError):
                Run.load(self.tmp / "bad.json")

    def test_preview(self):
        old, new = self.run_version("7"), self.run_version("8", savanna="banana")
        p = preview(old, new)
        self.assertEqual(p.text, "Version 8 catches 4 more, loses none, changes 4 titles.")
        self.assertEqual(preview(new, old).text, "Version 7 catches 0 more, loses 4, changes 4 titles.")
        same = preview(old, self.run_version("9"))
        self.assertEqual((same.more, same.fewer, same.changed), (0, 0, []))
        wider = copy.deepcopy(old)
        wider.titles["d.mkv"].words[0].cut_start -= 0.3  # the same words, another cut: still has to be redone
        self.assertEqual((preview(old, wider).more, preview(old, wider).changed), (0, ["d.mkv"]))

    def test_preview_on_a_sample(self):
        names = choose_sample(self.scripts, 2, seed=5)
        self.assertEqual((names, len(names)), (choose_sample(reversed(list(self.scripts)), 2, seed=5), 2))
        new = replay(self.store, names, decide, words(savanna="banana"), StandInJudge("p2"), self.config,
                     version("8", "p2"), self.tmp / "cache", "8", sampled_from=4)
        p = preview(self.run_version("7"), new)
        self.assertEqual(p.text, "On a sample of 2 of 4 titles: Version 8 catches 2 more, loses none, changes 2 titles. "
                                 "Across the library that is about 4 titles.")
        self.assertTrue(p.judge_changed)
        new.sampled_from = None
        with self.assertRaises(ReplayError):
            preview(self.run_version("7"), new)

    def test_from_records(self):
        done = self.run_version("7")
        for name, t in done.titles.items():
            mark = t.source
            self.store.save(TitleRecord(name, "film", READY if t.words else NOTHING, "v", mark, mark,
                                        ["mis"], t.words, needs_rejudge=name == "d.mkv"))
        run = from_records(self.store)
        self.assertEqual((run.origin, run.version, sorted(run.failed)), (RECORDS, "v", ["d.mkv"]))
        self.assertEqual(run.titles["h1.mkv"].words, done.titles["h1.mkv"].words)
        self.assertEqual(run.titles["h1.mkv"].after["w0"], "what the is that")
        with self.assertRaises(ReplayError):
            from_records(self.store, "other")

    def test_import_run_hides_the_decisions(self):
        script = transcript("m.mkv", LINES)
        save(self.store, script)
        self.scripts["m.mkv"] = script
        self.set.add_title(script, DESIGN, m1=True)
        run = self.run_version("7", titles=["m.mkv"])
        self.assertEqual(import_run(self.set, run), (3, 2))
        self.assertEqual(import_run(self.set, run), (0, 0))
        t = self.set.load("m.mkv")
        self.assertEqual({(m.verdict, m.how) for m in t.marks}, {(None, "listed")})
        self.assertEqual((t.edits[0].before, t.edits[0].after), ("what the banana is that", "what the is that"))


class CommandLine(Library):
    def call(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = cli.main(["--config", str(self.tmp / "config.json"), *map(str, args)])
        return code, out.getvalue()

    def test_from_search_to_verdict(self):
        listed = {k: {**v} for k, v in WORDS.groups.items()}
        (self.tmp / "words.json").write_text(json.dumps(listed))
        better = words(savanna="banana").groups
        (self.tmp / "better.json").write_text(json.dumps(better))
        (self.tmp / "config.json").write_text(json.dumps({
            "state_dir": str(self.tmp), "words_file": str(self.tmp / "words.json"), "library_root": str(self.tmp / "lib"),
            "tuning": {"held_back_titles": 2}}))
        wired = ["--decide", "eval.standins:decide", "--judge", "eval.test_versions:make_judge"]
        self.assertEqual(self.call("replay", *wired, "--label", "7", "--out", self.tmp / "7.json")[0], 0)
        self.assertEqual(self.call("replay", *wired, "--label", "8", "--words", self.tmp / "better.json",
                                   "--out", self.tmp / "8.json")[0], 0)
        code, text = self.call("compare", self.tmp / "7.json", self.tmp / "8.json")
        self.assertEqual(code, 1)
        self.assertIn("held-back-unmarked", text)
        self.assertIn("No version can be accepted yet", self.call("status")[1])
        self.mark()
        self.assertEqual(self.call("compare", self.tmp / "7.json", self.tmp / "8.json")[0], 0)
        self.assertEqual(self.call("compare", self.tmp / "8.json", self.tmp / "7.json")[0], 1)
        self.assertIn("Version 8 catches 4 more", self.call("preview", self.tmp / "7.json", self.tmp / "8.json")[1])
        code, text = self.call("score", self.tmp / "8.json")
        self.assertEqual(code, 1)
        self.assertIn("only 0 of the 5 hand-counted titles", text)
        self.assertIn("4 of 6", self.call("score", self.tmp / "7.json", "--scope", "held-back")[1])
        self.assertIn("complete", self.call("status")[1])

        (self.tmp / "lib").mkdir()
        (self.tmp / "lib" / "new.mkv").write_bytes(b"video")
        (self.tmp / "new.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nWhat the banana\n")
        self.assertIn("1 new words", self.call("search", "new.mkv", "--role", "design", "--srt", self.tmp / "new.srt")[1])
        self.assertEqual(self.call("search", "gone.mkv", "--role", "design")[0], 2)
        self.assertEqual(self.call("score", self.tmp / "none.json")[0], 2)


def make_judge(config):
    return StandInJudge()


if __name__ == "__main__":
    unittest.main()
