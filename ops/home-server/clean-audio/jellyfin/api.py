"""A small Jellyfin client: JSON over urllib, bounded waits, and item edits that keep everything else.

The server's edit call (POST /Items/{id}) replaces the whole item with what is sent, so `edit` reads the item
first and sends back only the fields that a missing value would wipe, plus the changes. Fields the server
leaves alone when they are absent (people, genres, studios, provider ids...) are not sent at all.
"""
from __future__ import annotations

import http.client
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Iterator

# Jellyfin 12.4, ItemUpdateController.UpdateItem: these are overwritten even when the request leaves them out.
_WIPED_WHEN_ABSENT = (
    "Name", "ForcedSortName", "OriginalTitle", "OriginalLanguage", "CriticRating", "CommunityRating",
    "IndexNumber", "ParentIndexNumber", "Overview", "AirsAfterSeasonNumber", "AirsBeforeEpisodeNumber",
    "AirsBeforeSeasonNumber", "EndDate", "PremiereDate", "ProductionYear", "OfficialRating", "CustomRating",
    "PreferredMetadataCountryCode", "PreferredMetadataLanguage", "DisplayOrder", "AspectRatio", "LockData",
    "RunTimeTicks", "Video3DFormat", "Album", "Status")
_FIELDS = "Path,Tags,Settings,Overview,OriginalTitle,CustomRating,SpecialEpisodeNumbers,MediaSources"
_EDITABLE = {"Tags", "Overview", "LockedFields"}


class JellyfinError(Exception):
    """Jellyfin is unreachable, slow, or refused. `status` is None when there was no answer."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def key(item_id: str) -> str:
    """Jellyfin writes ids with and without dashes."""
    return item_id.replace("-", "").lower()


class Jellyfin:
    def __init__(self, url: str, token: str, timeout: float = 30, device: str = "clean-audio"):
        self.url, self.token, self.timeout = url.rstrip("/"), token, timeout
        self._client = f'Client="clean-audio", Device="{device}", DeviceId="{device}", Version="1"'
        self._open = urllib.request.build_opener(urllib.request.ProxyHandler({})).open  # never through a proxy

    @classmethod
    def from_config(cls, config: dict) -> "Jellyfin":
        jf = config["jellyfin"]
        try:
            token = Path(jf["api_key_file"]).read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise JellyfinError(f"can't read the API key: {exc}") from None
        return cls(jf["url"], token)

    def call(self, method: str, path: str, params: dict | None = None, body: Any = None) -> Any:
        url = f"{self.url}/{path.lstrip('/')}"
        if params:
            url += "?" + urllib.parse.urlencode({k: str(v).lower() if isinstance(v, bool) else v
                                                 for k, v in params.items() if v is not None})
        headers = {"Accept": "application/json", "Authorization": f"MediaBrowser {self._client}" +
                   (f', Token="{self.token}"' if self.token else "")}
        data = None
        if body is not None:
            data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
        request = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with self._open(request, timeout=self.timeout) as answer:
                raw = answer.read()
        except urllib.error.HTTPError as exc:
            exc.close()
            raise JellyfinError(f"{method} {path}: HTTP {exc.code}", exc.code) from None
        except (OSError, http.client.HTTPException) as exc:
            raise JellyfinError(f"{method} {path}: {getattr(exc, 'reason', None) or exc}") from None
        if not raw:
            return None
        try:
            return json.loads(raw)
        except ValueError:
            raise JellyfinError(f"{method} {path}: not JSON") from None

    def get(self, path: str, **params: Any) -> Any:
        return self.call("GET", path, params)

    def items(self, **params: Any) -> list[dict]:
        """Every matching item, a page at a time, as the server sees them (no user)."""
        return list(self._pages(params))

    def _pages(self, params: dict, size: int = 500) -> Iterator[dict]:
        start = 0
        while True:
            page = self.get("Items", **{"Recursive": True, "CollapseBoxSetItems": False, "SortBy": "DateCreated,SortName",
                                        "EnableImages": False, "StartIndex": start, "Limit": size, **params})
            rows = page["Items"]
            yield from rows
            start += len(rows)
            if not rows or start >= page.get("TotalRecordCount", 0):
                return

    def item(self, item_id: str) -> dict:
        """One item with every field `edit` needs. (GET /Items/{id} refuses an API key without a user.)"""
        rows = self.items(Ids=item_id, Fields=_FIELDS)
        if not rows:
            raise JellyfinError(f"no item {item_id}", 404)
        return rows[0]

    def edit(self, item_id: str, **changes: Any) -> dict:
        """Change Tags, Overview or LockedFields. A value may be a function of the item as it is now."""
        if unknown := set(changes) - _EDITABLE:
            raise ValueError(f"not editable here: {sorted(unknown)}")
        item = self.item(item_id)
        body = {field: item[field] for field in _WIPED_WHEN_ABSENT if item.get(field) is not None}
        for field, value in changes.items():
            body[field] = value(item) if callable(value) else value
        self.call("POST", f"Items/{item_id}", body=body)
        return {**item, **body}

    def await_up(self, seconds: float) -> None:
        """Return as soon as Jellyfin answers properly, or when time is up. While it starts it answers 503."""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            try:
                self.users()
                return
            except JellyfinError:
                time.sleep(0.1)

    def users(self) -> list[dict]:
        return self.get("Users")
