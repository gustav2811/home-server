"""Does a new version earn its place (section 8)? Refuses unless every condition holds, and says which didn't.

"Does better overall on the held-back titles" means: no more listed words missed, no more innocent words lost, and
strictly fewer of at least one. A tie is refused.

Cuts are held against the marked dialogue. A word is caught only if a cut covers it, and the other words a cut takes
along are counted. For each word both versions catch, the new one may not take more along: otherwise a version could
win by cutting out whole sentences. If its wider cuts really are better ones, a person can say so with a sentence mark
(`import-run` queues them), and then those cuts no longer count.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from contract.record import REMOVE, STORY_GROUPS

from .replay import REPLAY, Run, RunTitle
from .scoring import Extra, Outcome, cut_problems, outcome, tolerance_for
from .testset import DESIGN, HELD_BACK, PEOPLE, TestSet, TestTitle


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
            wider = f", other words cut along {c['extra'][0]} -> {c['extra'][1]}" if any(c["extra"]) else ""
            out.append(f"{role}: missed {c['missed'][0]} -> {c['missed'][1]} of {c['listed']}, innocent words lost "
                       f"{c['lost'][0]} -> {c['lost'][1]}{wider}")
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
    if both := testset.conflicts():
        out.append(Reason("held-back-exposed", "a held-back title is also design material under another name", both))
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
                    if testset.in_run(t, run) is None]:
            out.append(Reason("title-missing", f"{len(gone)} test titles are missing from the {who} run", gone))
    if set(current.titles) != set(new.titles):
        odd = sorted(set(current.titles) ^ set(new.titles))
        out.append(Reason("different-titles", "the two runs don't cover the same titles", odd))
    for run, who in ((current, "current"), (new, "new")):
        if bad := [f"{name}: {p}" for name, t in sorted(run.titles.items())
                   for p in cut_problems(t.words, t.duration, run.origin == REPLAY)]:
            out.append(Reason("invalid-cut", f"{len(bad)} cuts in the {who} run can't be right", bad))
    if gone := [t.title for t in judged if testset.store.load_transcript(t.title) is None]:
        out.append(Reason("transcript-missing", "the dialogue these titles were marked on is gone", gone))
    sources, inputs = [], []
    for t in judged:
        a, b = testset.in_run(t, current), testset.in_run(t, new)
        if a is None or b is None:
            continue
        if not testset.is_file(t, a.source) or not testset.is_file(t, b.source):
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


def _approved(title: TestTitle, done: RunTitle, extra: Extra) -> bool:
    """A person read this very sentence and says it still works."""
    w = extra.word
    return any(e.sense and e.sense_by in PEOPLE and e.after == done.after.get(w.id)
               and max(abs(e.start - max(0, w.cut_start)), abs(e.end - w.cut_end)) < 0.05 for e in title.edits)


def compare(testset: TestSet, current: Run, new: Run, config: dict, new_recogniser: bool = False) -> Comparison:
    result = Comparison(current.label, new.label, False, [])
    result.reasons = held_back_problems(testset, config) + _structure(testset, current, new, new_recogniser)
    if result.reasons:
        return result  # nothing may be concluded, so no figures either

    regressions, unmarked, unjudged, too_wide = [], [], [], []
    wider: dict[str, list[str]] = {HELD_BACK: [], DESIGN: []}
    most = config["judge"]["max_extra_cut_words"]
    flips = [0, 0]
    counts = {role: {"listed": 0, "missed": [0, 0], "lost": [0, 0], "extra": [0, 0], "unjudged": [0, 0]}
              for role in (HELD_BACK, DESIGN)}
    for t in testset.all():
        done = [testset.in_run(t, run) for run in (current, new)]
        if None in done:
            continue
        script = testset.store.load_transcript(t.title)
        both: list[Outcome] = [outcome(t, d.words, script, tolerance_for(current, script, *done), d.duration)
                               for d in done]
        c = counts[t.role]
        c["listed"] += len(both[0].caught) + len(both[0].missed)
        for n, o in enumerate(both):
            c["missed"][n] += len(o.missed)
            c["lost"][n] += len(o.lost)
            c["unjudged"][n] += sum(w.decision == REMOVE for w in o.unjudged)
            if t.role == HELD_BACK:
                unmarked += [f"{t.title}: {w.text!r} at {w.start:.0f} s" for w in o.unjudged]
        if t.role == DESIGN:
            unjudged += [f"{t.title}: {w.text!r} at {w.start:.0f} s" for w in both[1].unjudged if w.decision == REMOVE]
        caught = [{m.id for m in o.caught} for o in both]
        along: list[dict] = [{}, {}]  # what each word's cut takes; cuts without a mark are taken together
        for n, o in enumerate(both):
            for x in o.extras:
                if n and x.count > most:
                    too_wide.append(f"{t.title}: the cut at {x.word.start:.0f} s takes {x.count} other words")
                if not x.count or _approved(t, done[n], x):
                    continue
                # A word only the new version catches has no earlier cut to compare with; the limit covers it.
                if x.mark is None or x.mark not in caught[0] ^ caught[1]:
                    c["extra"][n] += x.count
                    along[n][x.mark] = along[n].get(x.mark, 0) + x.count
        # Word by word: a narrower cut elsewhere doesn't make up for this one.
        wider[t.role] += [f"{t.title}: {t.mark(i).text if i else 'words without a mark'!r}, {count} instead of "
                          f"{along[0].get(i, 0)}" for i, count in along[1].items() if count > along[0].get(i, 0)]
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
        if wider[role]:
            add(Reason("wider-cuts", f"{role}: {len(wider[role])} cuts take more other words along; if they are better, "
                       "queue them with `import-run` and mark the sentences", wider[role]))
        if c["lost"][1] > c["lost"][0]:
            add(Reason("more-innocent-lost", f"{role}: loses {c['lost'][1]} innocent words instead of {c['lost'][0]}"))
    if too_wide:
        add(Reason("cut-too-wide", f"{len(too_wide)} cuts take more than {most} other words along", too_wide))
    if counts[DESIGN]["unjudged"][1] > counts[DESIGN]["unjudged"][0]:
        add(Reason("design-unmarked", f"on design titles it removes {counts[DESIGN]['unjudged'][1]} words nobody has "
                   f"marked instead of {counts[DESIGN]['unjudged'][0]}; add them with `import-run` and mark them", unjudged))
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
                            f"{counts[DESIGN]['unjudged'][1]} (new) removed words have no verdict and weren't counted")
    return result
