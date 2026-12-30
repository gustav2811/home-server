"""Matches a version's output to the truth and scores it against section 9.

A row without data is "not measured", never passed, and so is a row that would pass only because some answers are
still missing. Every ratio carries its counts and a 95% interval, because 40 words out of 40 doesn't prove 99%.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from contract.config import digest
from contract.record import KEEP, REMOVE, STORY, Transcript, WordRecord, to_dict

from .dialogue import overlap
from .testset import DESIGN, HELD_BACK, OWNER, PEOPLE, SLACK, Edit, Mark, TestSet, TestSetError, TestTitle, \
    same_text

M1_TITLES = 5  # section 9
COVERED = 0.8        # how much of a word must be inside a cut before it counts as gone
TOLERANCE = 0.2      # seconds two recognisers may differ about a word, but never more than half its length
MEASURED = 0.5       # the same for finished titles, where the pipeline moved the times to the actual sound
MARGIN = 0.1         # the edge of a cut that is only margin: a word beyond it isn't lost
PASS, FAIL, UNMEASURED, NOTHING_TO_CHECK, ELSEWHERE = \
    "pass", "fail", "not measured", "nothing to check", "measured elsewhere"

# Rows of section 9 that this area can't measure, and who does.
ELSEWHERE_ROWS = [
    ("playback", "Playback", "M0, by hand on every client"),
    ("visibility", "Unready titles visible to these viewers", "jellyfin/ tests, then M0 on real devices"),
    ("throughput", "New titles ready", "M1, timed on the server"),
    ("file_unchanged", "Everything in the original file", "files/, on every rewrite"),
]


# ---------- matching ----------

def _weight(mark: Mark, word: WordRecord) -> float:
    """0 when they can't be the same spoken word. The right text always beats a mere overlap."""
    gap = max(0.0, mark.start - word.end, word.start - mark.end)
    if same_text(mark.text, word.text) and gap <= mark.slack:
        apart = abs((mark.start + mark.end) - (word.start + word.end)) / 2
        return 10 + 1 / (1 + apart)
    shorter = min(mark.end - mark.start, word.end - word.start)
    if shorter > 0 and overlap(mark.start, mark.end, word.start, word.end) >= shorter / 2:
        return 1.0  # the recogniser wrote something else for the same sound
    return 0.0


def match(marks: list[Mark], words: list[WordRecord]) -> dict[str, WordRecord]:
    """mark id -> word: one to one, in order of time, with the greatest total weight."""
    marks = sorted(marks, key=lambda m: (m.start + m.end, m.id))
    words = sorted(words, key=lambda w: (w.start + w.end, w.id))
    best = [[0.0] * (len(words) + 1) for _ in range(len(marks) + 1)]
    weights = {}
    for i, m in enumerate(marks, 1):
        for j, w in enumerate(words, 1):
            near = max(m.start - w.end, w.start - m.end) <= m.slack
            weights[i, j] = _weight(m, w) if near else 0.0
            pair = best[i - 1][j - 1] + weights[i, j] if weights[i, j] else 0.0
            best[i][j] = max(best[i - 1][j], best[i][j - 1], pair)
    out, i, j = {}, len(marks), len(words)
    while i and j:
        if weights[i, j] and best[i][j] == best[i - 1][j - 1] + weights[i, j]:
            out[marks[i - 1].id] = words[j - 1]
            i, j = i - 1, j - 1
        elif best[i][j] == best[i - 1][j]:
            i -= 1
        else:
            j -= 1
    return out


def tolerance_for(run: Any, script: Transcript | None, *done: Any) -> float:
    """None at all where the decisions were based on the very words and times that were marked."""
    if run.origin != "replay":
        return MEASURED
    marked = script and digest(to_dict(script)["tokens"])
    return 0.0 if all(d.transcript == marked for d in done) else TOLERANCE


