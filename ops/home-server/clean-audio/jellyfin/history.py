"""Watch history: copying it to a title's new file, and finding out what someone just watched."""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from contract.record import relative_title, write_json, Store

from .api import Jellyfin, JellyfinError, key

FIELDS = ("Played", "PlaybackPositionTicks", "PlayCount", "LastPlayedDate", "IsFavorite")
TICKS = 10_000_000  # per second
GIVE_UP_DAYS = 14


class History:
    """An AVI that became an MKV is a new title to Jellyfin. The old item goes at the next scan and the new one
    doesn't exist until then, so what each person watched is read at once, kept in the state folder, and written
    to the new item as soon as that person can see it. The reconciler retries what is left, for GIVE_UP_DAYS.

    The job asks again until `copy` no longer leaves anything `waiting`. Asking again continues the same work: by
    then the old item may be gone, and what was read from it is only here."""

    def __init__(self, state_dir: str | Path, jf: Jellyfin, find: Callable[[str], dict | None]):
        self.jf, self._find = jf, find
        self._folder = Path(state_dir) / "jellyfin" / "history"

    def copy(self, old_title: str, new_title: str, dry_run: bool = True) -> list[str]:
        old, new = relative_title(old_title), relative_title(new_title)
        job = {"old": old, "new": new, "since": time.time(), "read": [], "left": {}}
        path, notes = self._path(job), []
        try:
            before = self._load(path)
            if before["old"] == old:
                job = before
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as exc:
            notes.append(f"history of {new}: {exc}; starting again")
            if not dry_run:
                path.replace(path.with_suffix(".damaged"))
        if job.get("given_up"):  # said so when it happened; asked again, so the asker can now let go too
            if not dry_run:
                path.replace(path.with_suffix(".given-up"))
            return [*notes, f"history of {new}: given up earlier; what was read is kept in {path.with_suffix('.given-up')}"]
        if not dry_run:  # on disk first, so nothing is lost if Jellyfin is down right now
            self._save(job)
        return notes + self._work(job, dry_run)

    def waiting(self, new_title: str) -> bool:
        return self._path({"new": relative_title(new_title)}).exists()

    def pending(self, dry_run: bool = True) -> tuple[list[str], list[str]]:
        """(changes, problems). A damaged file is a problem on every pass until someone looks; the others go on."""
        done, problems = [], []
        for path in sorted(self._folder.glob("*.json")):
            try:
                job = self._load(path)
                if job.get("given_up"):
                    continue
                done += self._work(job, dry_run)
                if job.get("given_up"):
                    problems.append(done.pop())
            except (OSError, ValueError) as exc:
                problems.append(f"watch history in {path}: {exc}")
        return done, problems

    @staticmethod
    def _load(path: Path) -> dict:
        job = json.loads(path.read_text(encoding="utf-8"))
        if not (isinstance(job, dict) and isinstance(job.get("old"), str) and isinstance(job.get("new"), str)
                and isinstance(job.get("since"), (int, float)) and isinstance(job.get("read"), list)
                and isinstance(job.get("left"), dict)):
            raise ValueError("damaged")
        return job

    def _path(self, job: dict) -> Path:
        return self._folder / f"{Store.key(job['new'])}.json"

    def _save(self, job: dict) -> None:
        write_json(self._path(job), job)

    def _work(self, job: dict, dry_run: bool) -> list[str]:
        done: list[str] = []
        try:
            users = {key(u["Id"]): u for u in self.jf.users()}
            old, new = self._find(job["old"]), self._find(job["new"])
            if old:
                for uid in users.keys() - set(job["read"]):
                    data = self._read(uid, old["Id"])
                    if data is None:  # hidden from this person, so Jellyfin won't say; try again next time
                        continue
                    job["read"].append(uid)
                    if data.get("Played") or data.get("PlaybackPositionTicks") or data.get("IsFavorite") \
                            or data.get("PlayCount"):
                        job["left"][uid] = {f: data[f] for f in FIELDS if data.get(f) is not None}
            if new:
                for uid, data in list(job["left"].items()):
                    current = self._read(uid, new["Id"]) if uid in users else {}
                    if current is None:
                        continue
                    newer = (current.get("LastPlayedDate") or "") > (data.get("LastPlayedDate") or "")
                    if uid in users and not newer:
                        done.append(f"history of {job['new']}: copied for {users[uid]['Name']}")
                        if not dry_run:
                            self.jf.call("POST", f"UserItems/{new['Id']}/UserData", {"userId": uid}, data)
                    if not dry_run:
                        del job["left"][uid]
            finished = new is not None and not job["left"] and (old is None or users.keys() <= set(job["read"]))
        except JellyfinError as exc:
            done.append(f"history of {job['new']}: waiting ({exc})")
            finished = False
        if not finished and time.time() - job["since"] > GIVE_UP_DAYS * 86400:
            done.append(f"history of {job['new']}: given up after {GIVE_UP_DAYS} days; not copied for "
                        f"{len(job['left'])} people. What was read stays in {self._path(job)}")
            job["given_up"] = True
        if not dry_run:
            if finished:
                self._path(job).unlink(missing_ok=True)
            else:
                self._save(job)
        return done

    def _read(self, user_id: str, item_id: str) -> dict | None:
        try:
            return self.jf.get(f"UserItems/{item_id}/UserData", userId=user_id)
        except JellyfinError as exc:
            if exc.status == 404:
                return None
            raise


def last_watched(jf: Jellyfin, user: dict, minutes: float, title_of: Callable[[str | None], str | None],
                 now: datetime | None = None) -> list[dict]:
    """What this person is playing or played in the last minutes, newest first, with the position in seconds.

    A position of None means Jellyfin kept none: the title was finished, or stopped in its first 5%.
    """
    now = now or datetime.now(timezone.utc)
    out, seen = [], set()
    for session in jf.get("Sessions"):
        item = session.get("NowPlayingItem")
        if item and key(session.get("UserId") or "") == key(user["Id"]):
            seen.add(key(item["Id"]))
            out.append({"title": title_of(item.get("Path")) or item.get("Name"), "name": item.get("Name"),
                        "playing": True, "device": session.get("DeviceName"), "at": now.isoformat(timespec="seconds"),
                        "position": (session.get("PlayState") or {}).get("PositionTicks", 0) / TICKS})
    rows = jf.get("Items", userId=user["Id"], Recursive=True, SortBy="DatePlayed", SortOrder="Descending", Limit=50,
                  IncludeItemTypes="Movie,Episode", Fields="Path", CollapseBoxSetItems=False)["Items"]
    for row in rows:
        data = row.get("UserData") or {}
        when = parse_time(data.get("LastPlayedDate"))
        if when and now - when <= timedelta(minutes=minutes) and key(row["Id"]) not in seen:
            ticks = data.get("PlaybackPositionTicks") or 0
            out.append({"title": title_of(row.get("Path")) or row.get("Name"), "name": row.get("Name"), "playing": False,
                        "device": None, "at": when.isoformat(timespec="seconds"),
                        "position": ticks / TICKS if ticks else None})
    return out


def parse_time(text: str | None) -> datetime | None:
    """Jellyfin writes seven decimals, which Python doesn't read everywhere."""
    if not text:
        return None
    head = text.rstrip("Z").split("+")[0]
    if "." in head:
        whole, part = head.split(".")
        head = f"{whole}.{part[:6].ljust(6, '0')}"
    return datetime.fromisoformat(head).replace(tzinfo=timezone.utc)
