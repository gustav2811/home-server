"""qBittorrent, through its Web API v2. Finds the torrent that shares storage with a library file, and removes a
finished one. Nothing here deletes a file itself."""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


class DownloadsError(Exception):
    """qBittorrent can't be reached or gave no usable answer. Leave the torrent alone."""


class Gone(DownloadsError):
    """qBittorrent no longer has this torrent."""


_HASH = re.compile(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}")  # the API also accepts "all", which must never get through


class QBittorrent:
    """`path_map` turns qBittorrent's path prefix into ours: {"/media": "/srv/home-storage/household"}."""

    def __init__(self, url: str, path_map: dict[str, str], username: str = "", password: str = "", timeout: float = 30):
        self.url, self.username, self.password, self.timeout = url.rstrip("/"), username, password, timeout
        self.path_map = sorted(path_map.items(), key=lambda kv: -len(kv[0]))
        # No proxy: this is always a local address. The login cookie lives in the opener.
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor())
        self.logged_in = False

    @classmethod
    def from_config(cls, config: dict) -> "QBittorrent | NoDownloads":
        """From config["downloads"]. No url means there is no qBittorrent."""
        data = config["downloads"]
        if not data["url"]:
            return NoDownloads()
        secret = Path(data["password_file"]).read_text(encoding="utf-8").strip() if data["password_file"] else ""
        return cls(data["url"], data["path_map"], data["username"] or "", secret)

    def _call(self, path: str, post: dict | None = None, retry: bool = True, **query) -> bytes:
        if self.username and not self.logged_in and path != "auth/login":
            answer = self._call("auth/login", {"username": self.username, "password": self.password})
            if answer.strip() == b"Fails.":
                raise DownloadsError("qBittorrent refused the login")
            self.logged_in = True
        url = f"{self.url}/api/v2/{path}" + (f"?{urllib.parse.urlencode(query)}" if query else "")
        body = urllib.parse.urlencode(post).encode() if post is not None else None
        request = urllib.request.Request(url, body, {"Referer": self.url})
        try:
            with self.opener.open(request, timeout=self.timeout) as answer:
                return answer.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 403 and self.logged_in and retry and path != "auth/login":  # the session ran out
                self.logged_in = False
                return self._call(path, post, False, **query)
            if exc.code == 404:
                raise Gone(f"qBittorrent doesn't know this torrent ({path})") from None
            raise DownloadsError(f"qBittorrent answered {exc.code} to {path}") from None
        except (OSError, ValueError) as exc:
            raise DownloadsError(f"qBittorrent can't be reached: {exc}") from None

    def _list(self, path: str, **query) -> list[dict]:
        try:
            data = json.loads(self._call(path, **query))
        except ValueError as exc:
            raise DownloadsError(f"qBittorrent gave no JSON for {path}: {exc}") from None
        if not isinstance(data, list):
            raise DownloadsError(f"qBittorrent gave an unexpected answer for {path}")
        return data

    def _here(self, path: str) -> Path:
        for theirs, ours in self.path_map:
            theirs = theirs.rstrip("/")
            if path == theirs or path.startswith(theirs + "/"):
                return Path(ours + path[len(theirs):])
        return Path(path)

    def _files(self, info: dict, every: bool = False) -> list[tuple[Path, int]]:
        """`every`: an entry that can't be placed is an error, not something to skip."""
        root = self._here(info["save_path"])
        out = []
        for f in self._list("torrents/files", hash=info["hash"]):
            path = Path(os.path.normpath(root / f["name"]))
            if path.is_relative_to(root):
                if every and f.get("priority") == 0 and not path.exists():
                    continue  # deselected, so it was never downloaded
                out.append((path, f.get("size", -1)))
            elif every:
                raise DownloadsError(f"the torrent lists a file outside its own folder: {f['name'][:100]!r}")
        if every and not out:
            raise DownloadsError("qBittorrent lists no files for this torrent")
        return out

    def _info(self, torrent: str) -> dict:
        if not _HASH.fullmatch(torrent or ""):
            raise DownloadsError(f"not a torrent hash: {torrent!r}")
        for info in self._list("torrents/info", hashes=torrent):
            if info.get("hash", "").lower() == torrent.lower():
                return info
        raise Gone("qBittorrent doesn't have this torrent any more")

    # ---------- the contract ----------

    def copy_of(self, path: Path) -> str | None:
        mine = os.stat(path)
        if mine.st_nlink < 2:
            return None
        for info in self._list("torrents/info"):
            if not _HASH.fullmatch(info.get("hash", "")) or info.get("progress") != 1:
                continue
            for file, size in self._files(info):
                if size not in (mine.st_size, -1):
                    continue
                try:
                    other = os.stat(file)
                except OSError:
                    continue
                if (other.st_dev, other.st_ino) == (mine.st_dev, mine.st_ino):
                    return info["hash"]
        return None

    def finished_seeding(self, torrent: str) -> bool:
        """Complete, and stopped by qBittorrent's own share limit (72 hours at most) or by hand. Version 4 calls
        that pausedUP and version 5 stoppedUP. A queued or stalled torrent still counts as seeding."""
        info = self._info(torrent)
        return (info.get("state") in ("pausedUP", "stoppedUP") and info.get("progress") == 1
                and info.get("amount_left", 0) == 0)

    def remove(self, torrent: str) -> None:
        if not self.finished_seeding(torrent):
            raise DownloadsError("the torrent hasn't finished seeding")
        self._call("torrents/delete", {"hashes": torrent, "deleteFiles": "true"})

    def files_of(self, torrent: str) -> list[Path]:
        """Every file, or an error: a torrent may only go once all of it is accounted for."""
        return [path for path, _ in self._files(self._info(torrent), every=True)]


class NoDownloads:
    """Without qBittorrent every original is linked into the holding folder."""

    def copy_of(self, path: Path) -> str | None:
        return None

    def files_of(self, torrent: str) -> list[Path]:
        raise DownloadsError("no qBittorrent configured")

    def finished_seeding(self, torrent: str) -> bool:
        raise DownloadsError("no qBittorrent configured")

    def remove(self, torrent: str) -> None:
        raise DownloadsError("no qBittorrent configured")
