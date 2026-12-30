"""Turns a transcript's tokens into readable lines, and shows what a cut does to a sentence."""
from __future__ import annotations

import re
from pathlib import Path

from contract.record import Cue, Fingerprint, Token, Transcript

MAX_LINE = 14       # words in a line made from speech alone
GAP = 1.0           # a silence this long starts a new line


def lines(transcript: Transcript) -> list[list[Token]]:
    """One line per subtitle cue. Words that were only heard are grouped by the pauses between them."""
    out: list[list[Token]] = []
    for tok in sorted(transcript.tokens, key=lambda t: (t.start, t.i)):
        last = out[-1][-1] if out else None
        same = last is not None and last.cue == tok.cue
        if same and tok.cue is None:
            same = tok.start - last.end < GAP and len(out[-1]) < MAX_LINE
        if same:
            out[-1].append(tok)
        else:
            out.append([tok])
    return out


def text(tokens: list[Token]) -> str:
    return " ".join(t.text for t in tokens)


def overlap(a0: float, a1: float, b0: float, b1: float) -> float:
    return max(0.0, min(a1, b1) - max(a0, b0))


def at(transcript: Transcript, start: float, end: float) -> list[Token]:
    """The tokens that lie mostly inside a span, or the nearest one if none does."""
    inside = [t for t in transcript.tokens
              if start <= (t.start + t.end) / 2 <= end or overlap(t.start, t.end, start, end) > (t.end - t.start) / 2]
    if inside or not transcript.tokens:
        return inside
    mid = (start + end) / 2
    return [min(transcript.tokens, key=lambda t: abs((t.start + t.end) / 2 - mid))]


def around(transcript: Transcript, tokens: list[Token], reach: int = 3) -> tuple[list, list, list]:
    """(lines before, the lines holding these tokens, lines after)."""
    wanted = {t.i for t in tokens}
    every = lines(transcript)
    hit = [n for n, line in enumerate(every) if any(t.i in wanted for t in line)]
    if not hit:
        return [], [], []
    first, last = hit[0], hit[-1]
    return every[max(0, first - reach):first], every[first:last + 1], every[last + 1:last + 1 + reach]


def sentence(transcript: Transcript, cut: list[int]) -> tuple[str, str]:
    """The line before and after lifting out these tokens."""
    gone = set(cut)
    _, here, _ = around(transcript, [t for t in transcript.tokens if t.i in gone], 0)
    whole = [t for line in here for t in line]
    return text(whole), text([t for t in whole if t.i not in gone])


_TIME = re.compile(r"(\d+):(\d\d):(\d\d)[,.](\d{1,3})\s*-->\s*(\d+):(\d\d):(\d\d)[,.](\d{1,3})")
_TAGS = re.compile(r"</?(?:[bius]|font)\b[^<>]*>|\{\\[^{}]*\}", re.I)  # formatting only; other <...> stays visible


def read_srt(path: str | Path, title: str, kind: str, source: Fingerprint) -> Transcript:
    """A subtitles-only transcript, so held-back titles can be marked before anything has been listened to.
    Word times are spread over the cue, so they are rough."""
    raw = Path(path).read_bytes()
    try:
        body = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        body = raw.decode("cp1252", "replace")
    cues, tokens = [], []
    for block in re.split(r"\n\s*\n", body.replace("\r\n", "\n").replace("\r", "\n")):
        rows = block.strip().split("\n")
        when = next((n for n, row in enumerate(rows[:2]) if _TIME.search(row)), None)
        if when is None:
            continue
        g = [int(x) for x in _TIME.search(rows[when]).groups()]
        ms = [int(str(x).ljust(3, "0")) for x in (_TIME.search(rows[when]).group(4), _TIME.search(rows[when]).group(8))]
        start = g[0] * 3600 + g[1] * 60 + g[2] + ms[0] / 1000
        end = max(start, g[4] * 3600 + g[5] * 60 + g[6] + ms[1] / 1000)
        words = "\n".join(rows[when + 1:])
        cue = Cue(len(cues), start, end, words)
        cues.append(cue)
        parts = _TAGS.sub("", words).split()
        step = (end - start) / max(1, len(parts))
        for n, part in enumerate(parts):
            tokens.append(Token(len(tokens), part, round(start + n * step, 3), round(start + (n + 1) * step, 3),
                                "subtitle", cue=cue.i))
    return Transcript(title, kind, source, max((c.end for c in cues), default=0.0), None, None, tokens, cues)
