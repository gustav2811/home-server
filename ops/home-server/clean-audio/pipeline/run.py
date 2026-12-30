"""One title through find, judge, remove and check. Reads the source file and writes only to the work folder."""
from __future__ import annotations

import time
import wave
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from pathlib import Path

from contract.config import Version, WordList, digest, normalise
from contract.interfaces import Judge, JudgeUnavailable, PipelineResult, Recogniser, Separator
from contract.record import (BOTH, FAILED, HELD, KEEP, NOTHING, PROCESSING, REMOVE, SELF_CHECK, Fingerprint, Store,
                             TitleRecord, Token, Transcript, WordRecord)

from . import audio, cut, find, judge as judging, subtitles
from .audio import Wav
from .remove import RememberLast, method_for
from .words import Matcher

LOGIC = 1                           # raise when the code's own behaviour changes what gets removed
WAITING = "judge unavailable since "
NEAR = 5.0                          # seconds around a redone cut that the checker hears again
WIDER = 0.1                         # how much a cut grows on each side when a word is still heard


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
    outvoted: bool                  # subtitles and first recogniser agree on something else there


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
        transcript, spoken = self._timed(timings, "listen", self._transcript, source, record, info, stream, listening,
                                         details)
        result = PipelineResult(record, transcript, details=details)

        if burned_in and self.config["hold"]["burned_in_subtitles"]:
            return self._hold(result, "burned-in subtitles")
        if self.config["hold"]["foreign_dialogue"] and (why := self._foreign(stream, spoken, transcript, details)):
            return self._hold(result, f"dialogue mainly in another language: {why}")

        try:
            record.words = self._timed(timings, "judge", judging.decide, transcript, self.words, self.judge,
                                       self.config, self.level)
        except JudgeUnavailable as exc:
            since = self.clock()
            if same and before.status == HELD and (before.hold_reason or "").startswith(WAITING):
                since = datetime.fromisoformat(before.hold_reason.removeprefix(WAITING))
            details["judge_error"] = str(exc)
            if self.clock() - since < timedelta(hours=self.config["judge"]["fallback_after_hours"]):
                return self._hold(result, WAITING + since.isoformat(timespec="seconds"))
            record.words = judging.remove_all(transcript, self.words, self.config, self.level)
            record.needs_rejudge = True

        several = len(info.languages) > 1
        method = method_for(self.config, stream.layout, stream.channels, self.separator)
        cutter = cut.Cutter(source, stream, record.duration, transcript.tokens, method, self.config, workdir, wav,
                            self.checker)
        patches: list = []
        edits: list[dict] = []
        checked, changed = listening, None  # the sound to check, and which part of it is new
        rounds = self.config["check"]["max_rounds"]
        for attempt in range(rounds + 1):
            if any(w.decision == REMOVE for w in record.words) or several:
                patches, edits = self._timed(timings, "remove", cutter.update, record.words)
                clean = self._timed(timings, "encode", audio.encode, audio.patched(source, stream, patches), stream,
                                    workdir / "clean.m4a", audio.bitrate(self.config, stream.channels),
                                    self.config["audio"]["codec"])
                result.clean_audio = clean
                checked = audio.listening_wav(clean, audio.probe(clean).audio[0], workdir / "clean.wav")
            heard = self._timed(timings, "check", self._listed_words, checked, changed, record.words,
                                transcript.tokens)
            details.setdefault("checks", []).append(
                [{"text": h.text, "start": round(h.start, 2), "end": round(h.end, 2), "outvoted": h.outvoted}
                 for h in heard])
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
            changed = self._redo(todo, record.words, cutter, last=attempt == rounds - 1, tokens=transcript.tokens)

        removed = [w for w in record.words if w.decision == REMOVE]
        if not removed and not several:
            record.status = NOTHING
            return self._finish(result, edits)
        gone = {i for w in removed for i in w.cut_tokens}
        kept = {i for w in record.words if w.decision == KEEP for i in w.tokens} - gone
        lines = subtitles.clean_cues(transcript.cues, transcript.tokens, gone, kept, self.matcher)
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
        if not record.source.matches(source):
            raise RuntimeError("the source file changed while it was being processed")
        return self._finish(result, edits)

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
                    listening: Path, details: dict) -> tuple[Transcript, list[Token] | None]:
        """A saved transcript of this exact file is used again: listening is by far the slowest step."""
        old = self.store.load_transcript(record.title) if self.store else None
        if old and old.source.sampled == record.source.sampled and old.recogniser == self.recogniser.name:
            details["transcript"] = "saved"
            return old, None
        # Only an untagged track is worth a guess, and only a multilingual model can make one.
        spoken = self.recogniser.listen(listening, "en" if stream.english else None)
        details["heard_language"] = getattr(self.recogniser, "language", None)
        close = getattr(self.recogniser, "close", None)
        if close:                   # it is the biggest thing in memory, and the voice model is next
            close()
        loaded = subtitles.load(source, info.subtitles)
        cues, name = loaded if loaded else ([], None)
        tokens, match = find.merge(cues, spoken)
        if cues and match["subtitle_words"] >= 40 and match["heard_words"] >= 40 and match["agree"] < 0.25:
            # Another film, a commentary, or another language. Worse than none.
            details["subtitles_ignored"] = f"{name}: only {match['agree']:.0%} of the words match the speech"
            cues, name = [], None
            tokens, _ = find.merge([], spoken)
        details["subtitles"], details["match"] = name, match
        return Transcript(title=record.title, kind=record.kind, source=record.source, duration=record.duration,
                          language=stream.language, recogniser=self.recogniser.name, tokens=tokens, cues=cues), spoken

    def _foreign(self, stream: audio.AudioStream, spoken: Sequence[Token] | None, transcript: Transcript,
                 details: dict) -> str | None:
        """Why this looks like another language, or None. The label is reliable when there is one. For an untagged or
        mislabelled track it is a rough test: English speech is about half common words."""
        if not stream.english and stream.language != "und":
            return f"the audio is labelled {stream.language}"
        if not stream.english and details.get("heard_language") not in (None, "en"):
            return f"it sounds like {details['heard_language']}"
        words = spoken if spoken is not None else [t for t in transcript.tokens if t.source != "subtitle"]
        share = details["common_words"] = round(find.understood(words), 3)
        if len(words) >= 60 and share < 0.15:
            return f"only {share:.0%} of the words heard are common English ones"
        return None

    # ---------- checking ----------

    def _listed_words(self, wav: Path, around: list[tuple[float, float]] | None, words: Sequence[WordRecord],
                      tokens: Sequence[Token]) -> list[_Heard]:
        """What the second recogniser still hears, over the whole track, or near the given spots when only those
        changed. Words kept on purpose don't count."""
        if around is None:
            heard = self.checker.listen(wav, "en")
        else:
            heard = []
            for a, b in around:
                piece = _excerpt(Wav(wav), a, b, wav.with_name("near.wav"))
                heard += [Token(0, t.text, t.start + a, t.end + a, t.source, t.confidence)
                          for t in self.checker.listen(piece, "en")]
        out = []
        for hit in self.matcher.find([t.text for t in heard], heard=True):
            part = heard[hit.first:hit.last + 1]
            start, end = part[0].start, part[-1].end
            if any(w.decision == KEEP and w.start - 0.3 < end and start < w.end + 0.3 for w in words):
                continue
            same = _opposite(heard, hit.first, hit.last, tokens)
            w, missed = self._leftover(start, end, words), False
            if w is None:           # the word is where the cut isn't
                w = next((w for w in words if w.decision == REMOVE and set(same) & set(w.cut_tokens)), None)
                missed = w is not None
            out.append(_Heard(hit.category, " ".join(t.text for t in part), start, end,
                              min((t.confidence for t in part if t.confidence is not None), default=0.5), same,
                              w and w.id, missed,
                              w is None and bool(same) and all(tokens[i].source == BOTH for i in same)))
        return out

    @staticmethod
    def _leftover(start: float, end: float, words: Sequence[WordRecord]) -> WordRecord | None:
        """The removal this is a remainder of."""
        def shared(w: WordRecord) -> float:
            return min(end, w.cut_end + 0.05) - max(start, w.cut_start - 0.05)
        removed = [w for w in words if w.decision == REMOVE]
        best = max(removed, key=shared, default=None)
        return best if best is not None and shared(best) >= 0.3 * (end - start) else None

    def _redo(self, heard: Sequence[_Heard], words: list[WordRecord], cutter: cut.Cutter, last: bool,
              tokens: Sequence[Token]) -> list[tuple[float, float]]:
        """Widens and strengthens cuts that left something, and adds the ones that were missed."""
        spots = []
        for h in heard:
            w = next((w for w in words if w.id == h.of), None)
            if w is not None and h.missed and len(w.cut_tokens) == 1:
                margins = self.config["audio"]
                w.start, w.end = round(h.start, 3), round(h.end, 3)
                w.cut_start = round(max(0.0, h.start - margins["margin_before"]), 3)
                w.cut_end = round(h.end + margins["margin_after"], 3)
                cutter.known[w.id] = (h.start, h.end)
                cutter.settled.discard(w.id)
            elif w is not None:
                w.cut_start = round(max(0.0, min(w.cut_start - WIDER, h.start)), 4)
                w.cut_end = round(max(w.cut_end + WIDER, h.end), 4)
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
        spots.sort()
        joined: list[tuple[float, float]] = []
        for a, b in spots:
            if joined and a <= joined[-1][1]:
                joined[-1] = (joined[-1][0], max(b, joined[-1][1]))
            else:
                joined.append((a, b))
        return joined


