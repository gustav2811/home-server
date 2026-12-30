"""One title through find, judge, remove and check. Reads the source file and writes only to the work folder."""
from __future__ import annotations

import time
import wave
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from pathlib import Path

from contract.config import Version, WordList, digest, normalise
from contract.interfaces import JUDGE_AWAY, Judge, JudgeUnavailable, PipelineResult, Recogniser, Separator
from contract.record import (BOTH, FAILED, HELD, KEEP, NOTHING, PROCESSING, REMOVE, SELF_CHECK, Cue, Fingerprint, Store,
                             TitleRecord, Token, Transcript, WordRecord)

from . import audio, cut, find, judge as judging, subtitles
from .audio import Wav
from .remove import RememberLast, method_for, wider
from .words import Hit, Matcher, apart, fold

LOGIC = 4                           # raise when the code's own behaviour changes what gets removed
NEAR = 5.0                          # seconds around a redone cut that the checker hears again
WIDER = 0.1                         # how much a cut grows on each side when a word is still heard
DEAF = 0.2                          # a recogniser with less than this share of the words others found heard nothing


@dataclass
class _Heard:
    """A listed word the checker heard in the clean track."""
    category: str
    text: str
    start: float
    end: float
    confidence: float
    tokens: list[int]               # the transcript words it stands for
    of: str | None                  # the removal it is a remainder of
    missed: bool                    # that removal cut the wrong moment
    place: tuple[float, float]      # where that whole cut should be, if so
    outvoted: bool                  # subtitles and first recogniser agree on something else there
    outside: bool = False           # it can be heard without the centre channel


def _now() -> datetime:
    return datetime.now(timezone.utc)


