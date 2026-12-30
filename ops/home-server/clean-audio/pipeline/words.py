"""Matching text against the word list: words, whole phrases, compounds, hidden spellings and known mishearings."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Collection, Sequence

from contract.config import WordList, normalise
from contract.record import GROUPS

CLOSE = 1.0                         # seconds; as far apart as words said together can be
PAUSE = 10.0                        # seconds; words further apart than this don't make a phrase. The silence between
                                    # the parts isn't cut: see apart()
_HIDDEN = re.compile(r"[*#@$%_]")
# Letters that look like others: Cyrillic, Greek, and Latin ones that don't come apart into a letter and an accent.
_LOOKALIKE = str.maketrans("\u0430\u0432\u0441\u0435\u04bb\u0456\u0458\u043a\u043c\u043d\u043e\u0440"
                           "\u0455\u0442\u0443\u0445"
                           "\u0501\u051b\u051d\u04cf\u0261\u0131\u0142\u00f8\u0111"
                           "\u03b1\u03b2\u03b5\u03b7\u03b9\u03ba\u03bd\u03bf\u03c1\u03c4\u03c5\u03c7\u03c9",
                           "abcehijkmhopstyx" "dqwlgilod" "abenikvoptuxw")
# Capitals that look like another letter than their small form does.
_CAPITALS = str.maketrans("\u0397\u039d\u03a5", "HNY")
_DIGITS = str.maketrans("013457$@", "oieastsa")


@dataclass(frozen=True)
class Hit:
    category: str
    first: int                      # index in the list given to find()
    last: int


def fold(text: str) -> str:
    """Lower case with accents, invisible characters and look-alike letters undone, so none of them hides a word."""
    text = unicodedata.normalize("NFKC", text).translate(_CAPITALS)
    text = unicodedata.normalize("NFKD", text.casefold())
    text = "".join(c for c in text if unicodedata.category(c) not in ("Mn", "Cf"))
    return text.translate(_LOOKALIKE).replace("\u2019", "'").replace("\u2018", "'")


def _forms(word: str) -> set[str]:
    """Spellings to try: without an ending ("banana's", "banana'd"), a dropped g, and stretched letters ("baaanana")."""
    out = {word}
    out.add(re.sub(r"'(s|d|ll|re|ve|m)$", "", word))
    if word.endswith("in") and len(word) > 4:
        out.add(word + "g")
    out |= {re.sub(r"(\w)\1{2,}", r"\1" * n, w) for w in out for n in (1, 2)}
    return out


def _hidden(raw: str) -> re.Pattern | None:
    """A pattern for a masked word such as "b*nana" or "b*****", or None. At least the first letter must show."""
    core = raw.strip(".,!?;:\"'\u201c\u201d()[]_-")
    if not re.fullmatch(r"\w[\w'*#@$%]*", core) or not _HIDDEN.search(core) or not core[0].isalpha():
        return None
    parts = re.split(r"([*#@$%_]+)", core)
    # One mark can stand for one letter or for several, so at least as many letters as marks when there are several.
    return re.compile("".join(re.escape(p) if not i % 2 else rf"\w{{{len(p)},}}" for i, p in enumerate(parts)))


def apart(times: Sequence[tuple[float, float]], pause: float) -> list[tuple[int, int]]:
    """The first and last of each run of words without a longer pause in it."""
    starts = [0, *(i for i in range(1, len(times)) if times[i][0] - times[i - 1][1] > pause)]
    return list(zip(starts, [i - 1 for i in starts[1:]] + [len(times) - 1]))


class Matcher:
    def __init__(self, words: WordList, groups: Sequence[str] = GROUPS):
        self.words: dict[str, str] = {}
        self.phrases: dict[tuple[str, ...], str] = {}
        self.compounds: list[tuple[str, str]] = []
        self.misheard: dict[tuple[str, ...], str] = {}
        self.means: dict[str, str] = {}  # a one-word mishearing -> the word it stands for
        for group in GROUPS:
            if group not in groups or group not in words.groups:
                continue
            entry = words.groups[group]
            for w in entry["words"]:
                self._add(w, group)
            for p in entry["phrases"]:
                self._add(p, group)
                self.words.setdefault(fold(p).replace(" ", ""), group)  # written as one word
            self.compounds += [(fold(c), group) for c in entry["compounds"]]
            for wrong, right in entry["misheard"].items():
                self.misheard.setdefault(tuple(fold(wrong).split()), group)
                self.means.setdefault(fold(wrong), fold(right))

    def _add(self, text: str, group: str) -> None:
        parts = tuple(fold(text).split())
        if len(parts) == 1:
            self.words.setdefault(parts[0], group)
        else:
            self.phrases.setdefault(parts, group)

    def _word(self, raw: str) -> str | None:
        """The group of one word, already folded."""
        if hidden := _hidden(raw):
            if group := next((g for w, g in self.words.items() if hidden.fullmatch(w)), None):
                return group
        norms = [normalise(raw)]
        if re.search(r"[^\W\d_]", raw) and (letters := raw.translate(_DIGITS)) != raw:  # "b4nana"
            norms.append(normalise(letters))
        for norm in filter(None, norms):
            for form in _forms(norm):
                if form in self.words:
                    return self.words[form]
            squeezed = norm.replace("'", "")
            if group := next((g for c, g in self.compounds if c in squeezed), None):
                return group
        return None

    def same(self, a: str, b: str) -> bool:
        """Is this the same word, give or take its spelling, its ending or a known mishearing?"""
        def forms(text: str) -> set[str]:
            norm = normalise(fold(text))
            return _forms(norm) | _forms(self.means.get(norm, norm))
        return bool(forms(a) & forms(b) - {""})

    def vocabulary(self) -> set[str]:
        """Every listed word, and the words of the phrases."""
        return {*self.words, *(w for p in self.phrases for w in p)} - {"".join(p) for p in self.phrases}

    def find(self, texts: Sequence[str | None], heard: bool = False,
             times: Sequence[tuple[float, float]] | None = None, breaks: Collection[int] | None = ()) -> list[Hit]:
        """Hits in a run of words, longest first where they nest. None breaks the run without ending it: it is a word
        with nothing to look at. heard=True also applies the known mishearings. With `times`, the (start, end) of each
        word, a very long pause ends a phrase.
        A phrase with a word that is also listed by itself is stricter, because that word goes anyway and the others may
        be innocent: it ends at a pause over CLOSE and at `breaks`, the words that begin a new sentence or speaker.
        With None such phrases aren't looked for, only the word."""
        parts: list[tuple[str, int]] = []
        found: list[Hit] = []
        for i, raw in enumerate(texts):
            if raw is None:
                continue
            for piece in fold(raw).split():
                if group := self._word(piece):
                    found.append(Hit(group, i, i))
                for part in re.split(r"[^\w'*#@$%]+|_+", piece):
                    if norm := normalise(part):
                        if part != piece and (group := self._word(part)):
                            found.append(Hit(group, i, i))
                        parts.append((norm, i))
        sequences = [*self.phrases.items(), *(self.misheard.items() if heard else ())]
        by_first: dict[str, list[tuple[tuple[str, ...], str]]] = {}
        strict = {seq for seq, _ in sequences if len(seq) > 1 and any(self._word(w) for w in seq)}
        for seq, group in sequences:
            if seq in strict and breaks is None:
                continue
            by_first.setdefault(seq[0], []).append((seq, group))
        for at, (norm, i) in enumerate(parts):
            for form in _forms(norm):
                for seq, group in by_first.get(form, ()):
                    span = parts[at:at + len(seq)]
                    if (len(span) == len(seq) and all(w in _forms(n) for w, (n, _) in zip(seq, span))
                            and (times is None or all(times[k][0] - times[j][1] <= (CLOSE if seq in strict else PAUSE)
                                                      for (_, j), (_, k) in zip(span, span[1:]) if j != k))
                            and not (seq in strict and any(b in breaks for b in range(i + 1, span[-1][1] + 1)))):
                        found.append(Hit(group, i, span[-1][1]))
        out: list[Hit] = []
        for h in sorted(set(found), key=lambda h: (h.first - h.last, h.first, GROUPS.index(h.category))):
            # A listed word inside a listed phrase of the same group goes with the phrase.
            if not any(o.category == h.category and o.first <= h.first and h.last <= o.last for o in out):
                out.append(h)
        return sorted(out, key=lambda h: (h.first, h.last))
