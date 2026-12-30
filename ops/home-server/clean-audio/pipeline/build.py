"""Puts the real parts together. The model names are here because the shared config has no place for them yet."""
from __future__ import annotations

import os
from pathlib import Path

from contract.config import WordList
from contract.interfaces import Judge, Recogniser, Separator
from contract.record import Store

from .audio import ModelMissing
from .judge import ClaudeJudge
from .recognise import FasterWhisper, Vosk
from .remove import VOC_FT_SHA256, MdxSeparator
from .run import CleanPipeline

# Starting points, not choices: M1 measures speed and accuracy on the server and picks. Folders inside the model folder.
MODELS = {
    "recogniser": {"engine": "faster-whisper", "model": "whisper-base.en"},
    "checker": {"engine": "vosk", "model": "vosk/vosk-model-small-en-us-0.15"},
    "separator": {"model": "voc_ft.onnx", "sha256": VOC_FT_SHA256},
    "threads": 4,
}
ENGINES = {"faster-whisper": lambda path, threads: FasterWhisper(path, threads), "vosk": lambda path, _: Vosk(path)}


def model_folder(given: str | Path | None = None) -> Path:
    folder = given or os.environ.get("CLEAN_AUDIO_MODELS")
    if not folder:
        raise ModelMissing("say where the models are, with --models or CLEAN_AUDIO_MODELS")
    return Path(folder)


def make_recogniser(which: str, folder: Path, models: dict = MODELS) -> Recogniser:
    entry = models[which]
    return ENGINES[entry["engine"]](folder / entry["model"], models["threads"])


def make_separator(folder: Path, models: dict = MODELS) -> Separator:
    entry = models["separator"]
    return MdxSeparator(folder / entry["model"], entry["sha256"], models["threads"])


def make_pipeline(config: dict, words: WordList | None = None, folder: str | Path | None = None,
                  judge: Judge | None = None, store: Store | None = None, models: dict = MODELS) -> CleanPipeline:
    folder = model_folder(folder)
    return CleanPipeline(config, words or WordList.load(config["words_file"]),
                         make_recogniser("recogniser", folder, models), make_recogniser("checker", folder, models),
                         judge or ClaudeJudge(config), make_separator(folder, models), store)
