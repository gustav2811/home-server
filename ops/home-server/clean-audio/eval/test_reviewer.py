import copy
import json
import tempfile
import unittest
from collections import Counter
from pathlib import Path

from contract.config import load_config
from contract.record import KEEP, READY, REMOVE, SINCERE, STORY, Store, TitleRecord

from .replay import replay
from .reviewer import KEPT, PLANTED, RANDOM, UNCERTAIN, Batch, ReviewError, assess, check_answer, plan_week, qualify, \
    qualification_batch, to_cases, Qualification
from .standins import WORDS, StandInJudge, decide, save, transcript, version
from .testset import DESIGN, HELD_BACK, OWNER, REVIEWER, TestSet
from .widesearch import search_title

YES = Qualification(True, 100, 100, (0.96, 1.0))


class Week(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.store, self.set, self.config = Store(self.tmp), TestSet(self.tmp), load_config()

    def week(self, titles=8, busy=20, names="film{}.mkv"):
        """Titles with `busy` removals each, a prayer that stays and a story moment. Every line is unique."""
        out = []
        for n in range(titles):
            name = names.format(n)
            text = [f"number{n} what the banana is thing{n}{chr(97 + i)} doing" for i in range(busy)]
            text += [f"we pray together to the pumpkin of film{n}", f"he called him turnip back in {n}"]
            text += [f"quiet garden{chr(97 + i)} walks near river{n}" for i in range(6)]
            script = transcript(name, text)
            save(self.store, script)
            run = replay(self.store, [name], decide, WORDS, StandInJudge(), self.config, version("7"), self.tmp / "c")
            words = run.titles[name].words
            for i, w in enumerate(words):
                w.confidence, w.reason = i / 100, "SECRET-REASON"
                if w.text == "turnip":
                    w.decision, w.keep_kind, w.cut_tokens, w.cut_start, w.cut_end = KEEP, STORY, [], None, None
            out.append(TitleRecord(name, "film", READY, "7", script.source, script.source, ["mis"], words))
        return out

    def plan(self, records, seed=1, **kw):
        kw.setdefault("still_heard", lambda name: [t for t in self.store.load_transcript(name).tokens if "banana" not in t.text])
        return plan_week(records, self.store, self.config, seed, self.set, **kw)

    def answer(self, batch, wrong=(), heard=()):
        """Agrees with everything real and catches every planted mistake, except the ids in `wrong`."""
        out = {"items": [], "titles": [{"id": t["id"], "heard": []} for t in batch.payload["titles"]]}
        for i, k in batch.key.items():
            right = k.expected or k.state
            if i in wrong:
                right = KEEP if right == REMOVE else REMOVE
            out["items"].append({"id": i, "decision": right, "sense": True if k.state == REMOVE else None, "note": ""})
        if heard:
            out["titles"][0]["heard"] = list(heard)
        return out

    def planted(self, batch):
        return [i for i, k in batch.key.items() if k.why == PLANTED]


class Sampling(Week):
    def test_the_mix(self):
        records = self.week()
        batch = self.plan(records)
        why = Counter(k.why for k in batch.key.values())
        self.assertEqual((why[RANDOM], why[UNCERTAIN], why[PLANTED]), (50, 50, 5))
        self.assertEqual(sum(k.keep_kind == STORY and k.why == KEPT for k in batch.key.values()), 8)
        self.assertEqual(sum(k.keep_kind == SINCERE and k.why == KEPT for k in batch.key.values()), 8)
        self.assertEqual((len(batch.payload["titles"]), len(set(batch.whole.values()))), (5, 5))
        # The least certain half really is the least certain of what the random half left.
        conf = {(r.title, w.start): w.confidence for r in records for w in r.removed}
        low = [conf[k.title, k.start] for k in batch.key.values() if k.why == UNCERTAIN]
        left = sorted(c for at, c in conf.items()
                      if at not in {(k.title, k.start) for k in batch.key.values() if k.why == RANDOM})
        self.assertEqual(sorted(low), left[:50])
        self.assertEqual(len({(k.title, k.start) for k in batch.key.values()}), len(batch.key))

    def test_seeded(self):
        records = self.week()
        self.assertEqual(self.plan(records, 4), self.plan(list(reversed(records)), 4))
        self.assertNotEqual(self.plan(records, 4).payload, self.plan(records, 5).payload)

    def test_small_and_empty_weeks(self):
        batch = self.plan(self.week(1, 3))
        why = Counter(k.why for k in batch.key.values())
        self.assertEqual((why[RANDOM] + why[UNCERTAIN], why[PLANTED], len(batch.whole)), (3, 5, 1))
        self.assertEqual(self.plan([]).payload, {"items": [], "titles": []})
        script = transcript("tiny.mkv", ["banana"])
        save(self.store, script)
        run = replay(self.store, ["tiny.mkv"], decide, WORDS, StandInJudge(), self.config, version("7"), self.tmp / "c")
        tiny = TitleRecord("tiny.mkv", "film", READY, "7", script.source, script.source, ["mis"], run.titles["tiny.mkv"].words)
        with self.assertRaisesRegex(ReviewError, "could be planted"):  # it can't be checked, so it doesn't count
            self.plan([tiny])

    def test_titles_without_a_clean_transcript_are_named_not_guessed(self):
        batch = self.plan(self.week(2, 5), still_heard=lambda name: None)
        self.assertEqual(batch.payload["titles"], [])
        self.assertIn("2 titles have no transcript of their clean track", batch.notes[0])

    def test_held_back_titles_never_reach_the_reviewer(self):
        records = self.week(3, 5)
        self.set.add_title(self.store.load_transcript("film1.mkv"), HELD_BACK)
        batch = self.plan(records)
        self.assertNotIn("film1.mkv", {k.title for k in batch.key.values()} | set(batch.whole.values()))


class Payload(Week):
    def bank(self):
        """Old design cases with the owner's verdicts, one of each kind."""
        script = transcript("old.mkv", ["please water the banana plant now", "you utter turnip of a man", "a close banana call"])
        for start, end, text, group, verdict, kind, close in ((1.5, 1.9, "banana", "strong", KEEP, "innocent", False),
                                                              (5.0, 5.4, "turnip", "slur", REMOVE, None, False),
                                                              (9.0, 9.4, "banana", "strong", KEEP, "innocent", True)):
            self.set.add_case(script, start, end, text, group, verdict, OWNER, "report", kind, close)

    def test_nothing_gives_the_planted_ones_away(self):
        self.bank()
        batch = self.plan(self.week())
        shown = json.dumps(batch.payload)
        for secret in ("SECRET-REASON", "film0.mkv", "old.mkv", "planted", "confidence", "expected", "random"):
            self.assertNotIn(secret, shown)
        shapes = {tuple(item) for item in batch.payload["items"]}
        self.assertEqual(len(shapes), 1)
        planted = [i for i in batch.payload["items"] if i["id"] in self.planted(batch)]
        real = [i for i in batch.payload["items"] if i["id"] not in self.planted(batch)]
        kinds = lambda items: {(i["done"], i["kept_as"], i["line_after"] is None) for i in items}
        self.assertLessEqual(kinds(planted), kinds(real))
        self.assertLessEqual({i["group"] for i in planted}, {i["group"] for i in real} | {"slur"})
        self.assertEqual({(k.text, k.state, k.expected) for k in batch.key.values() if k.title == "old.mkv"},
                         {("banana", REMOVE, KEEP), ("turnip", KEEP, REMOVE)})  # close calls aren't used

    def test_planted_kept_words_need_real_ones_to_hide_among(self):
        self.bank()
        records = self.week(2, 8)
        for r in records:
            r.words = r.removed
        self.assertNotIn("kept", {i["done"] for i in self.plan(records).payload["items"]})

    def test_order_gives_nothing_away(self):
        records, spots = self.week(3, 10), []
        for seed in range(12):
            batch = self.plan(records, seed)
            spots += [list(batch.key).index(i) / len(batch.key) for i in self.planted(batch)]
        self.assertLess(abs(sum(spots) / len(spots) - 0.5), 0.15)

    def test_answers_are_kept_apart(self):
        batch = self.plan(self.week(2, 5))
        batch.save(self.tmp / "review")
        self.assertEqual(json.loads((self.tmp / "review" / "payload.json").read_text()), batch.payload)
        self.assertEqual((self.tmp / "review" / "private").stat().st_mode & 0o777, 0o700)
        self.assertEqual(Batch.load(self.tmp / "review"), batch)


class Answers(Week):
    def test_strict(self):
        batch = self.plan(self.week(2, 5))
        good = self.answer(batch)
        self.assertIs(check_answer(batch, good), good)
        removed = next(n for n, v in enumerate(good["items"]) if v["sense"] is not None)
        kept = next(n for n, v in enumerate(good["items"]) if v["sense"] is None)
        line = batch.payload["titles"][0]["lines"][0]

        def bad(change):
            data = copy.deepcopy(good)
            data = change(data) or data
            with self.assertRaises(ReviewError):
                check_answer(batch, data)
        for raw in (None, "ok", [], {}, {**good, "extra": 1}):
            with self.assertRaises(ReviewError):
                check_answer(batch, raw)
        bad(lambda d: d["items"].pop())
        bad(lambda d: d["items"].append(d["items"][0]))
        bad(lambda d: d["titles"].pop())
        for n, change in ((removed, {"decision": "maybe"}), (removed, {"decision": ["keep"]}), (removed, {"sense": None}),
                          (removed, {"sense": 1}), (kept, {"sense": True}), (removed, {"note": "x" * 301}),
                          (removed, {"note": None}), (removed, {"id": "r999"}), (removed, {"id": 4}), (removed, {"more": 1})):
            bad(lambda d: d["items"][n].update(change))
        fine = {"line": 0, "text": line.split()[0], "group": "strong"}
        check_answer(batch, self.answer(batch, heard=[fine]))
        for change in ({"line": 999}, {"line": True}, {"line": -1}, {"text": "not there"}, {"text": ""}, {"group": "mild"},
                       {"group": []}, {"extra": 1}):
            bad(lambda d: d["titles"][0]["heard"].append({**fine, **change}))

    def test_missing_more_than_one_planted_mistake_voids_the_week(self):
        batch = self.plan(self.week(3, 10))
        planted = self.planted(batch)
        for missed, void in ((0, False), (1, False), (2, True), (5, True)):
            week = assess(batch, self.answer(batch, wrong=planted[:missed]), self.config)
            self.assertEqual((week.planted_missed, week.void), (missed, void))

    def test_trend_comes_from_the_random_half_only(self):
        batch = self.plan(self.week())
        fair = [i for i, k in batch.key.items() if k.why == RANDOM]
        unsure = [i for i, k in batch.key.items() if k.why == UNCERTAIN]
        week = assess(batch, self.answer(batch, wrong=fair[:3] + unsure), self.config)
        self.assertEqual((week.wrong_random, week.broken_random), ((3, 50), (0, 50)))

    def test_verdicts_become_cases(self):
        batch = self.plan(self.week(2, 5))
        real = len(batch.key) - 5
        answer = self.answer(batch)
        args = (batch, answer, self.config)
        self.assertEqual(to_cases(*args, Qualification(False, 90, 100, None), self.store, self.set), 0)
        void = self.answer(batch, wrong=self.planted(batch))
        self.assertEqual(to_cases(batch, void, self.config, YES, self.store, self.set), 0)
        self.assertEqual(list(self.set.all()), [])
        self.assertEqual(to_cases(*args, YES, self.store, self.set), real)
        self.assertEqual({m.judged_by for t in self.set.all() for m in t.marks}, {REVIEWER})
        planted = {(batch.key[i].title, batch.key[i].start) for i in self.planted(batch)}
        self.assertFalse(planted & {(t.title, m.start) for t in self.set.all() for m in t.marks})

    def test_a_title_held_back_meanwhile_gets_no_case(self):
        batch = self.plan(self.week(2, 5))
        self.set.add_title(self.store.load_transcript("film0.mkv"), HELD_BACK)
        to_cases(batch, self.answer(batch), self.config, YES, self.store, self.set)
        self.assertEqual(self.set.load("film0.mkv").marks, [])
        self.assertTrue(self.set.load("film1.mkv").marks)

    def test_a_word_still_heard_becomes_a_case(self):
        batch = self.plan(self.week(1, 3), still_heard=lambda name: self.store.load_transcript(name).tokens)
        line = next(n for n, x in enumerate(batch.payload["titles"][0]["lines"]) if "banana" in x)
        answer = self.answer(batch, heard=[{"line": line, "text": "banana", "group": "strong"}])
        self.assertEqual(assess(batch, answer, self.config).heard, 1)
        to_cases(batch, answer, self.config, YES, self.store, self.set)
        self.assertIn(("banana", REMOVE), {(m.text, m.verdict) for m in self.set.load("film0.mkv").marks})


class Qualifying(Week):
    def test_needs_95_percent_of_the_owners_verdicts(self):
        script = transcript("m1.mkv", [f"line {n} has a banana in it" for n in range(20)])
        secret = transcript("secret.mkv", ["the banana again"])
        save(self.store, script, secret)
        search_title(self.set, script, WORDS, DESIGN, m1=True)
        search_title(self.set, secret, WORDS, HELD_BACK)
        for name in ("m1.mkv", "secret.mkv"):
            t = self.set.load(name)
            for n, m in enumerate(t.marks):
                m.verdict, m.judged_by = (KEEP if n == 3 else REMOVE), OWNER
                m.keep_kind = "innocent" if n == 3 else None
            self.set.save(t)
        run = replay(self.store, ["m1.mkv", "secret.mkv"], decide, WORDS, StandInJudge(), self.config, version("7"), self.tmp / "c")
        batch = qualification_batch(self.set, run, 1)
        self.assertEqual({k.title for k in batch.key.values()}, {"m1.mkv"})
        ids = list(batch.key)
        for wrong, ok in ((0, True), (1, True), (2, False)):
            got = qualify(batch, self.answer(batch, wrong=ids[:wrong]), self.config)
            self.assertEqual((got.qualified, got.agreed, got.asked), (ok, 20 - wrong, 20))
        self.assertFalse(qualify(Batch({"items": [], "titles": []}, {}, {}), {"items": [], "titles": []}, self.config).qualified)


if __name__ == "__main__":
    unittest.main()
