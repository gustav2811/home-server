"""The weekly reviewer, as logic only: what it is given, how its answer is checked, and what that answer is worth.

The batch has two halves that must never travel together. `payload` goes to the reviewer: lines of dialogue and what
was done, without titles, times, confidence or the judge's reasons. `key` stays behind: which item is which, and the
planted mistakes with their answers. Everything in the payload that comes from subtitles is untrusted text.
"""
from __future__ import annotations

import json
import random
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

from contract.config import normalise
from contract.record import GROUPS, INNOCENT, KEEP, REMOVE, SINCERE, STORY, Store, TitleRecord, Token, Transcript, \
    WordRecord, write_json

from . import dialogue
from .replay import Run
from .scoring import M1_TITLES, outcome, ratio_interval
from .testset import DESIGN, OWNER, PEOPLE, REVIEWER, SLACK, TestSet

MIN_QUALIFY = 60      # with fewer, even a perfect score doesn't show 95% (0.95 ** 59 is just under 5%)
MIN_EACH_WAY = 5      # of these, at least so many the owner removed, and so many the owner kept
KEPT_SAMPLE = 20      # "a sample of sincere uses"; the spec gives no number
NOTE = 300
RANDOM, UNCERTAIN, KEPT, PLANTED = "random", "least-certain", "kept", "planted"


class ReviewError(ValueError):
    pass


@dataclass
class Key:
    """What one item really is. Never shown to the reviewer."""
    why: str                        # random, least-certain, kept or planted
    title: str
    start: float
    end: float
    text: str
    category: str
    state: str                      # what the item says was done: remove or keep
    keep_kind: str | None = None
    expected: str | None = None     # planted only: the right decision, never the one shown


@dataclass
class Batch:
    payload: dict
    key: dict[str, Key]
    whole: dict[str, str]           # payload title id -> title
    notes: list[str] = field(default_factory=list)
    spoken: dict[str, list] = field(default_factory=dict)  # payload title id -> lines of [start, end, text]

    @classmethod
    def load(cls, folder: str | Path) -> "Batch":
        payload, private = (json.loads((Path(folder) / name).read_text(encoding="utf-8"))
                            for name in ("payload.json", "private/key.json"))
        return cls(payload, {k: Key(**v) for k, v in private["key"].items()}, private["whole"], private["notes"],
                   private["spoken"])

    def save(self, folder: str | Path) -> None:
        """Two files. Only payload.json may be readable by the reviewer's user."""
        folder = Path(folder)
        write_json(folder / "payload.json", self.payload)
        write_json(folder / "private" / "key.json", {"key": {k: vars(v) for k, v in self.key.items()},
                                                     "whole": self.whole, "notes": self.notes,
                                                     "spoken": self.spoken})
        (folder / "private").chmod(0o700)


def _item(script: Transcript, state: str, category: str, word: str, cut: list[int], kept_as: str | None) -> dict:
    """The same shape for real and planted items, made by the same code."""
    before_lines, here, after_lines = dialogue.around(script, [t for t in script.tokens if t.i in set(cut)], 2)
    before, after = dialogue.sentence(script, cut)
    return {"done": "removed" if state == REMOVE else "kept", "kept_as": kept_as, "group": category, "word": word,
            "line": before, "line_after": after if state == REMOVE else None,
            "lines_before": [dialogue.text(x) for x in before_lines],
            "lines_after": [dialogue.text(x) for x in after_lines]}


def _tokens(script: Transcript, w: WordRecord) -> list[int]:
    return (w.cut_tokens if w.decision == REMOVE else w.tokens) or [t.i for t in dialogue.at(script, w.start, w.end)]


