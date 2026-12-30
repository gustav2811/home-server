"""A deliberately wide word search, so a person can mark a held-back title without listening to it.

It must find what the real detector could miss, so it accepts many false hits: other endings, words inside words,
known mishearings, near spellings, single parts of phrases, words split in two, stretched and masked spellings.
"""
from __future__ import annotations

import re
from typing import Iterator

from contract.config import WordList, digest, normalise
from contract.record import Token, Transcript, to_dict

from .testset import SLACK, TestSet, TestSetError, TestTitle

ENDINGS = ("'s", "s'", "ings", "ing", "in", "ers", "er", "ed", "es", "ies", "s", "y")
# Parts of phrases that are too common to point at.
COMMON = set("a an and are as at be but by do for from go good great have he her him his i if in is it its me my no "
             "not of oh on or our she so sake that the their them they this to up us was we what with you your".split())
CENSORED = {"bleep", "bleeps", "bleeped", "bleeping", "beep", "beeps", "expletive", "censored", "redacted"}
MASK = re.compile(r"[*#@$%_\-\u2013\u2014]{2,}|\w[*#@$%]+\w?")
ORDER = ("listed", "misheard", "contains", "masked", "near", "part")  # the most telling reason wins


def _stem(word: str) -> str:
    for end in ENDINGS:
        if word.endswith(end) and len(word) - len(end) >= 3:
            word = word[:-len(end)]
            break
    return word[:-1] if len(word) > 3 and word[-1] == word[-2] else word


def _squeeze(word: str) -> str:
    return re.sub(r"(.)\1+", r"\1", word)


def distance(a: str, b: str, limit: int) -> int:
    """Edits, with a swap of neighbours counting as one. Stops early above the limit."""
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    before, last = [], list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        row = [i]
        for j, y in enumerate(b, 1):
            row.append(min(row[-1] + 1, last[j] + 1, last[j - 1] + (x != y)))
            if i > 1 and j > 1 and x == b[j - 2] and a[i - 2] == y:
                row[j] = min(row[j], before[j - 2] + 1)
        if min(row) > limit:
            return limit + 1
        before, last = last, row
    return last[-1]


class WideSearch:
    def __init__(self, words: WordList):
        self.exact: dict[str, str] = {}      # word -> group
        self.misheard: dict[str, str] = {}
        self.inside: dict[str, str] = {}
        self.parts: dict[str, str] = {}
        self.phrases: dict[tuple[str, ...], str] = {}
        for group, entry in words.groups.items():
            for w in entry["words"]:
                self._phrase_or_word(w, group)
            for p in entry["phrases"]:
                self._phrase_or_word(p, group)
            for c in entry["compounds"]:
                self.inside.setdefault(c, group)
            for heard, meant in entry["misheard"].items():
                self.misheard.setdefault(heard, group)
                if " " not in meant:
                    self.inside.setdefault(meant, group)
        for w, group in self.exact.items():
            if len(w) >= 3:
                self.inside.setdefault(w, group)
        self.stems = {_stem(w): g for w, g in reversed(list(self.exact.items())) if len(w) >= 3}
        self.squeezed = {_squeeze(w): g for w, g in reversed(list(self.inside.items()))}
        self.initials = {w[0]: g for w, g in reversed(list(self.inside.items()))}

    def _phrase_or_word(self, entry: str, group: str) -> None:
        split = tuple(entry.split())
        if len(split) == 1:
            self.exact.setdefault(entry, group)
            return
        self.phrases.setdefault(split, group)
        for part in split:
            if part not in COMMON and len(part) >= 3:
                self.parts.setdefault(part, group)

    def word(self, raw: str) -> tuple[str, str] | None:
        """(how, group) for one word on its own."""
        w = normalise(raw)
        if masked := self._masked(raw):
            return "masked", masked
        if not w:
            return None
        if w in self.exact:
            return "listed", self.exact[w]
        if w in self.misheard:
            return "misheard", self.misheard[w]
        for part, group in self.inside.items():
            if part in w:
                return "contains", group
        stem, squeezed = _stem(w), _squeeze(w)
        if len(stem) >= 3 and stem in self.stems:
            return "contains", self.stems[stem]
        for part, group in self.squeezed.items():
            if len(part) >= 3 and part in squeezed and squeezed != w:
                return "contains", group
        for known, group in self.inside.items():
            limit = 0 if len(known) < 4 else 1 if len(known) < 6 else 2
            if limit and min(distance(w, known, limit), distance(stem, known, limit)) <= limit:
                return "near", group
        for part, group in self.parts.items():
            if part in w or _stem(part) == stem or len(part) > 3 and distance(w, part, 1) <= 1:
                return "part", group
        return None

    def _masked(self, raw: str) -> str | None:
        bare = normalise(raw)
        if bare in CENSORED:
            return next(iter(self.inside.values()), None)
        if MASK.search(raw) and re.search(r"[*#@$%]|^\w[-_\u2013\u2014]{2,}", raw):
            first = re.search(r"\w", raw)
            letter = first.group().lower() if first else None
            if letter is None:  # nothing but symbols
                return next(iter(self.inside.values()), None)
            return self.initials.get(letter)
        return None

    def hits(self, transcript: Transcript) -> Iterator[dict]:
        """Every possible hit in order: start, end, text, category, how."""
        tokens = sorted(transcript.tokens, key=lambda t: (t.start, t.i))
        norm = [normalise(t.text) for t in tokens]
        found: dict[int, tuple[int, str, str]] = {}  # first token -> (length, how, group)
        for n, tok in enumerate(tokens):
            here = [h for h in (self.word(tok.text), self.word(tok.heard) if tok.heard else None) if h]
            if here:
                how, group = min(here, key=lambda h: ORDER.index(h[0]))
                found[n] = (1, how, group)
            for split, group in self.phrases.items():  # several words in a row
                if tuple(norm[n:n + len(split)]) == split:
                    if n not in found or found[n][0] < len(split):
                        found[n] = (len(split), "listed", group)
        for n in range(len(tokens) - 1):               # one word written as two
            if n not in found and n + 1 not in found and norm[n] and norm[n + 1] \
                    and tokens[n + 1].start - tokens[n].end < 1:
                joined = norm[n] + norm[n + 1]
                for known, group in self.inside.items():
                    if len(known) >= 4 and joined.startswith(known) and len(known) > len(norm[n]):
                        found[n] = (2, "contains", group)
                        break
        until = 0
        for n in sorted(found):
            length, how, group = found[n]
            if n < until and length == 1:
                continue  # already inside a longer hit
            until = max(until, n + length)
            part: list[Token] = tokens[n:n + length]
            yield {"start": part[0].start, "end": part[-1].end, "text": " ".join(t.text for t in part),
                   "category": group, "how": how}


def search_title(testset: TestSet, transcript: Transcript, words: WordList, role: str, m1: bool = False,
                 slack: float = SLACK) -> tuple[TestTitle, int]:
    """Adds the title if needed, and queues every hit for marking. Safe to repeat: existing marks stay."""
    if not any(normalise(t.text) for t in transcript.tokens):
        raise TestSetError(f"{transcript.title}: no dialogue to search")
    with testset.locked():
        title = testset.add_title(transcript, role, m1)
        script = testset.store.load_transcript(title.title) or transcript
        added = testset.add_unmarked(title.title, [{**h, "slack": slack} for h in WideSearch(words).hits(script)],
                                     "wide-search")
        title = testset.load(title.title)
        title.searched = digest([to_dict(script)["tokens"], words.groups])
        testset.save(title)
        return title, added

