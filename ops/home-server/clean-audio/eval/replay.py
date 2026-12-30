"""Runs a version over saved transcripts without listening again, and previews what it would change.

The word decisions come from a `Decide` callable (contract/interfaces.py) that is handed in; this area doesn't
import the real one. Judge answers are cached by what was asked: the model, its instructions and the whole request
(dialogue and flagged words). So a rerun costs nothing, and a version that only changes the word list pays only for
titles where something else is flagged.
"""
from __future__ import annotations

import json
import random
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable

from contract.config import Version, WordList, digest
from contract.interfaces import Decide, Judge, JudgeUnavailable
from contract.record import REMOVE, ContractError, Fingerprint, Store, Transcript, WordRecord, from_dict, to_dict, \
    write_json

from . import dialogue
from .scoring import cut_problems, match, outcome, tolerance_for
from .testset import Edit, Mark, TestSet

SCHEMA = 1
REPLAY, RECORDS = "replay", "records"  # decided again from transcripts, or taken from finished titles


class ReplayError(RuntimeError):
    pass


class CachedJudge:
    """Wraps a judge. The same question asked twice within a title is a retry after a bad answer, so the nth time
    has its own cache entry. An unreachable judge is never cached, and is remembered so that a fallback decision
    can't pass for the version's own."""

    def __init__(self, judge: Judge, folder: str | Path):
        self.inner, self.folder = judge, Path(folder)
        self.model, self.prompt_hash = judge.model, judge.prompt_hash
        self.calls = self.hits = 0
        self.start_title()

    def start_title(self) -> None:
        self.unavailable = False
        self._seen: dict[str, int] = {}

    def ask(self, request: dict) -> Any:
        asked = digest([self.model, self.prompt_hash, request])
        n = self._seen[asked] = self._seen.get(asked, 0) + 1
        path = self.folder / f"{digest([asked, n])}.json"
        try:
            answer = json.loads(path.read_text(encoding="utf-8"))["answer"]
            self.hits += 1
            return answer
        except (FileNotFoundError, ValueError, KeyError, TypeError):
            pass
        try:
            answer = self.inner.ask(request)
        except JudgeUnavailable:
            self.unavailable = True
            raise
        self.calls += 1
        write_json(path, {"answer": answer})
        return answer


@dataclass
class RunTitle:
    source: Fingerprint
    kind: str
    duration: float
    recogniser: str | None
    transcript: str                 # digest of the words and times the decisions were based on
    cues: str                       # digest of the subtitles alone
    words: list[WordRecord]
    before: dict[str, str] = field(default_factory=dict)  # word id -> its line as spoken
    after: dict[str, str] = field(default_factory=dict)   # and after the cut


@dataclass
class Run:
    version: str
    label: str
    parts: dict                     # the Version's fields
    origin: str                     # replay or records
    titles: dict[str, RunTitle] = field(default_factory=dict)
    failed: dict[str, str] = field(default_factory=dict)
    sampled_from: int | None = None  # set when only a sample was replayed
    schema: int = SCHEMA

    def save(self, path: str | Path) -> None:
        write_json(path, asdict(self))

    @classmethod
    def load(cls, path: str | Path) -> "Run":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("schema") != SCHEMA:
            raise ReplayError(f"{path}: not a run file of schema {SCHEMA}")
        try:
            titles = {name: RunTitle(**{**t, "source": from_dict(Fingerprint, t["source"]),
                                        "words": [from_dict(WordRecord, w) for w in t["words"]]})
                      for name, t in data["titles"].items()}
            run = cls(**{**data, "titles": titles})
        except (KeyError, TypeError, AttributeError, ContractError) as exc:
            raise ReplayError(f"{path}: {exc}") from None
        if run.origin not in (REPLAY, RECORDS):
            raise ReplayError(f"{path}: unknown origin {run.origin!r}")
        for name, t in run.titles.items():
            if bad := cut_problems(t.words, t.duration, run.origin == REPLAY):
                raise ReplayError(f"{path}: {name}: {bad[0]}")
        return run


REACH = 0.5  # seconds a replayed cut may lie beyond the words it says it lifts out