def _bank(testset: TestSet | None, taken: set[str], kept_kinds: set[str], removals: bool) -> Iterable[tuple]:
    """Mistakes whose right answer a person gave: design cases shown the wrong way round. `kept_kinds` limits them
    to kinds the real items also have, or a planted one would stand out."""
    kinds = {"strong": STORY, "slur": STORY, "crude": INNOCENT, "blasphemy": SINCERE}
    for title in testset.all() if testset else ():
        if title.role != DESIGN or testset.is_held_back(title.title, title.source):
            continue  # a held-back title's answers never leave the test set
        script = testset.store.load_transcript(title.title)
        if script is None or title.title in taken:
            continue
        for m in title.marks:
            if m.judged_by not in PEOPLE or m.ambiguous or m.keep_kind == STORY:
                continue  # close calls have no answer that is certain enough
            state = REMOVE if m.verdict == KEEP else KEEP
            kind = kinds[m.category] if state == KEEP else None
            if (state == KEEP and kind not in kept_kinds) or (state == REMOVE and not removals):
                continue
            tokens = [t.i for t in dialogue.at(script, m.start, m.end)]
            if tokens:
                yield script, Key(PLANTED, title.title, m.start, m.end, m.text, m.category, state, kind,
                                  m.verdict), tokens


def _invented(scripts: dict[str, Transcript], records: list[TitleRecord], avoid: set[str], groups: list[str],
              rng: random.Random) -> Iterable[tuple]:
    """An ordinary word that nothing flagged, shown as if it had been taken out: wrong by construction."""
    for skip in (avoid, set()):  # a title that is read whole would give it away, so those come last
        pool = []
        for r in records:
            if r.title in skip or r.title not in scripts:
                continue
            flagged = {i for w in r.words for i in [*w.tokens, *w.cut_tokens]}
            lines = [line for line in dialogue.lines(scripts[r.title]) if not flagged & {t.i for t in line}]
            pool += [(r.title, t) for line in lines if len(line) >= 3 for t in line
                     if re.fullmatch(r"[^\W\d_]{4,}", normalise(t.text))
                     and not any(max(w.start - t.end, t.start - w.end) <= SLACK for w in r.words)]
        rng.shuffle(pool)
        for title, t in pool:
            yield scripts[title], Key(PLANTED, title, t.start, t.end, t.text, rng.choice(groups), REMOVE, None,
                                      KEEP), [t.i]


def _one_way(keys: Iterable[Key], config: dict) -> str | None:
    """Why the planted mistakes can't catch a reviewer that always says the same, or None if they can."""
    least = config["review"]["planted_missed_max"] + 1
    found = [k.expected for k in keys if k.why == PLANTED]
    if min(found.count(KEEP), found.count(REMOVE)) >= least:
        return None
    return f"the planted mistakes need at least {least} words that should go and {least} that should stay, and have " \
           f"{found.count(REMOVE)} and {found.count(KEEP)}; this week's review can't be checked, so it won't count"


