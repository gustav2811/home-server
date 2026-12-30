"""Step 1: subtitles and speech recognition merged into one transcript, and the listed words in it.

Comparing what was heard with the script around it, rather than trusting either alone, is Cens-arr's idea (MIT).
"""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Collection
from dataclasses import dataclass, replace
from difflib import SequenceMatcher
from typing import Sequence

from contract.config import normalise
from contract.record import ASR, BOTH, SUBTITLE, Cue, Token

from .subtitles import listed_words, new_starts, sentence_ends, spoken
from .words import CLOSE, Matcher

BLOCK = 150                         # subtitle words aligned at a time; difflib on a whole film takes minutes
LONGEST_WORD = 3.0                  # whisper sometimes stretches one word over a long silence before it
SLACK = 1.5                         # how far a word may be from its cue

# Common English words. Speech with hardly any of them isn't English, or wasn't understood.
COMMON = frozenset("""a about all and are as at be but can come did do for from get go going good got had have he her
here him his how i i'll i'm if in is it it's just know like look me my no not now of oh on one or out right see she so
some tell that that's the them then there they this time to up us want was we well were what when where who why will
with would yes you you're your""".split())


# ---------- merging ----------

@dataclass
class _Sub:
    text: str
    norm: str
    cue: int
    start: float                    # guessed from its place in the cue
    end: float


def _spread(words: Sequence[str], start: float, end: float) -> list[tuple[float, float]]:
    """Shares a stretch of time out by word length."""
    weights = [len(normalise(w)) + 2 for w in words]
    total, at, out = sum(weights), start, []
    for w in weights:
        nxt = at + (end - start) * w / total
        out.append((at, nxt))
        at = nxt
    return out


def _script(cues: Sequence[Cue], matcher: Matcher | None) -> list[_Sub]:
    out = []
    for cue in cues:
        words = listed_words(cue.text, matcher) if matcher else spoken(cue.text)
        out += [_Sub(w, normalise(w), cue.i, a, b) for w, (a, b) in zip(words, _spread(words, cue.start, cue.end))]
    return out