def cut_problems(words: list[WordRecord], duration: float, exact: bool = False) -> list[str]:
    """Removals whose cut can't be right. A version that writes these can't be scored at all. `exact` is for replays,
    where every cut must also name its words; a finished title may have cuts by hand or from the self-check."""
    out = []
    for w in words:
        if w.decision != REMOVE:
            continue
        times = (w.start, w.end, w.cut_start, w.cut_end)
        if not all(type(x) in (int, float) and math.isfinite(x) for x in times):
            out.append(f"{w.id}: no usable cut times")
        elif not (0 <= w.cut_start <= w.start <= w.end <= w.cut_end and w.cut_end > w.cut_start):
            out.append(f"{w.id}: the cut doesn't cover its own word")
        elif duration and w.cut_end > duration + 1:
            out.append(f"{w.id}: the cut runs past the end")
        elif exact and not (w.tokens and w.cut_tokens):
            out.append(f"{w.id}: the cut doesn't say which words it lifts out")
        elif w.cut_tokens and (w.cut_tokens != list(range(w.cut_tokens[0], w.cut_tokens[-1] + 1))
                               or not set(w.tokens) <= set(w.cut_tokens)):
            out.append(f"{w.id}: the cut words aren't one run around the flagged word")
    return out


@dataclass
class Extra:
    """The other words that one cut takes along. A better cut needs some of them ("what THE banana"), so they are
    counted, not forbidden."""
    word: WordRecord
    mark: str | None                # the mark this cut was for
    count: int


@dataclass
class Outcome:
    """What a version did to one test title."""
    caught: list[Mark] = field(default_factory=list)
    missed: list[Mark] = field(default_factory=list)
    lost: list[tuple[Mark | None, WordRecord | None]] = field(default_factory=list)  # innocent words taken out
    kept: list[Mark] = field(default_factory=list)          # innocent words left alone
    story_removed: list[Mark] = field(default_factory=list)  # allowed to stay but removed: not a mistake
    pending: list[Mark] = field(default_factory=list)       # nobody has marked these yet
    unjudged: list[WordRecord] = field(default_factory=list)  # flagged, with no mark at all
    pairs: dict[str, WordRecord] = field(default_factory=dict)
    extras: list[Extra] = field(default_factory=list)


def _covered(mark: Mark, cuts: list[tuple[float, float]]) -> float:
    if mark.end <= mark.start:
        return float(any(a <= mark.start <= b for a, b in cuts))
    done, total = mark.start, 0.0
    for a, b in cuts:  # sorted; count overlapping cuts once
        a = max(a, done)
        total += overlap(a, b, mark.start, mark.end) if b > a else 0.0
        done = max(done, b)
    return total / (mark.end - mark.start)


def _extras(title: TestTitle, words: list[WordRecord], pairs: dict[str, WordRecord], script: Transcript) -> list[Extra]:
    """Measured on the marked dialogue, so two versions are held against the same ruler whatever they claim."""
    mark_of = {id(w): i for i, w in pairs.items()}
    rough = {m.id: m for m in title.marks if m.slack > SLACK}
    guessed = any(m.origin == "wide-search" for m in rough.values())  # from a subtitle file alone
    spoken = [t for t in script.tokens
              if not any(overlap(t.start, t.end, m.start, m.end) > (t.end - t.start) / 2 for m in title.marks)]
    out = []
    for w in (w for w in words if w.decision == REMOVE):
        mark = mark_of.get(id(w))
        if (mark in rough if mark else guessed):  # these times can't say which words a cut takes; the cut can
            own = len(rough[mark].text.split()) if mark else len(w.tokens)  # what was marked, not what it claims
            out.append(Extra(w, mark, max(0, len(w.cut_tokens) - own)))
            continue
        inside = [t for t in spoken if w.cut_start + MARGIN < (t.start + t.end) / 2 < w.cut_end - MARGIN
                  and (mark or not w.start <= (t.start + t.end) / 2 <= w.end)]
        out.append(Extra(w, mark, len(inside)))
    return out


