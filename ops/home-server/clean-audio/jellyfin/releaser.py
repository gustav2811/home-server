"""Decides what the people with clean audio on may see, and keeps Jellyfin's tags honest.

A film or episode is shown when its file is ready (library.Readiness). In Jellyfin that means:

  ready film        the ready tag
  ready episode     the ready tag, and its Tags field locked
  unready episode   the blocking tag, and its Tags field locked
  series            the ready tag, only while every episode and every file in its folder is accounted for
  season            the blocking tag while it has no ready episode, else neither; its Tags field locked

Episodes inherit the series tag, so the blocking tag is what hides an unready one. The lock matters because
Jellyfin copies a tag that is added to or removed from a series onto each of its seasons and episodes, unless
their Tags field is locked. It also makes both tags survive "Replace all metadata".

Every pass hides first and shows last, and checks again after showing. If something can't be hidden while
Jellyfin does answer, or a pass stops half-way, the ready tag itself is blocked for every viewer until a pass succeeds.
"""
from __future__ import annotations

import copy
import fcntl
import json
import os
import re
import time
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Iterator

from contract.record import HELD, READY, RELEASED, Fingerprint, TitleRecord, write_json

from .api import Jellyfin, JellyfinError, key
from .history import History, parse_time
from .library import PathMap, Readiness, videos
from .viewers import Viewers

FIELDS = "Path,Tags,Settings,Overview,MediaSources"
LOCK_SECONDS = 60


