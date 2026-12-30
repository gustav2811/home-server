"""Reading subtitles, and writing the clean ones. Subtitle text comes from strangers: it is only ever data."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

from contract.config import normalise
from contract.record import Cue, Token

from .audio import ENGLISH, SoundError, TextStream, run, url
from .words import Matcher

TEXT_CODECS = ("subrip", "srt", "ass", "ssa", "mov_text", "webvtt", "text")
MAX_BYTES = 8 * 1024 * 1024         # a film's subtitles are about 100 KB

_TIME = re.compile(r"(\d+):(\d\d):(\d\d)[,.](\d{1,3})\s*-->\s*(\d+):(\d\d):(\d\d)[,.](\d{1,3})")
# Only real tags. "<banana>" is text, and some players show it.
_MARKUP = r"</?(?:i|b|u|s|c|v|font|span|lang|ruby|rt|p|div|em|strong)\b[^<>\n]{0,300}>"
_TAG = re.compile(_MARKUP + r"|</?br\b[^<>\n]{0,20}>|<\d[\d:.]*>|\{\\[^}\n]*\}", re.I)
_SOUND = re.compile(r"\[[^\]]*\]|\([^)]*\)")
_NOTE = re.compile(r"[\u266a\u266b\u266c#]+(?=\s|$)|[\u266a\u266b\u266c]+")
_LABEL = re.compile(r"[A-Z][A-Z0-9 .'&#-]{0,30}:(?=\s|$)")
_CHUNK = r"[^\s<\[(\])\u266a\u266b\u266c]+"
# "ban<i>ana</i>" is one word with a tag inside it.
_WORD = re.compile(rf"{_CHUNK}(?:(?<=\w)(?:{_MARKUP})+(?=\w){_CHUNK})*", re.I)
_DASHED = re.compile(r"(?<=\w)([!?.,\"'\u2019\u201d]*(?:--+|[\u2014\u2013]|\u2026|\.\.\.+))(?=[\"'\u201c]?\w)")
_DRAWING = re.compile(r"^\s*m\s+-?\d+(\.\d+)?\s+-?\d+")


# ---------- reading ----------

def parse_srt(text: str) -> list[Cue]:
    out: list[Cue] = []
    seen: set[tuple[float, float, str]] = set()
    lines = text.replace("\r\n", "\n").replace("\r", "\n").replace("\ufeff", "").split("\n")
    starts = [i for i, line in enumerate(lines) if _TIME.search(line)]
    for n, i in enumerate(starts):
        end = starts[n + 1] if n + 1 < len(starts) else len(lines)
        body = lines[i + 1:end]
        if n + 1 < len(starts) and body and body[-1].strip().isdigit():
            body.pop()              # the next cue's number
        h, m, s, f, h2, m2, s2, f2 = _TIME.search(lines[i]).groups()
        a = int(h) * 3600 + int(m) * 60 + int(s) + int(f.ljust(3, "0")) / 1000
        b = int(h2) * 3600 + int(m2) * 60 + int(s2) + int(f2.ljust(3, "0")) / 1000
        words = re.sub(r"</?font[^>]*>|\{\\[^}]*\}|&shy;", "", "\n".join(body)).replace("\\h", " ").strip()
        words = "".join(c for c in words if c == "\n" or c.isprintable())
        if words and b > a and not _DRAWING.match(words) and (a, b, words) not in seen:
            seen.add((a, b, words))  # ASS often repeats a line for its shadow
            out.append(Cue(0, a, b, words))
    out.sort(key=lambda c: (c.start, c.end))
    for i, cue in enumerate(out):
        cue.i = i
    return out


def _sidecars(video: Path) -> list[tuple[Path, bool, bool]]:
    """(path, forced, hearing-impaired) for text subtitles next to the video, as Bazarr writes them."""
    out = []
    for path in sorted(video.parent.iterdir()) if video.parent.is_dir() else []:
        if path.suffix.lower() not in (".srt", ".ass", ".vtt") or not path.name.startswith(video.stem + "."):
            continue
        marks = path.name[len(video.stem) + 1:].lower().split(".")[:-1]
        if not marks or any(m in ENGLISH or m.startswith("en-") for m in marks):
            out.append((path, "forced" in marks, bool({"sdh", "hi", "cc"} & set(marks))))
    return out


def _convert(path: Path, stream: int) -> str:
    """Through ffmpeg, so ASS, MP4 text and WebVTT all arrive as SRT with file times."""
    return run(["ffmpeg", "-v", "error", "-copyts", "-i", url(path), "-map", f"0:s:{stream}", "-f", "srt", "-"]
               ).decode("utf-8", errors="replace")


def _sidecar_text(path: Path) -> str:
    if path.stat().st_size > MAX_BYTES:
        return ""
    raw = path.read_bytes()
    if path.suffix.lower() != ".srt":
        return _convert(path, 0)
    for encoding in ("utf-8-sig", "utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "cp1252"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            pass
    return raw.decode("latin-1")


def load(video: Path, streams: Sequence[TextStream]) -> tuple[list[Cue], str] | None:
    """The full English subtitles and where they came from. Forced, commentary and signs-only tracks are never full,
    however they are labelled, so anything much shorter than the longest is dropped too."""
    choices = []
    for s in streams:
        if s.codec in TEXT_CODECS and not s.forced and not s.extra and (s.language in ENGLISH or s.language == "und"):
            choices.append((s.language not in ENGLISH, 0, s.sdh, not s.default, s.index, f"stream {s.index}",
                            lambda s=s: _convert(video, s.index)))
    for n, (path, forced, sdh) in enumerate(_sidecars(video)):
        if not forced:
            choices.append((False, 1, sdh, True, n, path.name, lambda p=path: _sidecar_text(p)))
    loaded = []
    for *rank, name, read in choices:
        try:
            cues = parse_srt(read()[:MAX_BYTES])
        except (SoundError, OSError):
            continue
        size = sum(len(spoken(c.text)) for c in cues)
        if size:
            loaded.append((size, rank, name, cues))
    if not loaded:
        return None
    longest = max(size for size, *_ in loaded)
    size, _, name, cues = min((x for x in loaded if x[0] >= 0.6 * longest), key=lambda x: x[1])
    return cues, name


# ---------- the parts of a cue ----------

@dataclass
class Piece:
    kind: str                       # word, tag, sound, label, note, space, line or mark
    text: str


def pieces(text: str, whole: bool = False) -> list[Piece]:
    """Splits a cue. Only `word` pieces are spoken: "[door slams]", "TOM:" and formatting are not. With `whole`, the
    words in brackets and labels count too."""
    out: list[Piece] = []
    at, fresh = 0, True             # fresh: nothing but tags and a dash since the line began
    while at < len(text):
        rest = text[at]
        if rest == "\n":
            out.append(Piece("line", "\n"))
            at, fresh = at + 1, True
            continue
        if rest.isspace():
            out.append(Piece("space", " "))
            at += 1
            continue
        for kind, pattern in (("tag", _TAG), ("sound", _SOUND), ("note", _NOTE), ("label", _LABEL), ("word", _WORD)):
            if kind == "label" and not fresh or whole and kind in ("sound", "label"):
                continue
            if m := pattern.match(text, at):
                break
        else:
            kind, m = "mark", re.compile(".", re.S).match(text, at)
        chunk = m.group()
        at = m.end()
        if kind != "word":
            out.append(Piece(kind, chunk))
        else:
            chunk = re.sub(r"^([\u2014\u2013-]+)(?=[\"'\u201c]?\w)", "\\1\n", chunk)
            for part in _DASHED.sub(lambda d: d.group(1) + "\n", chunk).split("\n"):
                word = re.search(r"\w", part) or re.search(r"\*{2,}", part)
                out.append(Piece("word" if word else "mark", part))
        if kind not in ("tag", "sound") and out[-1].text not in ("-", "\u2013", "\u2014"):
            fresh = False
    return out


def spoken(text: str, whole: bool = False) -> list[str]:
    return [_TAG.sub("", p.text) for p in pieces(text, whole) if p.kind == "word"]


def new_starts(text: str, whole: bool = False) -> set[int]:
    """The numbers of the spoken words that begin a new sentence or a new speaker's words. One more than the last word
    means that the cue ends with a finished sentence."""
    out: set[int] = set()
    count, fresh = 0, True          # fresh: no word yet on this line
    for p in pieces(text, whole):
        if p.kind == "line":
            fresh = True
        elif p.kind == "label" or p.kind == "mark" and (p.text in ".?!" or fresh and p.text[0] in "->\u2013\u2014"):
            out.add(count)
        elif p.kind == "word":
            count, fresh = count + 1, False
            if sentence_ends(_TAG.sub("", p.text)):
                out.add(count)
    return out


def listed_words(text: str, matcher: Matcher) -> list[str]:
    """The spoken words, or all of them if a listed one is in brackets or in a label: "(You banana!)" is usually
    said, by someone out of view."""
    plain, whole = spoken(text), spoken(text, True)
    if plain == whole:
        return plain

    def hits(words: list[str]) -> list[list[str]]:
        return [words[h.first:h.last + 1] for h in matcher.find(words)]
    return whole if hits(whole) != hits(plain) else plain


# ---------- cleaning ----------

_LEAD = re.compile(r"^[^\w*']+")
_TRAIL = re.compile(r"[^\w*']+$")
_ENDS = ".?!\u2026"
_OPEN, _CLOSE = "\"\u201c\u00ab", "\"\u201d\u00bb"


def sentence_ends(text: str) -> bool:
    """Three dots don't count: the speaker goes on."""
    return bool(re.search(r"(?<!\.)[.?!][\"\u201d'\u2019)\]]*$", text))


