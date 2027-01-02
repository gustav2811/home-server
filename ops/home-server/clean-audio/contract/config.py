"""The config file, its defaults, and the list of points the owner must confirm.

`python3 -m contract.config` prints that list with the values in use.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .record import GROUPS, ContractError

DEFAULTS: dict[str, Any] = {
    "library_root": "/srv/home-storage/household",
    "state_dir": "/var/lib/clean-audio",
    "holding_dir": None,             # same drive as the library, outside it; required by files/
    "words_file": "/etc/clean-audio/words.json",
    "levels": {"launch": {"code": "mis", "groups": list(GROUPS)}},
    "audio": {
        "remover": "centre-separate",  # centre-mute, centre-separate or mix-separate; M1 decides
        "stereo_remover": "mix-separate",
        "codec": "aac",
        "keep_channels": True,
        "bitrate_kbps": {"1": 96, "2": 192, "6": 384, "8": 512},  # M1 picks the lowest that sounds the same
        "margin_before": 0.06, "margin_after": 0.08, "fade": 0.02,
    },
    "judge": {
        "claude": "/opt/home-server-devops/claude/claude",
        "model": "claude-sonnet-5-5",
        "story_moments": True,
        "story_limit": {"film": 2, "episode": 1},
        "fallback_after_hours": 24,
        "max_extra_cut_words": 3,    # how far a "best cut" may reach beyond the flagged words
    },
    "check": {
        "max_rounds": 2,
        # True leaves a word alone that only the checker hears, when subtitles and first recogniser agree on another
        # word there. The spec says anything the checker hears goes, so it's off until M1 shows what that costs.
        "outvote_checker": False,
    },
    "models": {                      # starting points; M1 measures and picks. Paths are inside "folder"
        "folder": "/var/lib/clean-audio/models",
        "recogniser": {"engine": "faster-whisper", "model": "whisper-base.en"},
        "checker": {"engine": "vosk", "model": "vosk/vosk-model-small-en-us-0.15"},
        "separator": {"model": "voc_ft.onnx", "sha256": None},  # None: the hash pinned in pipeline/
        "threads": 4,
    },
    "files": {
        "hold_hours": 24, "min_free_gb": 20, "drive_device": None, "drive_uuid": None,
        # Subtitles in other languages are left out when a title gets its clean track, for good. None keeps them all.
        "keep_subtitles": ["eng"],
    },
    "downloads": {                   # qBittorrent; url None means it isn't used
        "url": None, "username": None, "password_file": None,
        "path_map": {},              # qBittorrent's path prefix -> path on this machine
    },
    "jellyfin": {
        "url": "http://127.0.0.1:8096",
        "api_key_file": "/etc/clean-audio/jellyfin-api-key",
        "path_map": {},              # Jellyfin's path prefix -> library-relative prefix
        "ready_tag": "clean-ready",
        "blocking_tag": "clean-pending",
        "viewers": {},               # Jellyfin user id -> level name
        "import_timeout_minutes": 30,
    },
    "warning": {"very_sweary_per_minute": 1.0,
                "text": "Clean version: heavily edited, about {rate} gaps a minute."},
    "hold": {"foreign_dialogue": True, "burned_in_subtitles": True,
             "min_words_per_minute": 10},  # fewer means the listening went wrong, or a nearly silent film
    "songs_as_speech": True,
    "messages": {"switched_on": (
        "Clean audio is on for your profile, on the TV and your phone. Strong swearing and blasphemy are taken "
        "out of everything you play. Very rarely a word stays in, because the scene is about it. New titles show "
        "up once they're ready, usually by the next morning. If you hear something that got through, open the "
        "title on your phone, tap Report issue and choose Audio.")},
    "schedule": {"mac_if_backlog_weeks_over": 6, "drive_quiet_days_before_backlog": 14},
    "targets": {
        "removed_min": 0.99, "judge_agreement_min": 0.95, "sentences_ok_min": 0.95,
        "innocent_lost_per_hour_max": 2.0, "edit_score_ok_min": 0.90, "never_missed": ["strong"],
        "reviewer_agreement_min": 0.95,
    },
    "review": {"edits": 100, "whole_titles": 5, "planted": 5, "planted_missed_max": 1},
    "tuning": {"min_new_mistakes": 20, "held_back_titles": 10},
}

# (config key, section, what the owner confirms). Section 11 and every "(proposed)" point.
OWNER: list[tuple[str, str, str]] = [
    ("levels", "11.1, 11.2", "One level, and insults such as the B-words stay in"),
    ("judge.story_moments", "11.3", "Rare key story moments are allowed for everyone"),
    ("schedule.mac_if_backlog_weeks_over", "6, 11.4", "Use the Mac only if the server needs longer than this"),
    ("tuning.held_back_titles", "8, 11.5", "The owner marks this many held-back titles, once"),
    ("audio.keep_channels", "2", "Surround stays surround"),
    ("audio.codec", "5", "The clean track is AAC"),
    ("audio.bitrate_kbps", "5", "Bitrate by channel count; these are the upper ends of the proposed ranges"),
    ("messages.switched_on", "4", "The message a person gets when it's switched on"),
    ("warning.text", "4", "The warning line on very sweary titles"),
    ("warning.very_sweary_per_minute", "9", "What counts as very sweary"),
    ("judge.fallback_after_hours", "5", "Remove everything flagged once Claude has been unreachable this long"),
    ("schedule.drive_quiet_days_before_backlog", "5", "Days without a drive drop before the backlog starts"),
    ("hold.foreign_dialogue", "7", "Titles mainly in another language wait for the owner"),
    ("hold.burned_in_subtitles", "7", "Titles with burned-in subtitles wait for the owner"),
    ("hold.min_words_per_minute", "5", "Titles with hardly any dialogue found wait for the owner"),
    ("check.outvote_checker", "5", "A word only the second recogniser hears also goes, even if two sources disagree"),
    ("songs_as_speech", "7", "Swearing in songs is treated as speech"),
    ("targets", "9", "The definition of good, and how often the reviewer must agree with the owner"),
    ("review", "8", "How much the weekly reviewer samples"),
    ("tuning.min_new_mistakes", "8", "New mistakes needed before a tuning round"),
]


def get(config: dict, dotted: str) -> Any:
    for part in dotted.split("."):
        config = config[part]
    return config


_OPEN = {"levels", "bitrate_kbps", "path_map", "viewers"}  # objects whose keys are data


def _merge(base: dict, over: dict, where: str = "") -> dict:
    out = copy.deepcopy(base)
    for key, value in over.items():
        if key not in base:
            raise ContractError(f"unknown config key {where}{key}")
        if isinstance(base[key], dict) and key not in _OPEN:
            if not isinstance(value, dict):
                raise ContractError(f"{where}{key} must be an object")
            value = _merge(base[key], value, f"{where}{key}.")
        out[key] = copy.deepcopy(value)
    return out


def load_config(path: str | Path | None = None, **overrides: Any) -> dict:
    """Defaults, then the file, then overrides (top-level keys, merged the same way)."""
    config = copy.deepcopy(DEFAULTS)
    if path is not None:
        config = _merge(config, json.loads(Path(path).read_text(encoding="utf-8")))
    return _merge(config, overrides)


# ---------- the word list (private file) ----------

def normalise(text: str) -> str:
    """Lower case, letters, digits and inner apostrophes only."""
    text = text.lower().replace("\u2019", "'")
    return re.sub(r"[^\w' ]+", "", text, flags=re.UNICODE).strip("' ")


@dataclass
class WordList:
    """words.json: {"<group>": {"words": [...], "phrases": [...], "compounds": [...], "misheard": {...}}}

    words      exact words, matched after normalise(); list every inflection
    phrases    several words in a row, removed as a whole
    compounds  fragments that flag any word containing them
    misheard   what the recogniser writes -> the listed word it stands for; flags only the recogniser's words
    """
    groups: dict[str, dict[str, Any]] = field(default_factory=dict)

    @classmethod
    def load(cls, path: str | Path) -> "WordList":
        return cls.parse(json.loads(Path(path).read_text(encoding="utf-8")))

    @classmethod
    def parse(cls, data: dict) -> "WordList":
        out = {}
        for group, entry in data.items():
            if group not in GROUPS or not isinstance(entry, dict):
                raise ContractError(f"unknown word group {group!r}")
            if extra := set(entry) - {"words", "phrases", "compounds", "misheard"}:
                raise ContractError(f"unknown keys in {group}: {sorted(extra)}")
            out[group] = {
                "words": sorted({normalise(w) for w in entry.get("words", [])}),
                "phrases": sorted({normalise(p) for p in entry.get("phrases", [])}),
                "compounds": sorted({normalise(c) for c in entry.get("compounds", [])}),
                "misheard": {normalise(k): normalise(v) for k, v in entry.get("misheard", {}).items()},
            }
            if any("" == w for k in ("words", "phrases", "compounds") for w in out[group][k]):
                raise ContractError(f"empty entry in {group}")
        return cls(out)


# ---------- versions (section 8: only these may be tuned) ----------

@dataclass(frozen=True)
class Version:
    """Everything that can change what gets removed. The id is a hash, so equal settings share an id."""
    words: str                      # hash of the word list
    recogniser: str
    checker: str
    judge_model: str
    judge_prompt: str               # hash of the judge's instructions and examples
    settings: str                   # hash of margins, fades, confidence and per-title exceptions

    @property
    def id(self) -> str:
        return digest([self.words, self.recogniser, self.checker, self.judge_model, self.judge_prompt,
                       self.settings])[:12]


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


if __name__ == "__main__":
    cfg = load_config(sys.argv[1] if len(sys.argv) > 1 else None)
    for key, section, text in OWNER:
        print(f"[section {section}] {text}\n    {key} = {json.dumps(get(cfg, key), ensure_ascii=False)}")