class Releaser:
    def __init__(self, config: dict, jf: Jellyfin | None = None, languages: Callable | None = None):
        self.config = config
        self.jf = jf or Jellyfin.from_config(config)
        self.ready_tag, self.blocking_tag = config["jellyfin"]["ready_tag"], config["jellyfin"]["blocking_tag"]
        self.paths = PathMap(config["jellyfin"]["path_map"])
        self.viewers = Viewers(config, self.jf)
        self.ready = Readiness(config, self.viewers.codes(), **({"languages": languages} if languages else {}))
        self.root, self.state = Path(config["library_root"]), Path(config["state_dir"])
        self.imports = self.state / "imports"        # the arr containers mount this and write markers into it
        self.locks = self.state / "jellyfin" / "locks.json"
        self.history = History(self.state, self.jf, self.find)
        self._stale_after = config["jellyfin"]["import_timeout_minutes"] * 60

    # ---------- the contract ----------

    def is_ready(self, title: str) -> bool:
        ready = self.ready(title)
        self.ready.save()
        return ready

    def playing(self, title: str) -> bool:
        """Someone is watching this file now, on any device. Raises if Jellyfin can't say."""
        for session in self.jf.get("Sessions"):
            item = session.get("NowPlayingItem")
            if not item:
                continue
            source = (session.get("PlayState") or {}).get("MediaSourceId")
            row = self.jf.item(item["Id"])  # raises when it can't be found
            titles = {key(s["Id"]): self.paths.title(s.get("Path")) for s in row.get("MediaSources") or []}
            titles = {t for s, t in titles.items() if s == key(source or "")} or {self.paths.title(row.get("Path")),
                                                                                *titles.values()}
            if title in titles:
                return True
        return False

    def copy_history(self, old_title: str, new_title: str, dry_run: bool = True) -> None:
        """Raises while some of it still has to be copied. It's kept meanwhile and retried by each pass, so asking
        again is safe, and stops raising once everything is copied or (after 14 days) given up."""
        with self.alone():
            lines = self.history.copy(old_title, new_title, dry_run)
            if not dry_run and self.history.waiting(new_title):
                raise JellyfinError("; ".join(lines) or f"history of {new_title}: waiting for Jellyfin's new item")

    def reconcile(self, dry_run: bool = True) -> list[str]:
        """What was (or would be) changed. Problems are in `last_problems`, and in the heartbeat file."""
        with self.alone():
            return _Pass(self, dry_run).run()

    def uninstall(self, dry_run: bool = True) -> list[str]:
        """Takes back what the passes did to Jellyfin's items. Raises while someone still has clean audio on, because
        without the tags they'd see nothing."""
        with self.alone():
            return _Pass(self, dry_run).undo()

    # ---------- for the owner ----------

    def find(self, title: str) -> dict | None:
        """Jellyfin's item for a library file."""
        name = PurePosixPath(title).name
        for row in self.jf.items(IncludeItemTypes="Movie,Episode", Fields=FIELDS):
            if any(p and p.endswith(name) and self.paths.title(p) == title for p in _paths(row)):
                return row
        return None

    def prepare_subtitles(self, dry_run: bool = True) -> tuple[list[str], list[str]]:
        """Ask for the clean subtitles of every ready title, one after the other. (What was done, problems.)

        Jellyfin takes subtitles out of a file when someone first asks for them, which means reading all of it: two
        minutes for a film of 6 GB, in which the viewer has none. It keeps the result, so asking again costs nothing.
        This doesn't hold the lock, because the passes have to go on meanwhile."""
        done, problems, codes = [], [], self.viewers.codes()
        patient = copy.copy(self.jf)
        patient.timeout = 1800
        for row in self.jf.items(IncludeItemTypes="Movie,Episode", Fields="Path,MediaSources", Tags=self.ready_tag):
            for source in row.get("MediaSources") or []:
                title = self.paths.title(source.get("Path"))
                for stream in source.get("MediaStreams") or []:
                    if title is None or stream.get("Type") != "Subtitle" or stream.get("Language") not in codes \
                            or stream.get("IsExternal"):
                        continue
                    if dry_run:
                        done.append(f"{title}: would ask for its clean subtitles")
                        continue
                    began = time.monotonic()
                    try:
                        answer = patient.get(f"Videos/{row['Id']}/{source['Id']}/Subtitles/{stream['Index']}/0/Stream.js")
                    except JellyfinError as exc:
                        problems.append(f"{title}: {exc}")
                        continue
                    if not (answer or {}).get("TrackEvents"):
                        problems.append(f"{title}: Jellyfin found no lines in its clean subtitles")
                        continue
                    done.append(f"{title}: {len(answer['TrackEvents'])} lines, {time.monotonic() - began:.0f} s")
        return done, problems

    def release(self, title: str, dry_run: bool = True) -> TitleRecord:
        """The owner lets a held title through as it is."""
        record = self.ready.store.load(title)
        if record is None or record.status != HELD:
            raise ValueError(f"{title} isn't held ({record.status if record else 'no record'})")
        path = self.root / title
        if not record.source.matches(path):
            raise ValueError(f"{title} is not the file that was held; it has to be processed again")
        record.status, record.output = RELEASED, Fingerprint.of(path)
        record.updated = _now()
        if not dry_run:
            self.ready.store.save(record)
        return record

    @contextmanager
    def alone(self) -> Iterator[None]:
        """One at a time: a pass under way must not undo what a command just did. Raises when it takes too long."""
        folder = self.state / "jellyfin"
        folder.mkdir(parents=True, exist_ok=True)
        with open(folder / "lock", "w") as fh:
            give_up = time.monotonic() + LOCK_SECONDS
            while True:
                try:
                    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= give_up:
                        raise TimeoutError(f"another pass or command is still busy after {LOCK_SECONDS} seconds; "
                                           "nothing was done") from None
                    time.sleep(0.1)
            yield