def _ends_sentence(text: str) -> bool:
    return bool(re.search(r"[.?!\u2026:][\"\u201d')]*$", text))


def _capital(text: str) -> str:
    m = re.search(r"\w", text)
    return text[:m.start()] + m.group().upper() + text[m.end():] if m else text


def _mend(before: Piece | None, run_: list[Piece], after: Piece | None) -> None:
    """Moves the punctuation that still belongs somewhere from the lost words to their neighbours."""
    lead = (_LEAD.search(run_[0].text) or [""])[0]
    trail = (_TRAIL.search(run_[-1].text) or [""])[0]
    joined = "".join(p.text for p in run_)
    opened = any(c in _OPEN for c in lead)
    closed = any(c in _CLOSE for c in trail)
    starts = before is None or _ends_sentence(before.text)
    end = "".join(c for c in trail if c in _ENDS)
    pause = "".join(c for c in trail if c in ",;:\u2014\u2013-")
    if before is not None and not starts:
        tail = (_TRAIL.search(before.text) or [""])[0]
        if end:
            before.text = before.text[:len(before.text) - len(tail)] + re.sub(r"[,;:\u2014\u2013-]+", "", tail) + end
        elif pause and after is not None and not tail:
            before.text += pause
    if before is not None and closed and not opened:
        before.text += next(c for c in trail if c in _CLOSE)
    if after is not None and opened and not closed:
        after.text = next(c for c in lead if c in _OPEN) + after.text
    if after is not None and starts and (m := re.search(r"\w", joined)) and m.group().isupper():
        after.text = _capital(after.text)