class CleanPipeline:
    """The Pipeline of contract/interfaces.py. Everything that can be swapped is passed in."""

    def __init__(self, config: dict, words: WordList, recogniser: Recogniser, checker: Recogniser, judge: Judge,
                 separator: Separator | None, store: Store | None = None, level: str = "launch",
                 clock: Callable[[], datetime] = _now):
        if recogniser.name == checker.name:
            raise ValueError("the checker must be a different recogniser")
        self.config, self.words, self.level, self.clock = config, words, level, clock
        self.recogniser, self.checker, self.judge, self.store = recogniser, checker, judge, store
        self.separator = RememberLast(separator) if separator else None
        self.matcher = Matcher(words, config["levels"][level]["groups"])

    @property
    def version(self) -> Version:
        c = self.config
        settings = {"logic": LOGIC, "audio": c["audio"], "check": c["check"], "songs": c["songs_as_speech"],
                    "groups": c["levels"][self.level]["groups"], "separator": getattr(self.separator, "name", None),
                    "judge": {k: v for k, v in c["judge"].items() if k not in ("claude", "model")}}
        return Version(words=digest(self.words.groups), recogniser=self.recogniser.name, checker=self.checker.name,
                       judge_model=self.judge.model, judge_prompt=self.judge.prompt_hash, settings=digest(settings))

    # ---------- the title ----------

    def process(self, source: Path, title: str, kind: str, workdir: Path, burned_in: bool = False) -> PipelineResult:
        """`burned_in`: the caller knows that the picture has subtitles in it. Software can't tell reliably, so without
        this nothing notices them."""
        timings: dict[str, float] = {}
        source, workdir = Path(source), Path(workdir)
        workdir.mkdir(parents=True, exist_ok=True)
        info = audio.probe(source)
        stream = audio.choose_audio(info.audio)
        before = self.store.load(title) if self.store else None
        record = TitleRecord(title=title, kind=kind, status=PROCESSING, version=self.version.id,
                             source=Fingerprint.of(source, full=True))
        same = before is not None and before.source.sampled == record.source.sampled
        listening = self._timed(timings, "decode", audio.listening_wav, source, stream, workdir / "source.wav")
        wav = Wav(listening)
        record.duration = round(max(info.duration, wav.samples / audio.LISTEN_RATE), 3)
        details: dict = {"timings": timings, "audio_stream": stream.index, "languages": sorted(info.languages)}
        transcript = self._timed(timings, "listen", self._transcript, source, record, info, stream, listening, details)
        result = PipelineResult(record, transcript, details=details)
        if missing := getattr(self.checker, "missing", None):
            details["checker_cannot_hear"] = missing(self.matcher.vocabulary())

        if burned_in and self.config["hold"]["burned_in_subtitles"]:
            return self._hold(result, "burned-in subtitles")
        if self.config["hold"]["foreign_dialogue"] and (why := self._foreign(stream, transcript, details)):
            return self._hold(result, f"dialogue mainly in another language: {why}")
        fewest = self.config["hold"]["min_words_per_minute"]
        if why := _too_quiet(transcript, fewest):
            return self._hold(result, why)

        try:
            record.words = self._timed(timings, "judge", judging.decide, transcript, self.words, self.judge,
                                       self.config, self.level)
        except JudgeUnavailable as exc:
            since = self.clock()
            if same and before.status == HELD and (before.hold_reason or "").startswith(JUDGE_AWAY):
                since = datetime.fromisoformat(before.hold_reason.removeprefix(JUDGE_AWAY))
            details["judge_error"] = str(exc)
            if self.clock() - since < timedelta(hours=self.config["judge"]["fallback_after_hours"]):
                return self._hold(result, JUDGE_AWAY + since.isoformat(timespec="seconds"))
            record.words = judging.remove_all(transcript, self.words, self.config, self.level)
            record.needs_rejudge = True

        judging.match_subtitles(transcript, record.words, self.words, self.config, self.level)

        # Even with nothing removed, a viewer needs the track if their player could land on another one: a foreign
        # track, or a default that isn't the one checked here.
        details["needed_anyway"] = len(info.languages) > 1 or audio.plays_by_default(info.audio) != stream
        method = method_for(self.config, stream.layout, stream.channels, self.separator)
        cutter = cut.Cutter(source, stream, record.duration, transcript.tokens, method, self.config, workdir, wav,
                            self.checker, wider(method, stream.layout, stream.channels, self.separator))
        patches: list = []
        edits: list[dict] = []
        mixes = audio.listening_mixes(stream)
        sounds = {audio.MAIN: listening}    # what to check, and below which part of it is new
        changed: list[tuple[float, float]] | None = None
        rounds = self.config["check"]["max_rounds"]
        breaks = find.breaks(transcript.tokens, transcript.cues)
        for attempt in range(rounds + 1):
            lines, cues_changed, extra = self._subtitles(transcript, record.words)
            wanted = details["needed_anyway"] or cues_changed or any(w.decision == REMOVE for w in record.words)
            if wanted:
                patches, edits = self._timed(timings, "remove", cutter.update, record.words)
                clean = self._timed(timings, "encode", audio.encode, audio.patched(source, stream, patches), stream,
                                    workdir / "clean.m4a", audio.bitrate(self.config, stream.channels),
                                    self.config["audio"]["codec"])
                result.clean_audio = clean
                track, sounds = audio.probe(clean).audio[0], {}
                now = clean
            else:
                track, now = stream, source
            for mix in mixes:
                if mix not in sounds:
                    name = "clean.wav" if mix == audio.MAIN else f"clean-{mix}.wav"
                    sounds[mix] = audio.listening_wav(now, track, workdir / name, mix)
            heard, all_heard, spared = self._timed(timings, "check", self._listed_words, sounds, changed,
                                                   record.words, transcript.tokens, breaks)
            result.heard = self._heard(result, all_heard, changed)
            if attempt == 0 and (why := _too_quiet(transcript, fewest, len(all_heard))):
                result.clean_audio = None
                return self._hold(result, why)
            details.setdefault("checks", []).append(
                [{"text": h.text, "start": round(h.start, 2), "end": round(h.end, 2), "outvoted": h.outvoted,
                  "outside": h.outside} for h in heard])
            todo = [h for h in heard if not h.outvoted]
            if not todo:
                break
            if attempt == rounds:
                record.status = FAILED
                record.error = f"still heard after {rounds} more tries, at " + ", ".join(
                    f"{h.start:.1f} s" for h in todo[:10])
                record.failures = 1 + (before.failures if same else 0)
                result.clean_audio = None
                return self._finish(result, edits)
            changed = self._redo(todo, record.words, cutter, spared, last=attempt == rounds - 1)
            more = judging.match_subtitles(transcript, record.words, self.words, self.config, self.level)
            if changed is not None:
                changed = _joined([*changed, *((max(0.0, w.cut_start - NEAR), w.cut_end + NEAR) for w in more)])

        if not record.source.matches(source):
            raise RuntimeError("the source file changed while it was being processed")
        if extra:
            result.clean_audio = None
            return self._hold(result, "the subtitles would lose a listed word that is still in the sound, at " +
                              ", ".join(f"{c.start:.1f} s" for c in extra[:10]))
        removed = [w for w in record.words if w.decision == REMOVE]
        if not wanted:
            record.status = NOTHING
            return self._finish(result, edits)
        if lines:
            result.clean_subtitles = workdir / "clean.srt"
            result.clean_subtitles.write_text(subtitles.to_srt(lines), encoding="utf-8")
        rate = len(patches) / max(record.duration / 60, 1 / 60)
        details["guessed_times"] = [w.id for w in removed if w.id in cutter.guessed]
        details["gaps_per_minute"] = round(rate, 2)
        if rate > self.config["warning"]["very_sweary_per_minute"]:
            record.very_sweary = True
            result.audio_title = self.config["warning"]["text"].format(
                rate=f"{rate:.1f}".removesuffix(".0") if rate < 3 else round(rate))
        return self._finish(result, edits)

    def _subtitles(self, transcript: Transcript, words: Sequence[WordRecord]
                   ) -> tuple[list[tuple[float, float, str]], bool, list[Cue]]:
        """The clean subtitles, whether they differ from the ones the file has, and the cues that lost a listed word
        without a record for it. In songs that is meant, if the owner doesn't count those as speech."""
        gone = {i for w in words if w.decision == REMOVE for i in w.cut_tokens}
        kept = {i for w in words if w.decision == KEEP for i in w.tokens} - gone
        extra: list[Cue] = []
        lines = subtitles.clean_cues(transcript.cues, transcript.tokens, gone, kept, self.matcher, extra)
        cues = transcript.cues
        if not self.config["songs_as_speech"]:
            songs = find.sung(cues)
            extra = [c for c in extra if c.i not in songs]
        return lines, bool(cues) and lines != [(c.start, c.end, c.text) for c in cues], extra

    def _heard(self, result: PipelineResult, new: list[Token], around: list[tuple[float, float]] | None) -> Transcript:
        """What the checker heard in the finished track. After a redo, only the parts it heard again are new."""
        if around is not None:
            def again(t: Token) -> bool:  # the words at the very edge of an excerpt may be cut in two
                return any((a and a + 1) <= (t.start + t.end) / 2 < b - 1 for a, b in around)
            new = [t for t in result.heard.tokens if not again(t)] + [t for t in new if again(t)]
        tokens = [replace(t, i=i) for i, t in enumerate(sorted(new, key=lambda t: t.start))]
        r = result.record
        return Transcript(r.title, r.kind, r.source, r.duration, "eng", self.checker.name, tokens)

    @staticmethod
    def _timed(timings: dict[str, float], name: str, work: Callable, *args):
        began = time.monotonic()
        try:
            return work(*args)
        finally:
            timings[name] = round(timings.get(name, 0.0) + time.monotonic() - began, 2)

    @staticmethod
    def _finish(result: PipelineResult, edits: list[dict]) -> PipelineResult:
        result.details["edits"] = edits
        result.record.validate() if result.record.status != NOTHING else None  # job.py adds its output fingerprint
        return result

    def _hold(self, result: PipelineResult, reason: str) -> PipelineResult:
        result.record.status, result.record.hold_reason = HELD, reason
        return result

    # ---------- listening ----------

    def _transcript(self, source: Path, record: TitleRecord, info: audio.Probe, stream: audio.AudioStream,
                    listening: Path, details: dict) -> Transcript:
        """What was heard in this exact file is used again: listening is by far the slowest step. The subtitles are
        read every time, because Bazarr may have found some, or better ones, since."""
        cues, name = subtitles.load(source, info.subtitles) or ([], None)
        details["subtitles"] = name
        old = self.store.load_transcript(record.title) if self.store else None
        if old and old.source.sampled == record.source.sampled and old.recogniser == self.recogniser.name:
            details["transcript"], language = "saved", old.language
            if old.cues == cues and all(
                    [t.text for t in old.tokens if t.cue == c.i] == subtitles.listed_words(c.text, self.matcher)
                    for c in cues):
                details["heard_language"] = language
                return old
            spoken = find.heard_in(old.tokens)
        else:
            # Only an untagged track is worth a guess, and only a multilingual model can make one.
            spoken = self.recogniser.listen(listening, "en" if stream.english else None)
            language = stream.language if stream.language != "und" else getattr(self.recogniser, "language", None)
            close = getattr(self.recogniser, "close", None)
            if close:               # it is the biggest thing in memory, and the voice model is next
                close()
        details["heard_language"] = language
        tokens, match = find.merge(cues, spoken, self.matcher)
        if cues and match["subtitle_words"] >= 40 and match["heard_words"] >= 40 and match["agree"] < 0.25:
            # Another film, a commentary, or another language. Worse than none.
            details["subtitles_ignored"] = f"{name}: only {match['agree']:.0%} of the words match the speech"
            cues, details["subtitles"] = [], None
            tokens, _ = find.merge([], spoken)
        details["match"] = match
        return Transcript(title=record.title, kind=record.kind, source=record.source, duration=record.duration,
                          language=language, recogniser=self.recogniser.name, tokens=tokens, cues=cues)

    def _foreign(self, stream: audio.AudioStream, transcript: Transcript, details: dict) -> str | None:
        """Why this looks like another language, or None. The label is reliable when there is one. For an untagged or
        mislabelled track it is a rough test: English speech is about half common words."""
        if not stream.english and stream.language != "und":
            return f"the audio is labelled {stream.language}"
        if not stream.english and details["heard_language"] not in (None, "und", *audio.ENGLISH):
            return f"it sounds like {details['heard_language']}"
        words = find.heard_in(transcript.tokens)
        share = details["common_words"] = round(find.understood(words), 3)
        if len(words) >= 60 and share < 0.15:
            return f"only {share:.0%} of the words heard are common English ones"
        return None

    # ---------- checking ----------

    def _listed_words(self, sounds: dict[str, Path], around: list[tuple[float, float]] | None,
                      words: Sequence[WordRecord], tokens: Sequence[Token], breaks: set[int]
                      ) -> tuple[list[_Heard], list[Token], list[Token]]:
        """What the second recogniser still hears in any of the mixes, over the whole track, or near the given spots
        when only those changed. Also everything it heard in the main mix, and the kept words it heard."""
        out: list[_Heard] = []
        spared: list[Token] = []    # kept words heard where they should be
        everything: list[Token] = []
        for mix, wav in sounds.items():
            if around is None:
                heard = self.checker.listen(wav, "en")
            else:
                heard = []
                for a, b in around:
                    piece = _excerpt(Wav(wav), a, b, wav.with_name("near.wav"))
                    heard += [Token(0, t.text, t.start + a, t.end + a, t.source, t.confidence)
                              for t in self.checker.listen(piece, "en")]
            if mix == audio.MAIN:
                everything = heard
            for h in self._hits(heard, words, tokens, breaks, spared):
                twin = next((o for o in out if o.category == h.category and o.start < h.end and h.start < o.end), None)
                if twin is None:
                    out.append(h)
                (twin or h).outside |= mix == audio.OUTSIDE
        return out, everything, spared

    def _hits(self, heard: Sequence[Token], words: Sequence[WordRecord], tokens: Sequence[Token],
              breaks: set[int], spared: list[Token]) -> list[_Heard]:
        kept = {i for w in words if w.decision == KEEP for i in w.tokens}
        out = []
        for hit, opposite in self._matches(heard, tokens, breaks):

            def is_kept(i: int) -> bool:
                """Only the very word that was kept is spared, not another listed one beside it or in its place."""
                t = heard[i]
                same = self.matcher.same
                return (any(j in kept and (same(t.text, tokens[j].text) or same(t.text, tokens[j].heard or ""))
                            for j in opposite[i])
                        or any(s.start < t.end and t.start < s.end and same(s.text, t.text) for s in spared))
            alone = {i: is_kept(i) for i in range(hit.first, hit.last + 1)}
            spared += [heard[i] for i, yes in alone.items() if yes]
            first = next((i for i, yes in alone.items() if not yes), None)
            if first is None:
                continue
            last = first            # up to the first kept word; anything after that comes up in the next round
            while alone.get(last + 1) is False:
                last += 1
            # The parts of a phrase with a pause in it are cut one by one.
            for a, b in apart([(t.start, t.end) for t in heard[first:last + 1]], judging.REACH):
                out.append(self._hit(hit.category, heard, first + a, first + b, opposite, words, tokens))
        return out

    def _matches(self, heard: Sequence[Token], tokens: Sequence[Token], breaks: set[int]
                 ) -> list[tuple[Hit, dict[int, list[int]]]]:
        """The listed words and phrases, each with what the transcript has there. The checker hears no full stops, so
        where a sentence ends comes from the transcript."""
        texts, times = [t.text for t in heard], [(t.start, t.end) for t in heard]
        out = []
        for hit in self.matcher.find(texts, heard=True, times=times, breaks=()):
            a, b = hit.first, hit.last
            opposite = _opposite(heard, a, b, tokens)
            starts = {i - a for i in range(a + 1, b + 1) if opposite[i - 1] and opposite[i]
                      and breaks & set(range(max(opposite[i - 1]) + 1, min(opposite[i]) + 1))}
            if not starts:
                out.append((hit, opposite))
                continue
            out += [(Hit(h.category, a + h.first, a + h.last), opposite) for h in
                    self.matcher.find(texts[a:b + 1], heard=True, times=times[a:b + 1], breaks=starts)]
        return out

    def _hit(self, category: str, heard: Sequence[Token], first: int, last: int, opposite: dict[int, list[int]],
             words: Sequence[WordRecord], tokens: Sequence[Token]) -> _Heard:
        part = heard[first:last + 1]
        start, end = part[0].start, part[-1].end
        same = sorted({j for i in range(first, last + 1) for j in opposite[i]})
        w, missed, place = self._leftover(start, end, words), False, (start, end)
        if w is None:               # the word is where the cut isn't
            w = next((w for w in words if w.decision == REMOVE and set(same) & set(w.cut_tokens)), None)
            missed = w is not None
        if missed:
            a, b = first, last
            while set(opposite.get(a - 1, ())) & set(w.cut_tokens):
                a -= 1
            while set(opposite.get(b + 1, ())) & set(w.cut_tokens):
                b += 1
            place = heard[a].start, heard[b].end
        return _Heard(category, " ".join(t.text for t in part), start, end,
                      min((t.confidence for t in part if t.confidence is not None), default=0.5), same,
                      w and w.id, missed, place,
                      self.config["check"]["outvote_checker"] and w is None and bool(same)
                      and all(tokens[i].source == BOTH for i in same))

    @staticmethod
    def _leftover(start: float, end: float, words: Sequence[WordRecord]) -> WordRecord | None:
        """The removal this is a remainder of."""
        def shared(w: WordRecord) -> float:
            return min(end, w.cut_end + 0.05) - max(start, w.cut_start - 0.05)
        removed = [w for w in words if w.decision == REMOVE]
        best = max(removed, key=shared, default=None)
        return best if best is not None and shared(best) >= 0.3 * (end - start) else None

    def _redo(self, heard: Sequence[_Heard], words: list[WordRecord], cutter: cut.Cutter, spared: Sequence[Token],
              last: bool) -> list[tuple[float, float]] | None:
        """Widens and strengthens cuts that left something, moves the ones in the wrong place, and adds the ones that
        were missed. Returns where to listen again; None is everywhere."""
        spots = []
        for h in heard:
            w = next((w for w in words if w.id == h.of), None)
            if w is not None and h.missed:
                margins = self.config["audio"]
                w.start, w.end = round(h.start, 3), round(h.end, 3)
                w.cut_start = round(max(0.0, h.place[0] - margins["margin_before"]), 3)
                w.cut_end = round(h.place[1] + margins["margin_after"], 3)
                cutter.known[w.id] = h.place
                cutter.settled.discard(w.id)
                cutter.narrow.pop(w.id, None)
            elif w is not None:
                a, b = cutter.narrow.setdefault(w.id, (w.cut_start, w.cut_end))
                # Silence takes the words beside it as well, so it gets the first cut and no more than what was heard.
                a, b = (a, b) if last else (w.cut_start - WIDER, w.cut_end + WIDER)
                w.cut_start, w.cut_end = round(max(0.0, min(a, h.start)), 4), round(max(b, h.end), 4)
                for s in spared:    # but not into a word that was kept
                    if s.start > h.start:
                        w.cut_end = min(w.cut_end, max(h.end, round(s.start, 4)))
                    else:
                        w.cut_start = max(w.cut_start, min(h.start, round(s.end, 4)))
                w.start, w.end = max(w.start, w.cut_start), min(w.end, w.cut_end)
                cutter.settled.add(w.id)
            else:
                taken = {i for x in words for i in x.tokens}
                mine = [i for i in h.tokens if i not in taken]
                run = [i for i in mine if i - mine[0] == mine.index(i)]
                margins = self.config["audio"]
                w = WordRecord(
                    id=f"w{len(words)}", start=round(h.start, 3), end=round(h.end, 3), category=h.category,
                    source=SELF_CHECK, text=h.text, decision=REMOVE, reason="Heard in the clean track by the checker",
                    tokens=run, cut_tokens=list(run), cut_start=round(max(0.0, h.start - margins["margin_before"]), 3),
                    cut_end=round(h.end + margins["margin_after"], 3), confidence=h.confidence,
                    decided_by=SELF_CHECK)
                words.append(w)
                cutter.known[w.id] = (h.start, h.end)
            # A cut in the right place that left something separates twice. The last try leaves nothing to hear: a gap
            # is better than the word.
            cutter.strength[w.id] = 2 if last else int(h.of is not None and not h.missed)
            spots.append((max(0.0, w.cut_start - NEAR), w.cut_end + NEAR))
        if any(h.outside for h in heard) and cutter.wide and not cutter.everywhere:
            cutter.everywhere = True  # what bleeds here may bleed anywhere, so every cut is made again
            return None
        return _joined(spots)