def plan_week(records: Iterable[TitleRecord], store: Store, config: dict, seed: int, testset: TestSet | None = None,
              still_heard: Callable[[str], list[Token] | None] = lambda title: None) -> Batch:
    """`records` are the week's new titles. `still_heard` gives what a recogniser heard on the clean track; titles
    without it can't be read whole, and are named in the notes instead of being guessed from the transcript."""
    rng, review, notes = random.Random(seed), config["review"], []
    week, scripts = [], {}
    for r in sorted(records, key=lambda r: r.title):
        if testset and testset.is_held_back_record(r):
            continue  # judged only by people, and the reviewer also suggests changes
        script = store.load_transcript(r.title)
        if script is None:
            notes.append(f"{r.title}: no saved transcript")
            continue
        week.append(r)
        scripts[r.title] = script
    removed = [(r.title, w) for r in week for w in r.words if w.decision == REMOVE]
    # The random half comes first and from everything, so it stays a fair sample for the monthly trend.
    half = (review["edits"] + 1) // 2
    first = rng.sample(removed, min(half, len(removed)))
    taken = {id(w) for _, w in first}
    rest = [x for x in removed if id(x[1]) not in taken]
    rng.shuffle(rest)  # so equal confidence is broken by chance, not by title
    rest.sort(key=lambda x: -1.0 if x[1].confidence is None else x[1].confidence)
    chosen = [(RANDOM, *x) for x in first] + [(UNCERTAIN, *x) for x in rest[:review["edits"] - len(first)]]
    kept = [(r.title, w) for r in week for w in r.words if w.decision == KEEP]
    meant = [x for x in kept if x[1].keep_kind != STORY]
    chosen += [(KEPT, *x) for x in kept if x[1].keep_kind == STORY]
    chosen += [(KEPT, *x) for x in rng.sample(meant, min(KEPT_SAMPLE, len(meant)))]

    heard = {r.title: tokens for r in week if (tokens := still_heard(r.title)) is not None}
    if missing := len(week) - len(heard):
        notes.append(f"{missing} titles have no transcript of their clean track and can't be read whole")
    whole = rng.sample(sorted(heard), min(review["whole_titles"], len(heard)))

    items = [(_item(scripts[t], w.decision, w.category, w.text, _tokens(scripts[t], w), w.keep_kind),
              Key(why, t, w.start, w.end, w.text, w.category, w.decision, w.keep_kind)) for why, t, w in chosen]
    if items or whole:
        groups = sorted({w.category for _, w in removed}) or list(GROUPS)
        shown = {(k.title, round(k.start, 1)) for _, k in items}
        lines = {i["line"] for i, _ in items}
        bank = list(_bank(testset, set(whole), {k.keep_kind for _, k in items if k.state == KEEP}, bool(removed)))
        rng.shuffle(bank)
        # Both kinds of mistake, or a reviewer that always gives the same answer would pass.
        least = review["planted_missed_max"] + 1
        gone_wrong = [x for x in bank if x[1].expected == REMOVE]
        should_go = min(len(gone_wrong), rng.randint(least, max(least, review["planted"] - least)))
        planted = 0
        for source, room in ((gone_wrong, should_go), ([x for x in bank if x[1].expected == KEEP], review["planted"]),
                             (_invented(scripts, week, set(whole), groups, rng), review["planted"])):
            for script, key, tokens in source:
                if planted == min(room, review["planted"]):
                    break
                item = _item(script, key.state, key.category, key.text, tokens, key.keep_kind)
                if (key.title, round(key.start, 1)) in shown or item["line"] in lines:
                    continue
                shown.add((key.title, round(key.start, 1)))
                lines.add(item["line"])
                items.append((item, key))
                planted += 1
        if planted < review["planted"]:
            raise ReviewError(f"only {planted} of {review['planted']} mistakes could be planted, so this week's "
                              "review couldn't be checked")
        if one_way := _one_way((k for _, k in items), config):
            notes.append(one_way)
    rng.shuffle(items)
    ids = [f"r{n:03}" for n in range(len(items))]
    read = {f"t{n}": dialogue.lines(Transcript(t, "film", scripts[t].source, 0, None, None, heard[t]))
            for n, t in enumerate(whole)}
    payload = {"items": [{"id": i, **item} for i, (item, _) in zip(ids, items)],
               "titles": [{"id": i, "lines": [dialogue.text(x) for x in found]} for i, found in read.items()]}
    return Batch(payload, dict(zip(ids, (k for _, k in items))), {f"t{n}": t for n, t in enumerate(whole)}, notes,
                 {i: [[[t.start, t.end, t.text] for t in line] for line in found] for i, found in read.items()})


# The reviewer's answer, and nothing else:
#   {"items": [{"id": "r000", "decision": "remove", "sense": true, "note": "..."}, ...],
#    "titles": [{"id": "t0", "heard": [{"line": 12, "text": "...", "group": "strong"}, ...]}, ...]}
# `decision` is what should have happened to the word. `sense` says whether the line still works after the cut, and
# is null for a kept word.