def outcome(title: TestTitle, words: list[WordRecord], script: Transcript | None = None,
            tolerance: float = 0.0, duration: float = 0.0) -> Outcome:
    """A word is caught only if a cut covers it. `script` is the marked dialogue, for counting what else a cut takes.
    `duration` is the run's: a title marked from a subtitle file only knows where its last subtitle ends."""
    if bad := cut_problems(words, duration):
        raise TestSetError(f"{title.title}: {bad[0]}")
    out = Outcome(pairs=match(title.marks, words))
    cuts = sorted((w.cut_start, w.cut_end) for w in words if w.decision == REMOVE)
    for m in title.marks:
        word = out.pairs.get(m.id)
        hit = word is not None and word.decision == REMOVE
        if m.slack > SLACK:  # noted by ear or from a subtitle file: too rough to hold a cut against
            gone = hit
        elif m.verdict == REMOVE:
            # Only the word's own cut gets the benefit of the doubt, or a neighbour's could hide a miss.
            near = tolerance if tolerance > TOLERANCE else min(tolerance, (m.end - m.start) / 2)
            own = [(word.cut_start - near, word.cut_end + near)] if hit else []
            gone = _covered(m, sorted(cuts + own)) >= COVERED
        else:
            gone = hit or _covered(m, cuts) >= 0.5
        if m.verdict is None:
            out.pending.append(m)
        elif m.verdict == REMOVE:
            (out.caught if gone else out.missed).append(m)
        elif not gone:
            out.kept.append(m)
        elif m.keep_kind == STORY:
            out.story_removed.append(m)
        else:
            out.lost.append((m, word))
    used = {id(w) for w in out.pairs.values()}
    for w in words:
        if id(w) in used:
            continue
        length = w.end - w.start
        if any(overlap(w.start, w.end, m.start, m.end) >= length / 2 and m.end >= w.start and m.start <= w.end
               for m in title.marks):
            continue  # a second record for a word that is already accounted for
        if title.m1 and title.count_done and w.decision == REMOVE:
            out.lost.append((None, w))  # the count is complete, so this wasn't a listed word
        else:
            out.unjudged.append(w)
    if script is not None:
        out.extras = _extras(title, words, out.pairs, script)
    return out


# ---------- intervals ----------

def _bisect(test, low: float, high: float) -> float:
    for _ in range(60):
        mid = (low + high) / 2
        low, high = (mid, high) if test(mid) else (low, mid)
    return (low + high) / 2


def _binomial_at_most(k: int, n: int, p: float) -> float:
    if p <= 0:
        return 1.0
    if p >= 1:
        return float(k >= n)
    choose = math.lgamma(n + 1)
    return min(1.0, sum(math.exp(choose - math.lgamma(x + 1) - math.lgamma(n - x + 1) + x * math.log(p)
                                 + (n - x) * math.log1p(-p)) for x in range(k + 1)))


def ratio_interval(k: int, n: int) -> tuple[float, float]:
    """Exact (Clopper-Pearson) 95% interval."""
    low = 0.0 if k == 0 else _bisect(lambda p: 1 - _binomial_at_most(k - 1, n, p) < 0.025, 0, 1)
    high = 1.0 if k == n else _bisect(lambda p: _binomial_at_most(k, n, p) > 0.025, 0, 1)
    return low, high


def rate_interval(k: int, hours: float) -> tuple[float, float]:
    """Exact Poisson 95% interval for k events in this many hours."""
    def at_most(k: int, mean: float) -> float:
        return sum(math.exp(x * math.log(mean) - mean - math.lgamma(x + 1)) for x in range(k + 1)) if mean else 1.0
    top = 10 * (k + 5)
    low = 0.0 if k == 0 else _bisect(lambda m: 1 - at_most(k - 1, m) < 0.025, 0, top)
    return low / hours, _bisect(lambda m: at_most(k, m) > 0.025, 0, top) / hours


# ---------- the rows of section 9 ----------

@dataclass
class Row:
    key: str
    label: str
    status: str
    target: str = ""
    count: int | None = None
    total: float | None = None      # words, edits, ratings or hours
    value: float | None = None
    interval: tuple[float, float] | None = None
    note: str = ""
    details: list[str] = field(default_factory=list)


@dataclass
class Score:
    version: str
    titles: list[str]
    rows: list[Row]
    notes: list[str]

    def row(self, key: str) -> Row:
        return next(r for r in self.rows if r.key == key)

    @property
    def met(self) -> bool:
        """Every row this area can measure is met. Says nothing about the rows measured elsewhere."""
        mine = [r for r in self.rows if r.status != ELSEWHERE]
        return not self.notes and all(r.status in (PASS, NOTHING_TO_CHECK) for r in mine)


