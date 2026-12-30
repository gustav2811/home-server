"""Matching text against the word list: words, whole phrases, compounds, hidden spellings and known mishearings."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Sequence

from contract.config import WordList, normalise
from contract.record import GROUPS

_HIDDEN = re.compile(r"[*#@$%_]")


@dataclass(frozen=True)
class Hit:
    category: str
    first: int                      # index in the list given to find()
    last: int


def _forms(word: str) -> set[str]:
    """Spellings to try: possessive, a dropped g, and stretched letters ("baaanana")."""
    out = {word}
    if word.endswith("'s"):
        out.add(word[:-2])
    if word.endswith("in") and len(word) > 4:
        out.add(word + "g")
    out |= {re.sub(r"(\w)\1{2,}", r"\1" * n, w) for w in out for n in (1, 2)}
    return out


def _hidden(raw: str) -> re.Pattern | None:
    """A pattern for a masked word such as "b*nana" or "b*****", or None. At least the first letter must show."""
    core = raw.strip(".,!?;:\"'\u201c\u201d\u2018\u2019\u2026()-").lower()
    if not re.fullmatch(r"\w[\w'*#@$%]*", core) or not _HIDDEN.search(core) or not core[0].isalpha():
        return None
    parts = re.split(r"([*#@$%]+)", core)
    # One mark can stand for one letter or for several, so at least as many letters as marks when there are several.
    return re.compile("".join(rf"\w{{{len(p)},}}" if len(p) > 1 else r"\w+" if i % 2 else re.escape(p)
                              for i, p in enumerate(parts)))


class Matcher:
    def __init__(self, words: WordList, groups: Sequence[str] = GROUPS):
        self.words: dict[str, str] = {}
        self.phrases: dict[tuple[str, ...], str] = {}
        self.compounds: list[tuple[str, str]] = []
        self.misheard: dict[tuple[str, ...], str] = {}
        for group in GROUPS:
            if group not in groups or group not in words.groups:
                continue
            entry = words.groups[group]
            for w in entry["words"]:
                self._add(w, group)
            for p in entry["phrases"]:
                self._add(p, group)
                self.words.setdefault(p.replace(" ", ""), group)  # written as one word
            self.compounds += [(c, group) for c in entry["compounds"]]
            for wrong in entry["misheard"]:
                self.misheard.setdefault(tuple(wrong.split()), group)

    def _add(self, text: str, group: str) -> None:
        parts = tuple(text.split())
        if len(parts) == 1:
            self.words.setdefault(parts[0], group)
        else:
            self.phrases.setdefault(parts, group)

    def _word(self, raw: str) -> str | None:
        hidden = _hidden(raw)
        if hidden:
            return next((g for w, g in self.words.items() if hidden.fullmatch(w)), None)
        norm = normalise(raw)
        if not norm:
            return None
        for form in _forms(norm):
            if form in self.words:
                return self.words[form]
        squeezed = norm.replace("'", "")
        return next((g for c, g in self.compounds if c in squeezed), None)

    def find(self, texts: Sequence[str | None], heard: bool = False) -> list[Hit]:
        """Hits in a run of words, longest first where they nest. None breaks the run without ending it: it is a word
        with nothing to look at. heard=True also applies the known mishearings."""
        parts: list[tuple[str, int]] = []
        found: list[Hit] = []
        for i, raw in enumerate(texts):
            if raw is None:
                continue
            for piece in raw.split():
                if group := self._word(piece):
                    found.append(Hit(group, i, i))
                for part in re.split(r"[-\u2010-\u2015\u2026/]|\.\.+", piece):
                    if norm := normalise(part):
                        if part != piece and (group := self._word(part)):
                            found.append(Hit(group, i, i))
                        parts.append((norm, i))
        sequences = [*self.phrases.items(), *(self.misheard.items() if heard else ())]
        by_first: dict[str, list[tuple[tuple[str, ...], str]]] = {}
        for seq, group in sequences:
            by_first.setdefault(seq[0], []).append((seq, group))
        for at, (norm, i) in enumerate(parts):
            for form in _forms(norm):
                for seq, group in by_first.get(form, ()):
                    span = parts[at:at + len(seq)]
                    if len(span) == len(seq) and all(w in _forms(n) for w, (n, _) in zip(seq, span)):
                        found.append(Hit(group, i, span[-1][1]))
        out: list[Hit] = []
        for h in sorted(set(found), key=lambda h: (h.first - h.last, h.first, GROUPS.index(h.category))):
            # A listed word inside a listed phrase of the same group goes with the phrase.
            if not any(o.category == h.category and o.first <= h.first and h.last <= o.last for o in out):
                out.append(h)
        return sorted(out, key=lambda h: (h.first, h.last))