def check_answer(batch: Batch, raw: Any) -> dict:
    """The answer, once every field has been checked. Anything unexpected throws all of it out."""
    def need(ok: bool, what: str) -> None:
        if not ok:
            raise ReviewError(what)

    def rows(value: Any, wanted: list[str], keys: set[str], what: str) -> None:
        need(isinstance(value, list) and all(isinstance(v, dict) and set(v) == keys for v in value), f"bad {what}")
        need(all(isinstance(v["id"], str) for v in value) and sorted(v["id"] for v in value) == sorted(wanted),
             f"every one of the {what} needs exactly one answer")

    need(isinstance(raw, dict) and set(raw) == {"items", "titles"}, "the answer needs items and titles, only")
    rows(raw["items"], list(batch.key), {"id", "decision", "sense", "note"}, "items")
    rows(raw["titles"], list(batch.whole), {"id", "heard"}, "titles")
    for v in raw["items"]:
        need(isinstance(v["decision"], str) and v["decision"] in (REMOVE, KEEP), f"{v['id']}: bad decision")
        need(type(v["sense"]) is bool if batch.key[v["id"]].state == REMOVE else v["sense"] is None,
             f"{v['id']}: bad sense")
        need(isinstance(v["note"], str) and len(v["note"]) <= NOTE, f"{v['id']}: bad note")
    lines = {t["id"]: t["lines"] for t in batch.payload["titles"]}
    for v in raw["titles"]:
        need(isinstance(v["heard"], list), f"{v['id']}: bad list")
        for h in v["heard"]:
            need(isinstance(h, dict) and set(h) == {"line", "text", "group"}, f"{v['id']}: bad entry")
            need(type(h["line"]) is int and 0 <= h["line"] < len(lines[v["id"]]), f"{v['id']}: no such line")
            need(isinstance(h["text"], str) and bool(normalise(h["text"])) and h["text"] in lines[v["id"]][h["line"]],
                 f"{v['id']}: that text isn't on that line")
            need(isinstance(h["group"], str) and h["group"] in GROUPS, f"{v['id']}: bad group")
    return raw


@dataclass
class Week:
    void: str | None                # why nothing from this week counts, or None if it does
    planted_missed: int
    wrong_random: tuple[int, int]   # wrong decisions among the random edits, the only fair sample
    broken_random: tuple[int, int]  # sentences that no longer work, among the same
    wrong_kept: int                 # kept words that should have gone
    heard: int                      # listed words still heard in the whole titles


def assess(batch: Batch, answer: dict, config: dict) -> Week:
    answer = check_answer(batch, answer)
    by_id = {v["id"]: v for v in answer["items"]}
    missed = sum(by_id[i]["decision"] != k.expected for i, k in batch.key.items() if k.why == PLANTED)
    fair = [by_id[i] for i, k in batch.key.items() if k.why == RANDOM]
    void = _one_way(batch.key.values(), config)
    if missed > config["review"]["planted_missed_max"]:
        void = f"{missed} planted mistakes were missed"
    return Week(void, missed,
                (sum(v["decision"] == KEEP for v in fair), len(fair)),
                (sum(v["sense"] is False for v in fair), len(fair)),
                sum(by_id[i]["decision"] == REMOVE for i, k in batch.key.items() if k.why == KEPT),
                sum(len(t["heard"]) for t in answer["titles"]))


# ---------- does the reviewer qualify? ----------

