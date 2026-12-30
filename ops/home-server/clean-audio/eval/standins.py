"""Test helpers: made-up dialogue and a stand-in for the pipeline's `decide`. Not for real use."""
from __future__ import annotations

from contract.config import Version, WordList, normalise
from contract.interfaces import JudgeUnavailable
from contract.record import BLASPHEMY, INNOCENT, KEEP, REMOVE, SINCERE, Cue, Fingerprint, Store, Token, Transcript, \
    WordRecord

WORDS = WordList.parse({
    "strong": {"words": ["banana", "bananas"], "compounds": ["banana"], "misheard": {"bandana": "banana"}},
    "slur": {"words": ["turnip"]},
    "crude": {"words": ["cucumber"]},
    "blasphemy": {"words": ["pumpkin"], "phrases": ["great pumpkin", "oh my pumpkin"]},
})


def words(**misheard: str) -> WordList:
    """The usual list plus extra mishearings: how these tests make one version better or worse than another."""
    out = WordList.parse(WORDS.groups)
    out.groups["strong"]["misheard"].update(misheard)
    return out


def transcript(title: str, lines: list[str], source: int = 1, recogniser: str = "stand-in") -> Transcript:
    """Half a second a word, a second between lines."""
    tokens, cues, now = [], [], 0.0
    for line in lines:
        begin = now
        for word in line.split():
            tokens.append(Token(len(tokens), word, now, now + 0.4, "both", 0.9, len(cues)))
            now += 0.5
        cues.append(Cue(len(cues), begin, now, line))
        now += 1
    return Transcript(title, "film", Fingerprint(source, f"{title}-{source}"), now, "en", recogniser, tokens, cues)


class StandInJudge:
    """Removes everything, except blasphemy in a line with "pray" and any id listed in `keep`."""
    model = "stand-in"

    def __init__(self, prompt: str = "p1", reachable: bool = True, keep_blasphemy: bool = True):
        self.prompt_hash, self.reachable, self.keep_blasphemy, self.asked = prompt, reachable, keep_blasphemy, 0

    def ask(self, request: dict):
        self.asked += 1
        if not self.reachable:
            raise JudgeUnavailable()
        cue = {d["i"]: d["cue"] for d in request["dialogue"]}
        prayer = {d["cue"] for d in request["dialogue"] if normalise(d["text"]) == "pray"}
        return {"keep": [f["id"] for f in request["flagged"] if self.keep_blasphemy and f["category"] == BLASPHEMY
                         and cue[f["tokens"][0]] in prayer]}


def decide(script: Transcript, words: WordList, judge, config: dict) -> list[WordRecord]:
    flagged = []
    for t in script.tokens:
        w = normalise(t.text)
        for group, entry in words.groups.items():
            if w in entry["words"] or w in entry["misheard"] or any(c in w for c in entry["compounds"]):
                flagged.append((t, group))
                break
    if not flagged:
        return []
    request = {"kind": script.kind, "story_limit": config["judge"]["story_limit"][script.kind],
               "dialogue": [{"i": t.i, "text": t.text, "cue": t.cue} for t in script.tokens],
               "flagged": [{"id": f"w{n}", "category": g, "tokens": [t.i]} for n, (t, g) in enumerate(flagged)]}
    by = "judge"
    try:
        kept = judge.ask(request)["keep"]
    except JudgeUnavailable:
        kept, by = [], "fallback"
    out = []
    for n, (t, group) in enumerate(flagged):
        keep = f"w{n}" in kept
        out.append(WordRecord(f"w{n}", t.start, t.end, group, "both", t.text, KEEP if keep else REMOVE, "why",
                              [t.i], (SINCERE if group == BLASPHEMY else INNOCENT) if keep else None,
                              [] if keep else [t.i], None if keep else max(0.0, t.start - .05), None if keep else t.end + .05,
                              0.9, by))
    return out


def version(name: str, prompt: str = "p1") -> Version:
    return Version(name, "stand-in", "stand-in-2", "stand-in", prompt, "s")


def save(store: Store, *scripts: Transcript) -> None:
    for s in scripts:
        store.save_transcript(s)