def _run_title(script: Transcript, words: list[WordRecord], exact: bool = True) -> RunTitle:
    if bad := cut_problems(words, script.duration, exact):
        raise ReplayError(bad[0])
    spoken = {t.i: t for t in script.tokens}
    for w in words if exact else ():  # finished titles have times moved to the actual sound
        if w.decision == REMOVE:
            if not set(w.cut_tokens) <= set(spoken):
                raise ReplayError(f"{w.id}: the cut names words that don't exist")
            first, last = spoken[w.cut_tokens[0]], spoken[w.cut_tokens[-1]]
            if w.cut_start < first.start - REACH or w.cut_end > last.end + REACH:
                raise ReplayError(f"{w.id}: the cut is longer than the words it lifts out")
    data = to_dict(script)
    lines = {w.id: dialogue.sentence(script, w.cut_tokens) for w in words if w.decision == REMOVE and w.cut_tokens}
    return RunTitle(script.source, script.kind, script.duration, script.recogniser, digest(data["tokens"]),
                    digest(data["cues"]), words, {k: v[0] for k, v in lines.items()}, {k: v[1] for k, v in lines.items()})


def transcripts(store: Store) -> list[str]:
    """Titles with a saved transcript, in a fixed order."""
    return sorted(json.loads(p.read_text(encoding="utf-8"))["title"] for p in (store.root / "transcripts").glob("*.json"))


def recogniser_of(store: Store) -> str:
    """What the saved transcripts were heard with. Of all of them, so a sample has the same version as the whole."""
    return " + ".join(sorted({t.recogniser or "subtitles only" for name in transcripts(store)
                              if (t := store.load_transcript(name))}))


def version_for(config: dict, words: WordList, judge: Judge, recogniser: str, checker: str = "") -> Version:
    """A stand-in for however the pipeline names its version; pass the pipeline's own once it is wired."""
    audio = {k: config["audio"][k] for k in ("remover", "stereo_remover", "margin_before", "margin_after", "fade")}
    settings = [audio, config["judge"]["story_moments"], config["judge"]["story_limit"],
                config["judge"]["max_extra_cut_words"]]
    return Version(digest(words.groups), recogniser, checker, judge.model, judge.prompt_hash, digest(settings))


def replay(store: Store, titles: Iterable[str], decide: Decide, words: WordList, judge: Judge, config: dict,
           version: Version, cache: str | Path, label: str = "", sampled_from: int | None = None) -> Run:
    """One run of one version. A title that can't be decided properly is listed as failed, never guessed."""
    asker = CachedJudge(judge, cache)
    run = Run(version.id, label or version.id, asdict(version), REPLAY, sampled_from=sampled_from)
    for name in titles:
        script = store.load_transcript(name)
        if script is None:
            run.failed[name] = "no saved transcript"
            continue
        asker.start_title()
        try:
            found = decide(script, words, asker, config)
            if asker.unavailable:
                raise JudgeUnavailable("the judge couldn't be reached")
            run.titles[name] = _run_title(script, sorted(found, key=lambda w: (w.start, w.end, w.id)))
        except Exception as exc:  # one odd title mustn't stop a library-wide replay
            run.failed[name] = f"{type(exc).__name__}: {exc}"[:300]
    return run


def from_records(store: Store, version: str | None = None, label: str = "") -> Run:
    """What was really done, self-check included, for scoring M1. One version at a time."""
    records = [r for r in store.all() if r.status != "failed" and (version is None or r.version == version)]
    versions = {r.version for r in records}
    if len(versions) != 1:
        raise ReplayError(f"expected finished titles of one version, found {sorted(versions) or 'none'}")
    run = Run(versions.pop(), label, {}, RECORDS)
    run.label = label or run.version
    for r in sorted(records, key=lambda r: r.title):
        script = store.load_transcript(r.title)
        if script is None:
            run.failed[r.title] = "no saved transcript"
        elif r.needs_rejudge:
            run.failed[r.title] = "waiting to be judged again"
        else:
            try:
                run.titles[r.title] = _run_title(script, r.words, exact=False)
            except ReplayError as exc:
                run.failed[r.title] = str(exc)
    return run