def _excerpt(wav: Wav, a: float, b: float, out: Path) -> Path:
    rate = audio.LISTEN_RATE
    with wave.open(str(out), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((wav.read(int(a * rate), int(b * rate)) * 32768).astype("<i2").tobytes())
    return out


def _opposite(heard: Sequence[Token], first: int, last: int, tokens: Sequence[Token]) -> list[int]:
    """The transcript words that the checker's words first..last stand for. By comparing the words around them:
    the first recogniser's times are too loose to go by."""
    near = heard[max(0, first - 8):last + 9]
    shift = max(0, first - 8)
    mine = [t for t in tokens if near[0].start - 1 < t.end and t.start < near[-1].end + 1]
    out: set[int] = set()
    for op, a1, a2, b1, b2 in SequenceMatcher(None, [normalise(t.text) for t in near],
                                              [normalise(t.heard or t.text) for t in mine],
                                              autojunk=False).get_opcodes():
        here = [i for i in range(a1, a2) if first <= i + shift <= last]
        if not here or b1 == b2:
            continue
        if a2 - a1 == b2 - b1:
            out |= {mine[b1 + i - a1].i for i in here}
        else:                       # share the block out by time
            for t in mine[b1:b2]:
                middle = (t.start + t.end) / 2
                if min(range(a1, a2), key=lambda i: abs((near[i].start + near[i].end) / 2 - middle)) in here:
                    out.add(t.i)
    return sorted(out)
