"""The library as the files on disk describe it: path mapping, readiness, and what lies in each folder."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Callable, Iterable, Iterator

from contract.record import NOTHING, READY, RELEASED, ContractError, Store, relative_title, write_json

VIDEO = {".mkv", ".mp4", ".m4v", ".avi", ".mov", ".wmv", ".ts", ".m2ts", ".mts", ".mpg", ".mpeg", ".vob", ".webm",
         ".flv", ".ogv", ".ogm", ".divx", ".xvid", ".asf", ".3gp", ".iso", ".strm", ".mk3d", ".f4v", ".rmvb", ".wtv"}


def audio_languages(path: Path) -> set[str]:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream_tags=language",
                          "-of", "json", str(path)], capture_output=True, check=True, timeout=120,
                         stdin=subprocess.DEVNULL).stdout
    return {s.get("tags", {}).get("language", "").lower() for s in json.loads(out).get("streams", [])}


class PathMap:
    """Jellyfin's paths to library-relative titles and back."""

    def __init__(self, path_map: dict[str, str]):
        self._pairs = sorted(((j.rstrip("/"), t.strip("/")) for j, t in path_map.items()), key=lambda p: -len(p[0]))

    def title(self, path: str | None) -> str | None:
        """None when the path is outside the mapped folders."""
        for theirs, ours in self._pairs:
            if path and path.startswith(theirs + "/"):
                try:
                    return relative_title(f"{ours}/{path[len(theirs) + 1:]}" if ours else path[len(theirs) + 1:])
                except ContractError:
                    return None
        return None

    def path(self, title: str) -> str | None:
        for theirs, ours in sorted(self._pairs, key=lambda p: -len(p[1])):
            if not ours or title.startswith(ours + "/"):
                return f"{theirs}/{title[len(ours):].lstrip('/')}"
        return None

    @property
    def folders(self) -> list[str]:
        return [ours for _, ours in self._pairs]


class Readiness:
    """Decides from the record and the file on disk, never from a tag.

    Results are cached against the file's device, inode, size, mtime and ctime, because the reconciler asks every
    few minutes and the library is on a slow USB disk. ctime is what makes this safe: any write, rename or
    attempt to set the mtime back changes it.
    """

    def __init__(self, config: dict, codes: Iterable[str], languages: Callable[[Path], set[str]] = audio_languages):
        self.root = Path(config["library_root"])
        self.store = Store(config["state_dir"])
        self.codes = sorted(codes)       # every clean code a viewer relies on
        self._languages = languages
        self._cache_file = Path(config["state_dir"]) / "jellyfin" / "ready-cache.json"
        try:
            self._cache = json.loads(self._cache_file.read_text(encoding="utf-8"))
            assert isinstance(self._cache, dict)
        except (OSError, ValueError, AssertionError):
            self._cache = {}
        self._dirty = False

    def __call__(self, title: str) -> bool:
        try:
            title = relative_title(title)
            record = self.store.load(title)
            if record is None or record.output is None or record.title != title:
                return False
            if record.status == READY:
                if not set(self.codes) <= set(record.clean_codes):
                    return False
            elif record.status not in (NOTHING, RELEASED):
                return False
            path = self.root / title
            wanted = [self._stat(path), record.status, record.output.size, record.output.sampled, self.codes]
            cached = self._cache.get(title)
            if isinstance(cached, dict) and cached.get("of") == wanted:
                return cached.get("ready") is True
            ready = record.output.matches(path) and (
                record.status != READY or set(self.codes) <= self._languages(path))
            if self._stat(path) != wanted[0]:  # replaced while we were reading it
                return False
        except (OSError, ValueError, TypeError, AttributeError, KeyError, subprocess.SubprocessError):
            return False  # a damaged record, a missing file or a failed probe: hidden, and looked at again next time
        self._cache[title] = {"of": wanted, "ready": ready}
        self._dirty = True
        return ready

    def save(self) -> None:
        if self._dirty:
            for title in [t for t in self._cache if not (self.root / t).exists()]:
                del self._cache[title]
            write_json(self._cache_file, self._cache)
            self._dirty = False

    @staticmethod
    def _stat(path: Path) -> list[int]:
        s = os.stat(path)
        return [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns]


def videos(root: Path, folders: Iterable[str]) -> Iterator[str]:
    """Every video file under these library folders. Raises OSError if one can't be read."""
    def fail(exc: OSError) -> None:
        raise exc

    for folder in folders:
        for where, dirs, files in os.walk(root / folder, onerror=fail):
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            for name in files:
                if not name.startswith(".") and Path(name).suffix.lower() in VIDEO:
                    yield str((Path(where) / name).relative_to(root))