class _Pass:
    """One reconcile pass."""

    def __init__(self, releaser: Releaser, dry_run: bool):
        self.r, self.dry_run = releaser, dry_run
        self.jf, self.ready_tag, self.blocking_tag = releaser.jf, releaser.ready_tag, releaser.blocking_tag
        self.changes: list[str] = []
        self.problems: list[str] = []
        self.unhidden = 0                          # things that should be hidden and couldn't be
        self.started = time.time()
        self.locked: set[str] | None = None        # as in locks.json

    def run(self) -> list[str]:
        try:
            self.r.ready.codes = sorted(self.r.viewers.codes())  # someone's level may have changed since
            self._import_folders()                 # what an import is about to replace: before anything slow
            self._everything()
        except Exception as exc:                   # whatever it was: we don't know what is still on show
            self.problems.append(f"stopped: {type(exc).__name__}: {exc}")
            self.unhidden += 1
        if self.unhidden and not self.dry_run:
            try:
                problems = self.r.viewers.hide_everything()[1]
                self.problems += problems or ["something couldn't be hidden, so everything is hidden from these viewers"]
            except Exception as exc:
                self.problems.append(f"couldn't hide everything: {type(exc).__name__}: {exc}")
        with self._housekeeping("the cache"):
            self.r.ready.save()
        self._heartbeat()
        return list(dict.fromkeys(self.changes))

    @contextmanager
    def _housekeeping(self, what: str) -> Iterator[None]:
        """Work that doesn't decide what is on show. When it fails, that's reported and nothing is hidden for it."""
        try:
            yield
        except Exception as exc:
            self.problems.append(f"{what}: {type(exc).__name__}: {exc}")

    def _heartbeat(self) -> None:
        """Monitoring alerts when `last_ok` is old: the pass stopped running, or keeps failing."""
        self.problems = list(dict.fromkeys(self.problems))
        self.r.last_problems = self.problems
        if self.dry_run:
            return
        path = self.r.state / "jellyfin" / "heartbeat.json"
        try:
            last_ok = json.loads(path.read_text(encoding="utf-8")).get("last_ok")
        except (OSError, ValueError, AttributeError):
            last_ok = None
        write_json(path, {"ran": _now(), "last_ok": last_ok if self.problems else _now(), "changes": len(self.changes),
                          "seconds": round(time.time() - self.started, 1), "problems": self.problems[:50]})

    # ---------- imports under way ----------

    def _markers(self) -> dict[Path, dict]:
        """Written by the import script. An unreadable one could be about any series."""
        out = {}
        try:
            names = sorted(self.r.imports.glob("*.json"))
        except OSError:
            names = []
        for path in names:
            folder = destination = None
            unreadable = False
            try:
                age = time.time() - path.stat().st_mtime
                data = json.loads(path.read_text(encoding="utf-8"))
                folder = self.r.paths.title(str(data["folder"]))
                destination = self.r.paths.title(str(data["destination"]))
            except FileNotFoundError:
                continue
            except (OSError, ValueError, KeyError, TypeError) as exc:
                unreadable = True
                self.problems.append(f"unreadable import marker {path}: {exc}")
            out[path] = {"folder": folder, "destination": destination, "unreadable": unreadable,
                         "stale": not -120 < age < self.r._stale_after}
        return out

    def _import_folders(self) -> None:
        """The script does this itself, unless Jellyfin was down. Then this is the first thing that happens."""
        markers = [m for m in self._markers().values() if m["folder"] or m["unreadable"] and not m["stale"]]
        if not markers:
            return
        any_series = any(m["unreadable"] for m in markers)
        markers = [m for m in markers if m["folder"]]
        for row in self.jf.items(IncludeItemTypes="Series,Season,Movie,Episode", Fields=FIELDS, Tags=self.ready_tag):
            titles = [t for t in self._titles(row) if t]
            if row["Type"] == "Episode":
                hit = any(m["destination"] in titles for m in markers) and not self._ready(row)
            else:
                hit = any(t == m["folder"] or t.startswith(m["folder"] + "/") for t in titles for m in markers) \
                    and not (row["Type"] == "Movie" and self._ready(row)) or any_series and row["Type"] == "Series"
            if hit:
                self._hide(row, "its import is under way")

    # ---------- the pass ----------

    def _everything(self) -> None:
        scanned = self._last_scan()                # before the list, so that a scan ending now can't be missed
        rows = {key(r["Id"]): r for r in self.jf.items(IncludeItemTypes="Movie,Series,Season,Episode,BoxSet",
                                                       Fields=FIELDS)}
        kinds = defaultdict(list)
        for row in rows.values():
            kinds[row["Type"]].append(row)
        episodes, seasons = defaultdict(list), defaultdict(list)
        for row in kinds["Episode"]:
            if row.get("LocationType") != "Virtual":  # an episode the library doesn't have
                episodes[key(row.get("SeriesId") or "")].append(row)
        for row in kinds["Season"]:
            seasons[key(row.get("SeriesId") or "")].append(row)

        markers = self._markers()
        self.known = {t for row in rows.values() for p in _paths(row) if (t := self.r.paths.title(p))}
        unscanned = self._unscanned(scanned)

        # 1. Hide, before anything is shown.
        self._remember_locks([*kinds["Season"], *(e for rows_ in episodes.values() for e in rows_)])
        show: list[dict] = []
        self._stray_tags(rows)
        blocked_series: dict[str, str] = {}
        for row in kinds["Movie"]:
            folder = {str(PurePosixPath(t).parent) for t in self._titles(row) if t}
            alone = not any(str(PurePosixPath(u).parent) in folder for u in unscanned)
            if alone and self._ready(row):
                show.append(row)
            else:
                self._hide(row, "not ready")
        for row in kinds["Episode"]:
            if row.get("LocationType") == "Virtual":
                continue
            if self._ready(row):
                show.append(row)
            elif not self._hide(row, "not ready"):
                blocked_series[key(row.get("SeriesId") or "")] = "an episode couldn't be hidden"
        with_ready = {key(e.get("SeasonId") or "") for e in show if e["Type"] == "Episode"}
        for row in kinds["Season"]:            # an empty one would still be listed, because its series is shown
            if key(row["Id"]) in with_ready:
                self._edit(row, self._lock(row, drop={self.ready_tag, self.blocking_tag}), "season")
            else:
                self._edit(row, self._lock(row, {self.ready_tag}, self.blocking_tag), "season without a ready episode")

        good_series = []
        for row in kinds["Series"]:
            sid, title = key(row["Id"]), self.r.paths.title(row.get("Path"))
            why = (blocked_series.get(sid) or blocked_series.get("")
                   or (title is None and "its folder isn't in path_map")
                   or (any(self._holds(m, title) for m in markers.values()) and "its import is under way")
                   or (any(u.startswith(f"{title}/") for u in unscanned) and "it has a file Jellyfin hasn't scanned")
                   or (not any(self._ready(e) for e in episodes[sid]) and "it has no ready episode"))
            if why:
                self._hide(row, why)
            else:
                good_series.append(row)
        for row in kinds["BoxSet"]:
            # Kino and the Top 10 job add the tag to their shelves. Here it only goes when nothing inside is ready.
            if self.ready_tag in (row.get("Tags") or []) and not self._any_ready_inside(row, rows, good_series):
                self._hide(row, "nothing in it is ready")

        # 2. Show. A series goes last, once its episodes carry their own tags and locks.
        for row in show:
            self._show(row)
        for row in good_series:
            self._show_series(row)

        # 3. The rest.
        if not self.unhidden:
            done, problems = self.r.viewers.reapply(self.dry_run)
            self.changes += done
            self.problems += problems
        with self._housekeeping("watch history"):
            done, problems = self.r.history.pending(self.dry_run)
            self.changes += done
            self.problems += problems
        self._clear_markers(markers)

    def _titles(self, row: dict) -> list[str | None]:
        return [self.r.paths.title(p) for p in _paths(row)] or [None]

    def _ready(self, row: dict) -> bool:
        """Every version of the title, because all of them are in the player's menu."""
        titles = self._titles(row)
        return (row.get("PartCount") or 1) == 1 and all(t is not None and self.r.ready(t) for t in titles)

    def _scan_task(self) -> dict:
        return next((t for t in self.jf.get("ScheduledTasks") if t.get("Key") == "RefreshLibrary"), {})

    def _last_scan(self) -> float:
        """When Jellyfin's last completed scan of the whole library began; 0 if we can't tell."""
        last = self._scan_task().get("LastExecutionResult") or {}
        began = parse_time(last.get("StartTimeUtc")) if last.get("Status") == "Completed" else None
        return began.timestamp() if began else 0

    def _unscanned(self, scanned: float) -> set[str]:
        """Unready files on disk that Jellyfin has no item for, such as one copied in by hand a moment ago. Their
        folder stays hidden until Jellyfin has scanned them and they carry a tag of their own, however long that takes.
        Jellyfin never lists some files (samples and extras): those are the ones that a complete scan, begun after we
        first saw them, has passed over."""
        found = {t for t in videos(self.r.root, self.r.paths.folders) if t not in self.known}
        path = self.r.state / "jellyfin" / "unscanned.json"
        try:
            before = json.loads(path.read_text(encoding="utf-8"))
            since = {str(t): float(when) for t, when in before["since"].items()}
            told, full, requests = float(before["told"]), float(before["full"]), int(before.get("requests", 0))
            scanned = max(scanned, float(before["scanned"]))   # a later scan that was cut short changes nothing
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            since, told, full, requests = {}, 0.0, 0.0, 0
        seen = {t: min(since.get(t, self.started), self.started) for t in found}
        passed_over = {t for t, when in seen.items() if when < scanned}
        waiting = found - passed_over
        for title in sorted(passed_over):
            self.changes.append(f"note: Jellyfin doesn't list {title}; if it's an extra, viewers don't see it")
        if not self.dry_run:
            with self._housekeeping("asking Jellyfin to scan"):
                if waiting:
                    told = self._ask_to_look(waiting, waiting - since.keys(), told)
            limit = self.r._stale_after
            overdue = {t for t in waiting if self.started - seen[t] >= limit}
            if not overdue:
                requests = 0
            elif self.started - full >= limit:
                full, requests = self.started, requests + 1
                with self._housekeeping("asking Jellyfin to scan the whole library"):
                    if self._scan_task().get("State") == "Idle":
                        self.jf.call("POST", "Library/Refresh")
                    self.changes.append("asked Jellyfin to scan the whole library: it still doesn't list "
                                        + ", ".join(sorted(overdue)[:5]))
            if requests >= 2:
                self.problems.append(f"library scans don't complete: asked {requests} times, and Jellyfin still doesn't "
                                     "list " + ", ".join(sorted(overdue)[:5]) + "; what's in the same folder stays hidden")
            with self._housekeeping("the list of unscanned files"):
                now = {"since": seen, "told": told, "full": full, "requests": requests, "scanned": scanned}
                if found or since:
                    write_json(path, now)
        return {t for t in waiting if not self.r.ready(t)}

    def _ask_to_look(self, waiting: set[str], new: set[str], told: float) -> float:
        """Ask again while a file is waiting, because the first time can get lost. But not on every pass: each time
        restarts Jellyfin's own delay (60 s by default), so asking every minute could put the scan off for ever.
        After the import timeout comes a scan of the whole library, which settles it for any file."""
        delay = float(self.jf.get("System/Configuration").get("LibraryMonitorDelay") or 60)
        if new or self.started - told >= 2 * delay:
            self.jf.call("POST", "Library/Media/Updated", body={
                "Updates": [{"Path": self.r.paths.path(t), "UpdateType": "Created"} for t in sorted(waiting)]})
            return self.started
        return told

    def _stray_tags(self, rows: dict[str, dict]) -> None:
        """The ready tag on a library or a plain folder would show everything below it. Libraries outside
        path_map (music, home videos) are the owner's to tag."""
        for row in self.jf.items(Tags=self.ready_tag, Fields=FIELDS):
            if key(row["Id"]) not in rows and self.r.paths.title(row.get("Path")):
                self._hide(row, f"a {row['Type']} is never tagged")
        for folder in self.jf.get("Library/MediaFolders").get("Items", []):
            if folder.get("CollectionType") in ("movies", "tvshows"):
                row = self.jf.item(folder["Id"])
                if self.ready_tag in (row.get("Tags") or []):
                    self._hide(row, "a whole library is never tagged")

    def _any_ready_inside(self, box: dict, rows: dict[str, dict], good_series: list[dict]) -> bool:
        good = {key(r["Id"]) for r in good_series}
        # Without Recursive, Jellyfin gives an API key nothing here.
        for child in self.jf.items(ParentId=box["Id"], IncludeItemTypes="Movie,Series,Episode"):
            row = rows.get(key(child["Id"]))
            if row and (key(row["Id"]) in good or row["Type"] in ("Movie", "Episode") and self._ready(row)):
                return True
        return False

    # ---------- changes ----------

    def _lock(self, row: dict, drop: set[str], add: str | None = None) -> dict:
        tags = [t for t in row.get("Tags") or [] if t not in drop and t != add] + ([add] if add else [])
        return {"Tags": tags, "LockedFields": [*dict.fromkeys([*(row.get("LockedFields") or []), "Tags"])]}

    def _edit(self, row: dict, want: dict, why: str) -> bool:
        differ = {k: v for k, v in want.items() if (sorted(v) != sorted(row.get(k) or []) if isinstance(v, list)
                                                    else v != row.get(k))}
        if not differ:
            return True
        name = self.r.paths.title(row.get("Path")) or row.get("Path") or row.get("Name")
        self.changes.append(f"{name}: " + ", ".join(
            f"{k} -> {json.dumps(v, ensure_ascii=False)}" for k, v in differ.items()) + f" ({why})")
        if self.dry_run:
            return True
        if "Tags" in want.get("LockedFields", ()):
            self._remember_locks([row])
        try:
            self.jf.edit(row["Id"], **want)
        except JellyfinError as exc:
            if exc.status is None:  # no answer: trying the rest would take as long each, with everything still on show
                raise JellyfinError(f"{name}: {exc}") from None
            self.problems.append(f"{name}: {exc}")
            if exc.status == 404:   # gone since we listed it
                return True
            return False
        row.update(want)
        return True

    def _our_locks(self) -> set[str]:
        """The items whose Tags field we locked. The owner's own locks aren't among them."""
        if self.locked is None:
            try:
                self.locked = set(json.loads(self.r.locks.read_text(encoding="utf-8")))
            except FileNotFoundError:
                self.locked = set()
            except (ValueError, TypeError) as exc:
                self.locked = set()
                self.problems.append(f"{self.r.locks} can't be read ({exc}), so uninstall will leave the locks made until "
                                     "now. The file is kept as locks.damaged")
                if not self.dry_run:
                    os.replace(self.r.locks, self.r.locks.with_suffix(".damaged"))
        return self.locked

    def _remember_locks(self, rows: list[dict]) -> None:
        """Written down before the lock is made, so that `uninstall` takes off ours and no other."""
        if self.dry_run:
            return
        with self._housekeeping("the list of our locks"):
            known = self._our_locks()
            if new := {key(r["Id"]) for r in rows if "Tags" not in (r.get("LockedFields") or [])} - known:
                known |= new
                write_json(self.r.locks, sorted(known))

    def _hide(self, row: dict, why: str) -> bool:
        """True when it is hidden now."""
        if row["Type"] == "Episode":
            want = self._lock(row, {self.ready_tag}, self.blocking_tag)
        elif self.ready_tag in (row.get("Tags") or []):
            want = {"Tags": [t for t in row["Tags"] if t != self.ready_tag]}
        else:
            return True
        if self._edit(row, want, why):
            if row["Type"] not in ("Movie", "Episode") or all(
                    [self._edit(s, self._lock(s, {self.ready_tag}, self.blocking_tag), why)
                     for s in self._other_versions(row)]):
                return True
        self.unhidden += 1
        return False

    def _other_versions(self, row: dict) -> list[dict]:
        """Each version of a title is an item of its own, with its own tags."""
        ids = {key(s["Id"]) for s in row.get("MediaSources") or [] if s.get("Id")} - {key(row["Id"])}
        return self.jf.items(Ids=",".join(sorted(ids)), Fields=FIELDS) if ids else []

    def _show(self, row: dict) -> None:
        if row["Type"] == "Episode":
            want = self._lock(row, {self.blocking_tag}, self.ready_tag)
        else:
            want = {"Tags": [t for t in row.get("Tags") or [] if t not in (self.ready_tag, self.blocking_tag)]
                    + [self.ready_tag]}
        for source in self._other_versions(row):
            self._edit(source, self._lock(source, {self.blocking_tag}, self.ready_tag), "ready")
        self._edit(row, {**want, **self._description(row)}, "ready")
        if not self.dry_run and not self._ready(row):  # replaced while we were at it
            self._hide(row, "it changed")

    def _show_series(self, row: dict) -> None:
        if self.ready_tag in (row.get("Tags") or []):
            return
        title = self.r.paths.title(row.get("Path"))
        if self._busy(title):
            return
        self._edit(row, {"Tags": [*(row.get("Tags") or []), self.ready_tag]}, "every episode is accounted for")
        # An import may have started since we looked. Its script writes the marker first and takes the tag off
        # second, so either it comes after us and does that itself, or the marker is here to be seen now.
        if not self.dry_run and (self._busy(title) or self._new_episode(row)):
            self._hide(row, "something arrived meanwhile")

    def _busy(self, title: str | None) -> bool:
        return any(self._holds(m, title) for m in self._markers().values())

    def _holds(self, marker: dict, title: str | None) -> bool:
        """This import keeps this series hidden."""
        return not marker["stale"] and (marker["unreadable"] or marker["folder"] == title and not self._landed(marker))

    def _new_episode(self, series: dict) -> bool:
        rows = self.jf.items(ParentId=series["Id"], IncludeItemTypes="Episode", Fields="Path,Tags")
        return any(r.get("LocationType") != "Virtual" and not {self.ready_tag, self.blocking_tag} & set(r.get("Tags") or [])
                   for r in rows)

    def _landed(self, marker: dict) -> bool:
        """The file is on disk and Jellyfin has an item for it, which by now carries the right tag."""
        title = marker["destination"]
        return bool(title) and title in self.known and (self.r.root / title).is_file()

    def _clear_markers(self, markers: dict[Path, dict]) -> None:
        for path, marker in markers.items():
            landed = self._landed(marker)
            if landed or marker["stale"]:
                name = marker["destination"] or path.name
                self.changes.append(f"import of {name}: " + ("finished" if landed else "gave up waiting for it"))
                if not self.dry_run:
                    with self._housekeeping("an old import marker"):
                        path.unlink(missing_ok=True)

    # ---------- taking it all back ----------

    def undo(self) -> list[str]:
        if on := self.r.viewers.levels():
            names = {key(u["Id"]): u["Name"] for u in self.jf.users()}
            raise ValueError("clean audio is still on for " + ", ".join(names.get(u, u) for u in on)
                             + ". Use remove for each of them first")
        ours, tags = set(self._our_locks()), (self.ready_tag, self.blocking_tag)
        rows = {key(r["Id"]): r for r in self.jf.items(IncludeItemTypes="Movie,Series,Season,Episode,BoxSet", Fields=FIELDS)}
        for row in list(rows.values()):
            if row["Type"] in ("Movie", "Episode"):
                rows.update((key(s["Id"]), s) for s in self._other_versions(row) if key(s["Id"]) not in rows)
        for row in [r for tag in tags for r in self.jf.items(Tags=tag, Fields=FIELDS)]:
            if key(row["Id"]) not in rows and self.r.paths.title(row.get("Path")):
                rows[key(row["Id"])] = row
        # A series first: while its episodes are still locked, Jellyfin doesn't copy the change to them.
        for row in sorted(rows.values(), key=lambda r: r["Type"] != "Series"):
            want = {"Tags": [t for t in row.get("Tags") or [] if t not in tags]}
            if key(row["Id"]) in ours:
                want["LockedFields"] = [f for f in row.get("LockedFields") or [] if f != "Tags"]
            if row["Type"] in ("Movie", "Episode") and (plain := self._plain(row)) != (row.get("Overview") or ""):
                want["Overview"] = plain
            if self._edit(row, want, "uninstall"):
                ours.discard(key(row["Id"]))
        for row in {key(r["Id"]): r for tag in tags for r in self.jf.items(Tags=tag, Fields=FIELDS)}.values():
            if key(row["Id"]) not in rows:
                self.changes.append(f"note: {row.get('Path') or row.get('Name')} keeps its tag. It's outside the film and "
                                    "series folders, so someone put it there by hand")
            elif not self.dry_run:
                self.problems.append(f"{row.get('Path') or row.get('Name')} has a tag again: is a reconcile loop or timer "
                                     "still running, or does another job add it?")
        if not self.dry_run:
            write_json(self.r.locks, sorted(ours & rows.keys()))
        with self._housekeeping("the heartbeat"):
            path = self.r.state / "jellyfin" / "heartbeat.json"
            if path.exists() and (ago := self.started - path.stat().st_mtime) < 180:
                self.changes.append(f"note: reconcile last ran {ago:.0f} s ago. If its loop or timer is still on, it puts "
                                    "all of this back")
        self.r.last_problems = list(dict.fromkeys(self.problems))
        return self.changes

    # ---------- the warning line ----------

    def _plain(self, row: dict) -> str:
        """The description without our line."""
        line = re.escape(self.r.config["warning"]["text"]).replace(re.escape("{rate}"), r"[\d.,]+")
        return re.sub(r"\A(?:" + line + r"\s*)+", "", row.get("Overview") or "")

    def _description(self, row: dict) -> dict:
        """Put the very-sweary line on top of the description, once, or take an old one off."""
        text = row.get("Overview") or ""
        template = self.r.config["warning"]["text"]
        plain = self._plain(row)
        titles = self._titles(row)
        try:
            record = self.r.ready.store.load(titles[0]) if titles[0] else None
        except (ValueError, OSError):
            record = None
        if record and record.status == READY and record.very_sweary and record.duration > 0:
            rate = max(1, round(len(record.removed) / (record.duration / 60)))
            plain = template.format(rate=rate) + (f"\n\n{plain}" if plain else "")
        return {"Overview": plain} if plain != text else {}


def _paths(row: dict) -> list[str]:
    """The item's own file and every other version of it."""
    if row["Type"] not in ("Movie", "Episode"):
        return [row["Path"]] if row.get("Path") else []
    return list(dict.fromkeys(p for p in [row.get("Path"), *(s.get("Path") for s in row.get("MediaSources") or [])] if p))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