def _no_empty_tags(text: str) -> str:
    previous = None
    while previous != text:
        previous, text = text, re.sub(r"<(\w+)[^<>]*>(\s*)</\1>", r"\2", text)
    return text


def _tidy_brackets(text: str) -> str:
    text = re.sub(r"\[[\s.,!?;:-]*\]|\([\s.,!?;:-]*\)", "", text)
    return re.sub(r"(?<=[\[(]) +| +(?=[\])])", "", text)


def clean_text(text: str, gone: Iterable[int], whole: bool = False) -> str:
    """The cue without its nth spoken words, tidied. "" if nothing worth showing is left."""
    gone, parts = set(gone), pieces(text, whole)
    if not gone:
        return text
    count, lost = 0, []
    for p in parts:
        if p.kind == "word":
            if count in gone:
                lost.append(p)
            count += 1
    lost_ids = {id(p) for p in lost}

    # Punctuation moves only within one speaker's words.
    turns: list[list[Piece]] = [[]]
    fresh = True
    for p in parts:
        if p.kind == "line":
            fresh = True
        elif fresh and (p.kind == "label" or p.text.startswith(("-", "\u2013", "\u2014")) and p.kind in ("mark", "word")):
            turns.append([])
            fresh = p.kind != "label"
        elif p.kind not in ("tag", "space"):
            fresh = False
        if p.kind == "word":
            turns[-1].append(p)
    for turn in turns:
        i = 0
        while i < len(turn):
            if id(turn[i]) not in lost_ids:
                i += 1
                continue
            j = i
            while j < len(turn) and id(turn[j]) in lost_ids:
                j += 1
            _mend(turn[i - 1] if i else None, turn[i:j], turn[j] if j < len(turn) else None)
            i = j

    lines, line = [], []
    for p in [*parts, Piece("line", "\n")]:
        if p.kind != "line":
            line.append(p)
            continue
        had = any(id(q) in lost_ids for q in line)
        # A tag inside a lost word stays: its other half may be elsewhere.
        left = [Piece("tag", "".join(_TAG.findall(q.text))) if id(q) in lost_ids else q for q in line]
        if had and not any(q.kind == "word" for q in left):
            # Nothing said here any more. Keep a sound description, and any tag that spans lines.
            left = [q for q in left if q.kind in ("sound", "tag")]
        lines.append((had, "".join(q.text for q in left)))
        line = []
    out = []
    for had, body in lines:
        if had:
            body = _tidy_brackets(_no_empty_tags(body))
            body = re.sub(r"([\u2014\u2013-])(\s+[\u2014\u2013-])+(?=\s|\w|$)", r"\1", body)
            body = re.sub(r"[ \t]{2,}", " ", body)
            body = re.sub(r"\s+(?=(?:</[^<>]+>)*[.,!?;:](?:\s|$))", "", body)  # a mark left on its own
            body = re.sub(r"(<[^/<>]+>) +", r"\1", body)
            body = re.sub(r"\s+(</[^<>]+>)", r"\1", body).strip()
        if body or not had:
            out.append(body)
    result = _no_empty_tags("\n".join(out))
    result = "\n".join(s for s in (re.sub(r" {2,}", " ", r).strip() for r in result.split("\n")) if s)
    bare = _TAG.sub("", result)
    return result if re.search(r"\w", bare) else ""


