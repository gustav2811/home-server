"""Does a new version earn its place (section 8)? Refuses unless every condition holds, and says which didn't.

"Does better overall on the held-back titles" means: no more listed words missed, no more innocent words lost, and
strictly fewer of at least one. A tie is refused.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from contract.record import STORY_GROUPS

from .replay import Run
from .scoring import Outcome, outcome
from .testset import DESIGN, HELD_BACK, TestSet, same_source


@dataclass
class Reason:
    code: str
    text: str
    details: list[str] = field(default_factory=list)  # may name held-back words: for the owner only


@dataclass
class Comparison:
    current: str
    new: str
    accepted: bool
    reasons: list[Reason]           # why it was refused
    counts: dict = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def for_designer(self) -> dict:
        """What whoever designs the next version may see: no held-back titles or words, so they can't be learnt."""
        return {"current": self.current, "new": self.new, "accepted": self.accepted,
                "reasons": sorted({r.code for r in self.reasons}),
                "counts": {role: dict(c) for role, c in self.counts.items()}}

    def text(self) -> str:
        out = [f"Version {self.new} {'beats' if self.accepted else 'may not replace'} version {self.current}."]
        for role, c in self.counts.items():
            out.append(f"{role}: missed {c['missed'][0]} -> {c['missed'][1]} of {c['listed']}, innocent words lost "
                       f"{c['lost'][0]} -> {c['lost'][1]}")
        for r in self.reasons:
            out += [f"Refused ({r.code}): {r.text}"] + [f"    {d}" for d in r.details[:50]]
        return "\n".join(out + [f"Note: {n}" for n in self.notes])


def held_back_problems(testset: TestSet, config: dict) -> list[Reason]:
    """Until this is empty, no version may claim to be better and the tuning loop stays off."""
    titles = [t for t in testset.all() if t.role == HELD_BACK]
    need = max(1, config["tuning"]["held_back_titles"])
    out = []
    if len(titles) < need:
        out.append(Reason("held-back-missing", f"{len(titles)} of {need} held-back titles exist"))
    if todo := [f"{t.title}: {'; '.join(p)}" for t in titles if (p := t.problems())]:
        out.append(Reason("held-back-unmarked", f"{len(todo)} held-back titles aren't completely marked", todo))
    return out


def _structure(testset: TestSet, current: Run, new: Run, new_recogniser: bool) -> list[Reason]:
    out = []
    if current.version == new.version:
        out.append(Reason("same-version", "both runs are the same version"))
    if current.origin != new.origin:
        out.append(Reason("different-origin", "one run is a replay and the other isn't"))
    judged = [t for t in testset.all() if t.role == HELD_BACK or any(m.verdict for m in t.marks)]
    for run, who in ((current, "current"), (new, "new")):
        if gone := [f"{t.title}: {run.failed.get(t.title, 'not in the run')}" for t in judged
                    if t.title not in run.titles]:
            out.append(Reason("title-missing", f"{len(gone)} test titles are missing from the {who} run", gone))
    if set(current.titles) != set(new.titles):
        odd = sorted(set(current.titles) ^ set(new.titles))
        out.append(Reason("different-titles", "the two runs don't cover the same titles", odd))
    sources, inputs = [], []
    for t in judged:
        a, b = current.titles.get(t.title), new.titles.get(t.title)
        if a is None or b is None:
            continue
        if not same_source(a.source, b.source) or not same_source(a.source, t.source):
            sources.append(t.title)
        # A new speech model has to give other words for the same file; that must be said out loud, though.
        swapped = new_recogniser and a.recogniser != b.recogniser and a.cues == b.cues
        if a.transcript != b.transcript and not swapped or a.cues != b.cues:
            inputs.append(t.title)
    if sources:
        out.append(Reason("different-file", "not the file that was marked", sources))
    if inputs:
        out.append(Reason("different-transcript", "the runs were based on different transcripts", inputs))
    return out


def _sign_test(better: int, worse: int) -> float:
    """Two-sided exact chance of a split at least this uneven if the versions were equally good."""
    n = better + worse
    tail = sum(math.comb(n, k) for k in range(min(better, worse) + 1)) / 2 ** n
    return min(1.0, 2 * tail)


def compare(testset: TestSet, current: Run, new: Run, config: dict, new_recogniser: bool = False) -> Comparison:
    result = Comparison(current.label, new.label, False, [])
    result.reasons = held_back_problems(testset, config) + _structure(testset, current, new, new_recogniser)
    if result.reasons:
        return result  # nothing may be concluded, so no figures either

    regressions, unmarked = [], []
    flips = [0, 0]
    counts = {role: {"listed": 0, "missed": [0, 0], "lost": [0, 0], "unjudged": [0, 0]} for role in (HELD_BACK, DESIGN)}
    for t in testset.all():
        if t.title not in current.titles or t.title not in new.titles:
            continue
        both: list[Outcome] = [outcome(t, run.titles[t.title].words) for run in (current, new)]
        c = counts[t.role]
        c["listed"] += len(both[0].caught) + len(both[0].missed)
        for n, o in enumerate(both):
            c["missed"][n] += len(o.missed)
            c["lost"][n] += len(o.lost)
            c["unjudged"][n] += len(o.unjudged)
            if t.role == HELD_BACK:
                unmarked += [f"{t.title}: {w.text!r} at {w.start:.0f} s" for w in o.unjudged]
        caught = [{m.id for m in o.caught} for o in both]
        regressions += [f"{t.title}: {m.text!r} at {m.start:.0f} s" for m in both[1].missed
                        if m.id in caught[0] and m.category in STORY_GROUPS]
        if t.role == HELD_BACK:
            wrong = [{m.id for m in o.missed} | {m.id for m, _ in o.lost if m} for o in both]
            flips[0] += len(wrong[0] - wrong[1])
            flips[1] += len(wrong[1] - wrong[0])
    result.counts = counts
    add = result.reasons.append
    if unmarked:
        add(Reason("held-back-unmarked", "a version flagged words on held-back titles that nobody has marked; add "
                   "them with `import-run` and mark them", sorted(set(unmarked))))
    if regressions:
        add(Reason("strong-word-lost", f"{len(regressions)} strong words the current version catches get through",
                   regressions))
    for role in (HELD_BACK, DESIGN):
        c = counts[role]
        if c["missed"][1] > c["missed"][0]:
            add(Reason("more-missed", f"{role}: misses {c['missed'][1]} listed words instead of {c['missed'][0]}"))
        if c["lost"][1] > c["lost"][0]:
            add(Reason("more-innocent-lost", f"{role}: loses {c['lost'][1]} innocent words instead of {c['lost'][0]}"))
    held = counts[HELD_BACK]
    if held["missed"][1] >= held["missed"][0] and held["lost"][1] >= held["lost"][0]:
        add(Reason("not-better", "no improvement on the held-back titles"))
    result.accepted = not result.reasons

    if sum(flips):
        chance = _sign_test(*flips)
        result.notes.append(f"on the held-back titles {flips[0]} mistakes were fixed and {flips[1]} are new; a "
                            f"difference like that has a {chance:.0%} chance of being luck"
                            + (", so this is weak evidence" if chance > 0.05 else ""))
    if any(counts[DESIGN]["unjudged"]):
        result.notes.append(f"on design titles {counts[DESIGN]['unjudged'][0]} (current) and "
                            f"{counts[DESIGN]['unjudged'][1]} (new) flagged words have no verdict and weren't counted")
    return result