def _joined(spots: Sequence[tuple[float, float]]) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for a, b in sorted(spots):
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(b, out[-1][1]))
        else:
            out.append((a, b))
    return out


def _excerpt(wav: Wav, a: float, b: float, out: Path) -> Path:
    rate = audio.LISTEN_RATE
    with wave.open(str(out), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((wav.read(int(a * rate), int(b * rate)) * 32768).astype("<i2").tobytes())
    return out


def _opposite(heard: Sequence[Token], first: int, last: int, tokens: Sequence[Token]) -> dict[int, list[int]]:
    """The transcript words that each of the checker's words around first..last stands for. By comparing the words
    around them: the first recogniser's times are too loose to go by."""
    shift = max(0, first - 8)
    near = heard[shift:last + 9]
    mine = [t for t in tokens if near[0].start - 1 < t.end and t.start < near[-1].end + 1]
    out: dict[int, list[int]] = {i + shift: [] for i in range(len(near))}
    for _, a1, a2, b1, b2 in SequenceMatcher(None, [normalise(fold(t.text)) for t in near],
                                             [normalise(fold(t.heard or t.text)) for t in mine],
                                             autojunk=False).get_opcodes():
        if a1 == a2:
            continue
        for n, t in enumerate(mine[b1:b2]):
            if a2 - a1 == b2 - b1:
                i = a1 + n
            else:                   # share the block out by time
                middle = (t.start + t.end) / 2
                i = min(range(a1, a2), key=lambda i: abs((near[i].start + near[i].end) / 2 - middle))
            out[i + shift].append(t.i)
    return out


def _too_quiet(transcript: Transcript, fewest: float, checked: int | None = None) -> str | None:
    """Why so few words can't be right, or None. "Nothing to remove" is only true if somebody could hear."""
    counts = {"the subtitles": sum(t.cue is not None for t in transcript.tokens),
              "the first recogniser": len(find.heard_in(transcript.tokens))}
    if checked is not None:
        counts["the checker"] = checked
    most = max(counts.values())
    if most < fewest * transcript.duration / 60:
        return f"only {most} words found in {transcript.duration / 60:.1f} minutes"
    for name, n in counts.items():
        if name != "the subtitles" and (n == 0 or most >= 20 and n < DEAF * most):
            return f"{name} heard only {n} of about {most} words"
    return None
