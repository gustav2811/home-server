"""Puts the real parts together, from the `models` part of the config."""
from __future__ import annotations

import os
from pathlib import Path

from contract.config import WordList
from contract.interfaces import Judge, Recogniser, Separator
from contract.record import Store

from .judge import ClaudeJudge
from .recognise import FasterWhisper, Vosk
from .remove import VOC_FT_SHA256, MdxSeparator
from .run import CleanPipeline

ENGINES = {"faster-whisper": lambda path, threads: FasterWhisper(path, threads), "vosk": lambda path, _: Vosk(path)}


def model_folder(config: dict, given: str | Path | None = None) -> Path:
    """--models, then CLEAN_AUDIO_MODELS, then the config."""
    return Path(given or os.environ.get("CLEAN_AUDIO_MODELS") or config["models"]["folder"])


def make_recogniser(which: str, config: dict, folder: str | Path | None = None) -> Recogniser:
    entry = config["models"][which]
    if entry["engine"] not in ENGINES:
        raise ValueError(f"unknown speech engine {entry['engine']!r}")
    return ENGINES[entry["engine"]](model_folder(config, folder) / entry["model"], config["models"]["threads"])


def make_separator(config: dict, folder: str | Path | None = None) -> Separator:
    entry = config["models"]["separator"]
    return MdxSeparator(model_folder(config, folder) / entry["model"], entry["sha256"] or VOC_FT_SHA256,
                        config["models"]["threads"])


def make_pipeline(config: dict, words: WordList | None = None, folder: str | Path | None = None,
                  judge: Judge | None = None, store: Store | None = None) -> CleanPipeline:
    return CleanPipeline(config, words or WordList.load(config["words_file"]),
                         make_recogniser("recogniser", config, folder), make_recogniser("checker", config, folder),
                         judge or ClaudeJudge(config), make_separator(config, folder), store)