def scrub(text: str, matcher: Matcher, allowed: list[str]) -> str:
    """The last guard: takes out any listed word still in a cue, wherever it is (a sound description, a name label),
    except the ones deliberately kept."""
    left = [normalise(w) or w for w in allowed]
    hits = []
    # Without the tags, but knowing where each letter came from: a tag inside a word must not hide it.
    bare, at, end = "", [], 0
    for t in [*_TAG.finditer(text), None]:
        stop = t.start() if t else len(text)
        bare += text[end:stop]
        at += range(end, stop)
        if t:
            if not (re.search(r"\w$", text[:stop]) and re.match(r"\w", text[t.end():])):
                bare += " "
                at.append(stop)
            end = t.end()
    words = [(m.group(), at[m.start()], at[m.end() - 1] + 1) for m in re.finditer(r"[^\s\[\]()<>\u266a]+", bare)]
    # Of a phrase with a listed word in it only that word: where sentences end was decided with the whole transcript.
    for h in matcher.find([w for w, *_ in words], breaks=None):
        chunk = [normalise(w) or w for w, *_ in words[h.first:h.last + 1]]
        if all(w in left for w in chunk):
            for w in chunk:
                left.remove(w)
        else:
            hits.append((words[h.first][1], words[h.last][2]))
    for a, b in reversed(hits):
        text = text[:a] + "".join(_TAG.findall(text[a:b])) + text[b:]
    if hits:
        text = _tidy_brackets(re.sub(r"[ \t]{2,}", " ", _no_empty_tags(text)))
        text = "\n".join(s for s in (r.strip() for r in text.split("\n")) if s)
        text = text if re.search(r"\w", _TAG.sub("", text)) else ""
    return text