def _ratio(key: str, label: str, good: int, seen: int, target: float, waiting: int = 0,
           details: list[str] | None = None) -> Row:
    """`waiting` answers are still missing. They can turn a pass into "not measured", never a fail into a pass."""
    row = Row(key, label, UNMEASURED, f"at least {target:.0%}", good, seen, details=details or [])
    if waiting:
        row.note = f"{waiting} still to be answered"
    if not seen:
        row.note = row.note or "no data"
        return row
    row.value, row.interval = good / seen, ratio_interval(good, seen)
    if (good + waiting) / (seen + waiting) < target:
        row.status = FAIL
    elif not waiting:
        row.status = PASS if row.value >= target else FAIL
        if row.status == PASS and row.interval[0] < target:
            row.note = f"too few to prove it: on these {seen} it could be as low as {row.interval[0]:.1%}"
    return row


def _clock(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 3600}:{s // 60 % 60:02}:{s % 60:02}"


def _edit_for(title: TestTitle, word: WordRecord, version: str, same_cut: str | None) -> tuple[Edit | None, Edit | None]:
    """(edit whose sentence mark applies, edit whose ratings apply). A sentence mark holds for any version that
    leaves the same words; a rating only for the version that was heard."""
    here = [e for e in title.edits if overlap(e.start, e.end, word.cut_start, word.cut_end) > 0]
    sense = next((e for e in here if e.after == same_cut and e.sense is not None and e.sense_by in PEOPLE), None)
    heard = next((e for e in here if e.version == version and e.ratings and abs(e.start - max(0, word.cut_start)) < 0.05
                  and abs(e.end - word.cut_end) < 0.05), None)
    return sense, heard


def score(testset: TestSet, run: Any, config: dict, scope: str = "m1") -> Score:
    """scope: "m1" (section 9 as written), "design", "held-back" or "all"."""
    pick = {"m1": lambda t: t.m1, "design": lambda t: t.role == DESIGN, "held-back": lambda t: t.role == HELD_BACK,
            "all": lambda t: True}[scope]
    titles = [t for t in testset.all() if pick(t)]
    targets, notes = config["targets"], []
    if scope == "m1" and len(titles) < M1_TITLES:
        notes.append(f"only {len(titles)} of the {M1_TITLES} hand-counted titles are in the test set")
    caught, missed, lost, hours, waiting, details = [], [], [], 0.0, 0, {"missed": [], "lost": [], "judge": [], "story": []}
    agree = asked = story_yes = story_no = story_waiting = 0
    sense = {True: 0, False: 0, None: 0}
    ratings: list[int] = []
    unrated = extra = along = 0
    scored = []
    for t in titles:
        done = testset.in_run(t, run)
        if done is None:
            notes.append(f"{t.title} is missing from this run")
            continue
        if not testset.is_file(t, done.source):
            raise TestSetError(f"{t.title}: this run used another file than the one that was marked")
        notes += [f"{t.title}: {p}" for p in t.problems()]
        scored.append(t.title)
        script = testset.store.load_transcript(t.title)
        o = outcome(t, done.words, script, tolerance_for(run, script, done), done.duration)
        most = config["judge"]["max_extra_cut_words"]
        for x in o.extras:  # a best cut may take a few words along; whatever is beyond that is simply lost
            along += min(x.count, most)
            lost += [(None, x.word)] * max(0, x.count - most)
            details["lost"] += [f"{t.title} {_clock(x.word.start)} the cut at {x.word.text!r} takes {x.count} other words"] \
                * (x.count > most)
        caught, missed, lost = caught + o.caught, missed + o.missed, lost + o.lost
        hours += done.duration / 3600
        waiting += len(o.pending)
        extra += len(o.unjudged)
        details["missed"] += [f"{t.title} {_clock(m.start)} {m.text!r} ({m.category})" for m in o.missed]
        details["lost"] += [f"{t.title} {_clock((m or w).start)} {(m or w).text!r}" for m, w in o.lost]
        by_word = {id(w): m for m in t.marks if (w := o.pairs.get(m.id))}
        for m in t.marks:
            w = o.pairs.get(m.id)
            # Words the judge never saw, or that went because it couldn't be reached, say nothing about it.
            if m.ambiguous and m.judged_by == OWNER and w is not None and w.decided_by in ("judge", "limit"):
                asked += 1
                agree += w.decision == m.verdict
                if w.decision != m.verdict:
                    details["judge"].append(f"{t.title} {_clock(m.start)} {m.text!r}: owner says {m.verdict}")
        for w in done.words:
            if w.decision == KEEP and w.keep_kind == STORY:
                m = by_word.get(id(w))
                if m is None or m.judged_by != OWNER:
                    story_waiting += 1
                elif m.verdict == KEEP and m.keep_kind == STORY:
                    story_yes += 1
                else:
                    story_no += 1
                    details["story"].append(f"{t.title} {_clock(w.start)} {w.text!r}")
            elif w.decision == REMOVE:
                s, r = _edit_for(t, w, run.version, done.after.get(w.id))
                sense[s.sense if s else None] += 1
                ratings += list(r.ratings.values()) if r else []
                unrated += r is None
    total = len(caught) + len(missed)
    rows = [_ratio("removed", "Listed words removed", len(caught), total, targets["removed_min"], waiting,
                   details["missed"])]
    strict = targets["never_missed"]
    of = [m for m in caught + missed if m.category in strict]
    gone = [m for m in missed if m.category in strict]
    rows.append(Row("never_missed", f"None missed from: {', '.join(strict)}",
                    FAIL if gone else UNMEASURED if waiting or not of else PASS, "none", len(gone), len(of),
                    note=f"{waiting} words still to be marked" if waiting else "" if of else "no data"))
    rows.append(_ratio("judge", "Judge agrees with the owner on close calls", agree, asked,
                       targets["judge_agreement_min"], waiting, details["judge"]))
    kept = story_yes + story_no + story_waiting
    rows.append(Row("story", "Every kept story moment has the owner's yes",
                    FAIL if story_no else UNMEASURED if story_waiting or not scored else PASS if kept
                    else NOTHING_TO_CHECK, "all", story_yes, kept,
                    note=f"{story_waiting} without the owner's answer" if story_waiting else
                    "no story moments were kept" if scored and not kept else "", details=details["story"]))
    rows.append(_ratio("sentences", "Sentences still make sense", sense[True], sense[True] + sense[False],
                       targets["sentences_ok_min"], sense[None]))
    limit = targets["innocent_lost_per_hour_max"]
    row = Row("innocent", "Innocent words lost per hour", UNMEASURED, f"at most {limit:g}", len(lost), round(hours, 3),
              details=details["lost"])
    if hours > 0:
        row.value, row.interval = len(lost) / hours, rate_interval(len(lost), hours)
        row.status = FAIL if row.value > limit else UNMEASURED if waiting or extra else PASS
        if waiting or extra:
            row.note = f"{waiting + extra} flagged or found words still to be marked"
        elif row.status == PASS and row.interval[1] > limit:
            row.note = f"too little sound to prove it: could be as high as {row.interval[1]:.1f}"
    else:
        row.note = "no data"
    if along:
        row.details.append(f"{along} other words went along with a cut, within the limit; the sentence marks judge those")
    rows.append(row)
    rows.append(_ratio("edit_scores", "Edits rated 4 or 5 by listeners", sum(r >= 4 for r in ratings), len(ratings),
                       targets["edit_score_ok_min"], unrated))
    if notes:  # truth or output is incomplete, so nothing may claim to have passed
        for r in rows:
            if r.status in (PASS, NOTHING_TO_CHECK):
                r.status, r.note = UNMEASURED, r.note or "the test set or this run is incomplete, see the notes"
    rows += [Row(key, label, ELSEWHERE, note=who) for key, label, who in ELSEWHERE_ROWS]
    return Score(run.version, scored, rows, notes)


def report(result: Score) -> str:
    out = [f"Version {result.version}, {len(result.titles)} titles"]
    for r in result.rows:
        line = f"[{r.status}] {r.label}"
        if r.count is not None and r.total is not None:
            line += f": {r.count} of {r.total:g}" if r.key != "innocent" else f": {r.count} in {r.total:g} hours"
        if r.value is not None:
            line += f" = {r.value:.1f}" if r.key == "innocent" else f" = {r.value:.1%}"
        if r.interval:
            low, high = r.interval
            line += f" (95% interval {low:.1f} to {high:.1f})" if r.key == "innocent" else \
                f" (95% interval {low:.1%} to {high:.1%})"
        line += f"; target {r.target}" if r.target else ""
        out.append(line + (f"; {r.note}" if r.note else ""))
        out += [f"    {d}" for d in r.details]
    out += [f"Note: {n}" for n in result.notes]
    out.append("Every row measured here is met." if result.met else "Not met, or not fully measured.")
    return "\n".join(out)
