"""Speech recognition. Engines are imported only when used and are easy to swap: anything with `name` and `listen`.

faster-whisper listens first. vosk, a different kind of engine with different blind spots, checks the clean track.
vosk also has the better word times, so if a recogniser offers `align`, the pipeline uses it to place the cuts:
whisper's words are often 0.1 to 0.3 s early, more than the margins.
"""
from __future__ import annotations

import gc
import json
import re
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Iterable, Sequence

import numpy as np

from contract.config import normalise
from contract.record import Token

from .audio import LISTEN_RATE, ModelMissing, Wav


def _folder(path: str | Path) -> Path:
    path = Path(path)
    if not path.is_dir():           # never fall back to a silent download
        raise ModelMissing(f"no speech model at {path}")
    return path


class FasterWhisper:
    def __init__(self, model: str | Path, threads: int = 0, beam: int = 5, compute: str = "int8"):
        self.model, self.threads, self.beam, self.compute = Path(model), threads, beam, compute
        self.name = f"faster-whisper:{self.model.name.removeprefix('whisper-')}"
        self.language: str | None = None    # heard in the last file, or None if the model only knows English
        self._engine: Any = None

    def _load(self):
        if self._engine is None:
            from faster_whisper import WhisperModel
            self._engine = WhisperModel(str(_folder(self.model)), device="cpu", compute_type=self.compute,
                                        cpu_threads=self.threads)
        return self._engine

    def listen(self, wav: Path, language: str | None = None) -> list[Token]:
        engine, out = self._load(), []
        multilingual = engine.model.is_multilingual
        votes: dict[str, float] = {}
        for offset, sound in Wav(wav).pieces():
            if not np.any(sound):
                continue
            # A numpy array, because the installed av can't decode for faster-whisper. No conditioning on earlier
            # text, which is what makes whisper repeat itself for minutes. No VAD: it drops shouted words.
            segments, info = engine.transcribe(
                sound, language=language if multilingual else "en", beam_size=self.beam, word_timestamps=True,
                condition_on_previous_text=False)
            if multilingual and language is None:
                votes[info.language] = votes.get(info.language, 0) + info.language_probability * len(sound)
            for segment in segments:
                for w in segment.words or ():
                    text = w.word.strip()
                    if normalise(text):
                        out.append(Token(len(out), text, offset + float(w.start), offset + float(w.end), "asr",
                                         round(float(w.probability), 3)))
        self.language = max(votes, key=votes.get) if votes else None
        return out

    def close(self) -> None:
        self._engine = None
        gc.collect()


class Vosk:
    def __init__(self, model: str | Path):
        self.model = Path(model)
        self.name = f"vosk:{self.model.name.removeprefix('vosk-model-')}"
        self._engine: Any = None

    def _load(self):
        if self._engine is None:
            import vosk
            vosk.SetLogLevel(-1)
            self._engine = vosk.Model(str(_folder(self.model)))
        return self._engine

    def missing(self, words: Iterable[str]) -> list[str]:
        """The words it can never hear, because its fixed vocabulary doesn't have them."""
        model = self._load()
        return sorted(w for w in words if model.vosk_model_find_word(w) < 0)

    @staticmethod
    def _feed(recogniser, sound: np.ndarray, offset: float) -> list[Token]:
        recogniser.SetWords(True)
        data = (np.clip(sound, -1, 1) * 32767).astype("<i2").tobytes()
        found = []
        for i in range(0, len(data), 16000):
            if recogniser.AcceptWaveform(data[i:i + 16000]):
                found += json.loads(recogniser.Result()).get("result", [])
        found += json.loads(recogniser.FinalResult()).get("result", [])
        return [Token(i, w["word"], offset + w["start"], offset + w["end"], "asr", round(w["conf"], 3))
                for i, w in enumerate(found) if w["word"] != "[unk]"]

    def listen(self, wav: Path, language: str | None = None) -> list[Token]:
        import vosk
        out: list[Token] = []
        for offset, sound in Wav(wav).pieces():
            out += self._feed(vosk.KaldiRecognizer(self._load(), LISTEN_RATE), sound, offset)
        for i, t in enumerate(out):
            t.i = i
        return out

    def align(self, sound: np.ndarray, words: Sequence[str]) -> list[tuple[float, float] | None]:
        """Where each of these words is in a short stretch of 16 kHz sound, or None for a word it can't place.
        It is told which words to expect, so this is alignment rather than a guess at what was said."""
        import vosk
        model = self._load()
        plain = [normalise(w) for w in words]
        known = [w if w and model.vosk_model_find_word(w) >= 0 else "[unk]" for w in plain]
        spoken = re.sub(r"(\[unk\] ?)+", "[unk] ", " ".join(known)).strip()
        if not spoken or spoken == "[unk]":
            return [None] * len(words)
        grammar = json.dumps([spoken, "[unk]"])
        found = self._feed(vosk.KaldiRecognizer(model, LISTEN_RATE, grammar), sound, 0.0)
        # Where it disagrees about a word, only that word goes unplaced.
        out: list[tuple[float, float] | None] = [None] * len(words)
        for i, j, size in SequenceMatcher(None, known, [f.text for f in found], autojunk=False).get_matching_blocks():
            for k in range(size):
                out[i + k] = (found[j + k].start, found[j + k].end)
        return out

    def close(self) -> None:
        self._engine = None
        gc.collect()