def cues_from_speech(tokens: Sequence[Token]) -> tuple[list[Cue], list[list[Token]]]:
    """Readable cues for a title without text subtitles, and the tokens in each."""
    groups: list[list[Token]] = []
    for t in tokens:
        last = groups[-1] if groups else None
        if (last is None or t.start - last[-1].end > 0.8 or t.end - last[0].start > 6.0
                or sum(len(x.text) + 1 for x in last) + len(t.text) > 80
                or _ends_sentence(last[-1].text) and sum(len(x.text) for x in last) > 30):
            groups.append([])
        groups[-1].append(t)
    cues = []
    for i, g in enumerate(groups):
        after = groups[i + 1][0].start if i + 1 < len(groups) else float("inf")
        cues.append(Cue(i, g[0].start, min(max(g[-1].end + 0.3, g[0].start + 1.0), max(after, g[-1].end)),
                        " ".join(t.text for t in g)))
    return cues, groups


def _wrap(text: str, width: int = 42) -> str:
    if len(text) <= width or "\n" in text:
        return text
    spaces = [m.start() for m in re.finditer(" ", text)]
    if not spaces:
        return text
    middle = min(spaces, key=lambda i: abs(i - len(text) / 2))
    return text[:middle] + "\n" + text[middle + 1:]


def clean_cues(cues: Sequence[Cue], tokens: Sequence[Token], removed: set[int], kept: set[int],
               matcher: Matcher, scrubbed: list[Cue] | None = None) -> list[tuple[float, float, str]]:
    """Cues with the same words gone as in the sound. `removed` and `kept` are token indexes. `scrubbed` collects the
    cues that also lost a listed word no record accounts for: the sound still has that one.
    Raises if a listed word that wasn't kept is still there."""
    generated = not cues
    if generated:
        cues, groups = cues_from_speech(tokens)
    else:
        groups = [[] for _ in cues]
        for t in tokens:
            if t.cue is not None:
                groups[t.cue].append(t)
    out = []
    for cue, group in zip(cues, groups):
        # A made-up cue is its tokens joined by spaces, so it can't be split differently from them.
        texts = [t.text for t in group]
        whole = not generated and spoken(cue.text) != texts
        if whole and spoken(cue.text, True) != texts:
            raise ValueError(f"cue {cue.i} doesn't match its words")
        gone = [n for n, t in enumerate(group) if t.i in removed]
        if generated:
            text = clean_text(" ".join(texts), _renumber(texts, gone))
        else:
            text = clean_text(cue.text, gone, whole)
        allowed = [t.text for t in group if t.i in kept]
        before, text = text, scrub(text, matcher, allowed)
        if text != before and scrubbed is not None:
            scrubbed.append(cue)
        if generated:
            text = _wrap(text)
        if scrub(text, matcher, allowed) != text:
            raise ValueError(f"a listed word is still in cue {cue.i}")
        if text:
            out.append((cue.start, cue.end, text))
    return out


def _renumber(texts: list[str], gone: list[int]) -> list[int]:
    """Token numbers to spoken-word numbers, for recognised words that split in two ("well...what")."""
    out, at = [], 0
    for n, t in enumerate(texts):
        size = len(spoken(t))
        if n in gone:
            out += range(at, at + size)
        at += size
    return out


def to_srt(cues: Iterable[tuple[float, float, str]]) -> str:
    def stamp(s: float) -> str:
        ms = round(s * 1000)
        return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"
    return "".join(f"{i}\n{stamp(a)} --> {stamp(b)}\n{text}\n\n" for i, (a, b, text) in enumerate(cues, 1))