def import_run(testset: TestSet, run: Run) -> tuple[int, int]:
    """Queues what a run flagged for a person to mark: words without a mark on every test title, and each cut on
    the M1 titles for the sentence and listening questions. On other titles only cuts that take other words along are
    queued: those are optional, and matter when `compare` refuses a version for its wider cuts. The run's decisions
    are not stored with the words."""
    with testset.locked():
        return _import_run(testset, run)


def _import_run(testset: TestSet, run: Run) -> tuple[int, int]:
    words = edits = 0
    for title in list(testset.all()):
        done = testset.in_run(title, run)
        if done is None or not testset.is_file(title, done.source):
            continue
        script = testset.store.load_transcript(title.title)
        found = outcome(title, done.words, script, tolerance_for(run, script, done), done.duration)
        wide = {id(x.word) for x in found.extras if x.count}
        new = found.unjudged + [w for m, w in found.lost if m is None]
        words += testset.add_unmarked(title.title, [{"start": w.start, "end": w.end, "text": w.text,
                                                     "category": w.category} for w in new], "system")
        title = testset.load(title.title)
        have = {(e.version, e.start, e.end) for e in title.edits}
        for w in done.words:
            start = max(0.0, w.cut_start) if w.decision == REMOVE else 0.0  # a margin may reach back before zero
            if w.decision != REMOVE or not (title.m1 or id(w) in wide) or (run.version, start, w.cut_end) in have:
                continue
            after = done.after.get(w.id, "")
            before = done.before.get(w.id, w.text)
            title.edits.append(Edit(testset.new_id(title.edits, "e"), run.version, start, w.cut_end, before, after))
            edits += 1
        testset.save(title)
    return words, edits


# ---------- preview ----------

def choose_sample(titles: Iterable[str], size: int, seed: int) -> list[str]:
    """For when the judge's instructions changed: judging the whole library again costs too much for a preview."""
    titles = sorted(titles)
    return sorted(random.Random(seed).sample(titles, min(size, len(titles))))


@dataclass
class Preview:
    text: str
    more: int                       # words the new version removes and the old one left in
    fewer: int                      # words the old version removed and the new one leaves in
    changed: list[str]              # titles to redo
    compared: int
    sampled_from: int | None = None
    judge_changed: bool = False


def _span(w: WordRecord) -> tuple:
    return (round(w.cut_start, 3), round(w.cut_end, 3))


def preview(old: Run, new: Run) -> Preview:
    """The effect of going from one version to the other, over the titles both runs cover."""
    if old.origin != new.origin:
        raise ReplayError("one run is a replay and the other isn't, so their difference isn't the version's effect")
    if new.failed or old.failed:
        bad = sorted({**old.failed, **new.failed})
        raise ReplayError(f"{len(bad)} titles failed to replay, such as {bad[0]}")
    both = sorted(set(old.titles) & set(new.titles))
    if not both or (new.sampled_from is None and set(old.titles) != set(new.titles)):
        raise ReplayError("the two runs don't cover the same titles")
    more = fewer = 0
    changed = []
    for name in both:
        was = [w for w in old.titles[name].words if w.decision == REMOVE]
        now = [w for w in new.titles[name].words if w.decision == REMOVE]
        as_marks = [Mark(f"m{n}", w.start, w.end, w.text, w.category, "system") for n, w in enumerate(was)]
        pairs = match(as_marks, now)
        more += len(now) - len(pairs)
        fewer += len(was) - len(pairs)
        if sorted(map(_span, was)) != sorted(map(_span, now)):
            changed.append(name)
    judge_changed = any(old.parts.get(k) != new.parts.get(k) for k in ("judge_model", "judge_prompt"))
    text = f"Version {new.label} catches {more} more, loses {fewer or 'none'}, changes {len(changed)} " \
           f"title{'' if len(changed) == 1 else 's'}."
    if new.sampled_from is not None and new.sampled_from > len(both):
        about = round(len(changed) * new.sampled_from / len(both))
        text = f"On a sample of {len(both)} of {new.sampled_from} titles: {text} Across the library that is about " \
               f"{about} titles."
    if old.parts.get("settings") != new.parts.get("settings"):
        text += " Settings changed too; a change in fades or removal method alone isn't counted here."
    return Preview(text, more, fewer, changed, len(both), new.sampled_from, judge_changed)