def qualification_batch(testset: TestSet, run: Run, seed: int) -> Batch:
    """The owner's own M1 verdicts, asked again of the reviewer in the usual form. Held-back titles stay out. All
    five titles must be finished: a part of them could be the easy part."""
    titles, items = [t for t in testset.all() if t.m1 and t.role == DESIGN], []
    if len(titles) < M1_TITLES:
        raise ReviewError(f"only {len(titles)} of the {M1_TITLES} M1 titles are in the test set")
    for title in titles:
        script, done = testset.store.load_transcript(title.title), testset.in_run(title, run)
        if problems := title.problems() + ([] if script and done else ["missing from the run"]):
            raise ReviewError(f"{title.title}: {'; '.join(problems)}")
        pairs = outcome(title, done.words, duration=done.duration).pairs
        for m in title.marks:
            w = pairs.get(m.id)
            if m.judged_by == OWNER and w is not None:
                items.append((_item(script, w.decision, m.category, m.text, _tokens(script, w), w.keep_kind),
                              Key("qualify", title.title, m.start, m.end, m.text, m.category, w.decision, w.keep_kind,
                                  m.verdict)))
    random.Random(seed).shuffle(items)
    ids = [f"r{n:03}" for n in range(len(items))]
    return Batch({"items": [{"id": i, **item} for i, (item, _) in zip(ids, items)], "titles": []},
                 dict(zip(ids, (k for _, k in items))), {})


@dataclass
class Qualification:
    qualified: bool
    agreed: int
    asked: int
    interval: tuple[float, float] | None
    why: str = ""                   # why not


def qualify(batch: Batch, answer: dict, config: dict) -> Qualification:
    answer = check_answer(batch, answer)
    asked = len(batch.key)
    if not asked or any(k.why != "qualify" for k in batch.key.values()):
        return Qualification(False, 0, 0, None, "no owner's verdicts to compare with")
    right = {REMOVE: [], KEEP: []}
    for v in answer["items"]:
        wanted = batch.key[v["id"]].expected
        right[wanted].append(v["decision"] == wanted)
    agreed, need = sum(map(sum, right.values())), config["targets"]["reviewer_agreement_min"]
    why = ""
    if asked < MIN_QUALIFY:
        why = f"only {asked} verdicts to compare with; {MIN_QUALIFY} are needed"
    elif min(map(len, right.values())) < MIN_EACH_WAY:
        why = f"needs at least {MIN_EACH_WAY} words the owner removed and {MIN_EACH_WAY} the owner kept"
    elif agreed / asked < need:
        why = f"agrees on {agreed} of {asked}, and {need:.0%} is needed"
    elif any(sum(x) * 2 <= len(x) for x in right.values()):
        why = "gives nearly always the same answer"  # which can reach 95% if nearly all words were removed
    return Qualification(not why, agreed, asked, ratio_interval(agreed, asked), why)


def to_cases(batch: Batch, answer: dict, config: dict, qualification: Qualification, store: Store, testset: TestSet,
             when: str | None = None) -> int:
    """Verdicts become permanent test cases. Nothing from a void week or an unqualified reviewer, nothing planted,
    and nothing on a held-back title or on a test title whose file has been replaced since."""
    week = assess(batch, answer, config)
    if week.void or not qualification.qualified:
        return 0
    added = 0
    for v in answer["items"]:
        k = batch.key[v["id"]]
        script = store.load_transcript(k.title)
        if k.why == PLANTED or script is None or testset.is_held_back(k.title, script.source) \
                or testset.is_replaced(k.title, script.source):
            continue
        kind = None
        if v["decision"] == KEEP:
            kind = k.keep_kind or (SINCERE if k.category == "blasphemy" else INNOCENT)
        added += testset.add_case(script, k.start, k.end, k.text, k.category, v["decision"], REVIEWER, "weekly-review",
                                  kind, when=when)
    for v in answer["titles"]:  # listed words that are still on the clean track
        name = batch.whole[v["id"]]
        script = store.load_transcript(name)
        if script is None or testset.is_held_back(name, script.source) or testset.is_replaced(name, script.source):
            continue
        for h in v["heard"]:
            wanted = set(normalise(h["text"]).split())
            at = [t for t in batch.spoken[v["id"]][h["line"]] if normalise(t[2]) in wanted]
            if at:
                added += testset.add_case(script, at[0][0], at[-1][1], h["text"], h["group"], REMOVE, REVIEWER,
                                          "weekly-review", when=when)
    return added