def _offset(subs: Sequence[_Sub], heard: Sequence[Token], norms: Sequence[str], default: float) -> float:
    """How much later the speech is than the subtitles, from words rare enough to be the same one."""
    lo, hi = subs[0].start - 60, subs[-1].end + 60
    places: dict[str, list[float]] = {}
    for t, n in zip(heard, norms):
        if lo <= t.start <= hi and len(n) >= 4:
            places.setdefault(n, []).append(t.start)
    count = Counter(s.norm for s in subs)
    diffs, asked = [], 0
    for s in subs:
        if len(s.norm) >= 4 and count[s.norm] <= 3:
            asked += 1
            if len(places.get(s.norm, ())) <= 3:
                diffs += [t - s.start for t in places.get(s.norm, ()) if abs(t - s.start) <= 45]
    if not diffs:
        return default
    best = max(diffs, key=lambda d: sum(abs(d - e) <= 0.6 for e in diffs))
    near = sorted(e for e in diffs if abs(best - e) <= 0.6)
    return near[len(near) // 2] if len(near) >= max(6, 0.3 * asked) else default


def _cuts(subs: Sequence[_Sub]) -> list[int]:
    """Where to split the script: at the longest pause in reach."""
    out, at = [0], 0
    while len(subs) - at > 2 * BLOCK:
        ends = [i for i in range(at + BLOCK // 2, at + 2 * BLOCK) if subs[i].cue != subs[i - 1].cue] or [at + BLOCK]
        at = max(ends, key=lambda i: subs[i].start - subs[i - 1].end)
        out.append(at)
    return out + [len(subs)]


def merge(cues: Sequence[Cue], heard: Sequence[Token], matcher: Matcher | None = None
          ) -> tuple[list[Token], dict]:
    """One token list. Subtitle words carry the recogniser's times where it heard them; words it heard and the
    subtitles leave out are added; `heard` notes where the two differ. Also returns how well they agree. With a
    `matcher`, a cue with a listed word in brackets or in a name label counts as spoken from end to end."""
    heard = [replace(t, start=max(t.start, t.end - LONGEST_WORD)) for t in heard]
    subs, norms = _script(cues, matcher), [normalise(t.text) for t in heard]
    out: list[Token] = []
    matched, offsets, offset, first = 0, [], 0.0, 0
    bounds = _cuts(subs) if subs else []
    for a, b in zip(bounds, bounds[1:]):
        block = subs[a:b]
        offset = _offset(block, heard, norms, offset)
        offsets.append(round(offset, 2))
        stop = len(heard)
        if b < len(subs):
            edge = (subs[b - 1].end + subs[b].start) / 2 + offset
            stop = next((i for i in range(first, len(heard)) if (heard[i].start + heard[i].end) / 2 > edge), len(heard))
        tokens, same = _merge_block(block, heard[first:stop], norms[first:stop], offset)
        out += tokens
        matched += same
        first = stop
    out += [replace(t) for t in heard[first:]] if subs else [replace(t) for t in heard]
    for i, t in enumerate(out):
        t.i = i
        t.start, t.end = round(t.start, 3), round(max(t.end, t.start + 0.01), 3)
    share = matched / max(1, min(len(subs), len(heard)))
    return out, {"subtitle_words": len(subs), "heard_words": len(heard), "agree": round(share, 3), "offsets": offsets}


def heard_in(tokens: Sequence[Token]) -> list[Token]:
    """What the recogniser heard, from a merged transcript, so that new subtitles don't need new listening."""
    out: list[Token] = []
    for t in tokens:
        if t.source == SUBTITLE and not t.heard:
            continue
        words = t.heard.split() if t.heard else [t.text]
        for word, (a, b) in zip(words, _spread(words, t.start, t.end)):
            out.append(Token(len(out), word, a, b, ASR, t.confidence))
    return out


def _merge_block(subs: Sequence[_Sub], heard: Sequence[Token], norms: Sequence[str], offset: float
                 ) -> tuple[list[Token], int]:
    out: list[Token | tuple[_Sub, ...]] = []
    same = 0
    for op, a1, a2, b1, b2 in SequenceMatcher(None, [s.norm for s in subs], list(norms), autojunk=False).get_opcodes():
        script, sound = subs[a1:a2], heard[b1:b2]
        if op == "equal":
            for s, t in zip(script, sound):
                if abs(t.start - s.start - offset) > 5 and len(script) < 4:  # a chance match somewhere else
                    out += [(s,), replace(t)]
                    continue
                same += 1
                out.append(Token(0, s.text, t.start, t.end, BOTH, t.confidence, s.cue))
        elif op == "replace" and _plausible(script, sound, offset):
            out += _differ(script, sound)
        else:
            # The two in time order, so that what was heard can still serve as a neighbour.
            mixed = [(s.start + offset, 0, (s,)) for s in script] + [(t.start, 1, replace(t)) for t in sound]
            out += [x for *_, x in sorted(mixed, key=lambda x: x[:2])]
    return _place_missing(out, offset), same


def _plausible(script: Sequence[_Sub], sound: Sequence[Token], offset: float) -> bool:
    """Is this the same moment, said differently, rather than two unrelated things?"""
    return (len(sound) <= 3 * len(script) + 2 and len(script) <= 3 * len(sound) + 2
            and sound[0].start < script[-1].end + offset + SLACK and sound[-1].end > script[0].start + offset - SLACK)


def _differ(script: Sequence[_Sub], sound: Sequence[Token]) -> list[Token]:
    if len(script) == len(sound):
        return [Token(0, s.text, t.start, t.end, SUBTITLE, t.confidence, s.cue, t.text)
                for s, t in zip(script, sound)]
    places = _spread([s.text for s in script], sound[0].start, sound[-1].end)
    given: list[list[Token]] = [[] for _ in script]
    for t in sound:
        given[max(range(len(script)), key=lambda i: min(t.end, places[i][1]) - max(t.start, places[i][0]))].append(t)
    return [Token(0, s.text, a, b, SUBTITLE, min((t.confidence or 0 for t in g), default=None), s.cue,
                  " ".join(t.text for t in g) or None) for s, (a, b), g in zip(script, places, given)]


def _place_missing(items: list[Token | tuple[_Sub, ...]], offset: float) -> list[Token]:
    """Times for words only the subtitles have: between the neighbours that were heard, near where the cue says."""
    out: list[Token] = []
    i = 0
    while i < len(items):
        if isinstance(items[i], Token):
            out.append(items[i])
            i += 1
            continue
        j = i
        while j < len(items) and not isinstance(items[j], Token):
            j += 1
        words = [x[0] for x in items[i:j]]
        left = out[-1].end if out else 0.0
        right = items[j].start if j < len(items) else float("inf")
        # Each cue on its own: the words of two cues can have a long pause between them.
        k = 0
        while k < len(words):
            m = k
            while m < len(words) and words[m].cue == words[k].cue:
                m += 1
            part = words[k:m]
            need = sum(0.07 * len(w.norm) + 0.08 for w in part)
            a, b = part[0].start + offset, part[-1].end + offset
            lo, hi = max(left, a - 0.5), min(right, b + 0.5)
            if hi - lo < 0.5 * need:    # no room: the recogniser filled the time with something else
                middle = min(max((a + b) / 2, left), right)
                lo, hi = max(0.0, middle - need / 2), middle + need / 2
            elif hi - lo > need:
                middle = min(max((a + b) / 2, lo + need / 2), hi - need / 2)
                lo, hi = middle - need / 2, middle + need / 2
            for w, (s, e) in zip(part, _spread([w.text for w in part], lo, hi)):
                out.append(Token(0, w.text, s, e, SUBTITLE, None, w.cue))
            left, k = hi, m
        i = j
    return out


def understood(tokens: Sequence[Token]) -> float:
    """The share of heard words that are common English ones: about half in English speech."""
    words = [normalise(t.text) for t in tokens]
    return sum(w in COMMON for w in words) / max(1, len(words))


# ---------- flagging ----------

@dataclass
class Flag:
    category: str
    tokens: list[int]
    text: str
    source: str
    confidence: float


def sung(cues: Sequence[Cue]) -> set[int]:
    return {c.i for c in cues if re.search("[\u266a\u266b\u266c]", c.text)}


def breaks(tokens: Sequence[Token], cues: Sequence[Cue]) -> set[int]:
    """The words that begin a new sentence or a new speaker's words, or come after a pause."""
    out = {i + 1 for i, t in enumerate(tokens) if sentence_ends(t.text) or sentence_ends(t.heard or "")}
    out |= {i for i in range(1, len(tokens)) if tokens[i].start - tokens[i - 1].end > CLOSE}
    groups: dict[int, list[int]] = {}
    for i, t in enumerate(tokens):
        if t.cue is not None:
            groups.setdefault(t.cue, []).append(i)
    for cue in cues:
        if group := groups.get(cue.i):
            starts = new_starts(cue.text, len(spoken(cue.text)) != len(group))
            out |= {group[n] if n < len(group) else group[-1] + 1 for n in starts}
    return out


def flag(tokens: Sequence[Token], cues: Sequence[Cue], matcher: Matcher, songs: bool = True,
         gone: Collection[int] = ()) -> list[Flag]:
    """Every listed word, in the subtitles or in what was heard. `gone` are words already removed: what is on either
    side of one can make a phrase."""
    skip = set() if songs else sung(cues)
    texts = [None if t.cue in skip or i in gone else t.text for i, t in enumerate(tokens)]
    heard = [None if text is None else t.heard or (t.text if t.source in (ASR, BOTH) else None)
             for t, text in zip(tokens, texts)]
    times, ends = [(t.start, t.end) for t in tokens], breaks(tokens, cues)
    # What was heard goes second, so the same words found in both places are one hit from the subtitles.
    hits = [(h, False) for h in matcher.find([t if tokens[i].cue is not None else None for i, t in enumerate(texts)],
                                              times=times, breaks=ends)]
    hits += [(h, True) for h in matcher.find(heard, heard=True, times=times, breaks=ends)]
    out: list[Flag] = []
    for h, by_ear in sorted(hits, key=lambda x: (x[0].first - x[0].last, x[1], x[0].first)):
        span = list(range(h.first, h.last + 1))
        twin = next((f for f in out if f.category == h.category and set(span) <= set(f.tokens)), None)
        if twin:
            if by_ear and twin.source == SUBTITLE:  # heard as another spelling of the same word
                twin.source, twin.confidence = BOTH, 0.9
            continue
        part = [tokens[i] for i in span]
        scores = [t.confidence for t in part if t.confidence is not None] or [0.5]
        if by_ear:
            source, confidence = ASR, min(scores)
        elif all(t.source == BOTH for t in part):
            source, confidence = BOTH, 0.9 + 0.1 * min(scores)
        else:
            source, confidence = SUBTITLE, 0.6
        text = " ".join((t.heard or t.text) if by_ear else t.text for t in part)
        out.append(Flag(h.category, span, text, source, round(confidence, 3)))
    return sorted(out, key=lambda f: (f.tokens[0], f.tokens[-1]))
