"""Helpers for the container tests: the pinned images, throwaway containers, generated media, a viewer's eyes.

Everything started here has a random name, a loopback port and a temporary folder, and is removed again.
"""
from __future__ import annotations

import atexit
import functools
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator

from contract import media
from contract.config import load_config
from contract.record import READY, Fingerprint, Store, TitleRecord

from .api import Jellyfin, JellyfinError, key
from .releaser import Releaser

HOME_SERVER = Path(__file__).resolve().parents[2]
ARR_SCRIPT = Path(__file__).parent / "arr" / "clean-audio-import.sh"
PASSWORD = "throwaway"


def pinned_image(compose: str, name: str) -> str:
    """The image reference in a compose file of this repo, so tests always follow the deployed version."""
    text = (HOME_SERVER / compose).read_text(encoding="utf-8")
    found = set(re.findall(rf"^\s*image:\s*(\S*{name}@sha256:[0-9a-f]{{64}})\s*$", text, re.M))
    if len(found) != 1:
        raise AssertionError(f"expected one pinned {name} image in {compose}, found {sorted(found)}")
    return found.pop()


def docker(*args: object, check: bool = True, timeout: float = 120) -> subprocess.CompletedProcess:
    done = subprocess.run(["docker", *map(str, args)], capture_output=True, text=True, timeout=timeout)
    if check and done.returncode:
        raise RuntimeError(f"docker {args[0]} failed: {done.stderr.strip()[-600:]}")
    return done


@functools.lru_cache(maxsize=None)
def _missing(image: str | None) -> str | None:
    if not shutil.which("docker") or docker("info", check=False).returncode:
        return "no Docker daemon"
    if image and docker("image", "inspect", image, check=False).returncode:
        pulled = docker("pull", image, check=False, timeout=900)
        if pulled.returncode:
            return f"can't pull {image}: {pulled.stderr.strip()[-200:]}"
    return None


def need_docker(image: str | None = None) -> None:
    if reason := _missing(image):
        print(f"\nSKIPPED, NOT TESTED: {reason}", file=sys.stderr)
        raise unittest.SkipTest(reason)


def wait(what: str, probe: Callable[[], Any], timeout: float = 60, every: float = 0.25) -> Any:
    """Poll until `probe` returns something true. Connection errors count as not yet."""
    end, last = time.monotonic() + timeout, None
    while time.monotonic() < end:
        try:
            if value := probe():
                return value
        except JellyfinError as exc:
            last = exc
        time.sleep(every)
    raise AssertionError(f"timed out waiting for {what}" + (f" ({last})" if last else ""))


@functools.lru_cache(maxsize=None)
def _clip(suffix: str, repeat: int) -> Path:
    folder = Path(tempfile.mkdtemp(prefix="clean-audio-clip-"))
    atexit.register(shutil.rmtree, folder, ignore_errors=True)
    path = folder / f"clip{suffix}"
    media.make_clip(path, ["We should look at the garden today.", "What the banana are you doing?"] * repeat)
    return path


def video(path: Path, clean: str | None = "mis", seconds: float | None = None, repeat: int = 1) -> Path:
    """A generated clip, with a clean audio and subtitle track in that language code when `clean` is set.

    Each file differs (a random tag), so no two share a fingerprint. Written beside the target and renamed, as
    the arr apps and the job both do. `seconds` makes a longer, silent-ish file instead.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{uuid.uuid4().hex}{path.suffix}.part")
    form = {".mkv": "matroska", ".mp4": "mp4"}[path.suffix]
    unique = ["-metadata", f"comment={uuid.uuid4().hex}", "-f", form, tmp]
    if seconds:
        media.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size=160x90:rate=5:duration={seconds}",
                   "-f", "lavfi", "-i", f"sine=220:duration={seconds}", "-c:v", "libx264", "-preset", "ultrafast",
                   "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "32k", "-metadata:s:a:0", "language=eng", *unique])
    else:
        source = _clip(path.suffix, repeat)
        streams = media.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of",
                             "default=nk=1:nw=1", source]).stdout.decode().split()
        extra: list[object] = []
        if clean:
            a, s = streams.count("audio"), streams.count("subtitle")
            extra = ["-map", "0:a:0", "-map", "0:s:0", f"-metadata:s:a:{a}", f"language={clean}",
                     f"-metadata:s:a:{a}", "title=Clean", f"-disposition:a:{a}", "0",
                     f"-metadata:s:s:{s}", f"language={clean}", f"-metadata:s:s:{s}", "title=Clean",
                     f"-disposition:s:{s}", "0"]
        media.run(["ffmpeg", "-v", "error", "-y", "-i", source, "-map", "0", *extra, "-c", "copy", *unique])
    os.replace(tmp, path)
    return path


class Container:
    """One throwaway container. Ports are published on 127.0.0.1 only."""

    def __init__(self, image: str, port: int | None, *options: object, command: list[str] | None = None):
        self.name = f"clean-audio-test-{uuid.uuid4().hex[:12]}"
        self._port = port
        docker("run", "-d", "--name", self.name, *(["-p", f"127.0.0.1::{port}"] if port else []), *options,
               image, *(command or []))

    @property
    def url(self) -> str:  # the published port changes when the container is started again
        return f"http://127.0.0.1:{docker('port', self.name, self._port).stdout.split(':')[-1].strip()}"

    def stop(self) -> None:
        docker("stop", "-t", "20", self.name)

    def start(self) -> None:
        docker("start", self.name)

    def logs(self) -> str:
        done = docker("logs", self.name, check=False)
        return done.stdout + done.stderr

    def remove(self) -> None:
        docker("rm", "-f", "-v", self.name, check=False)


class Server:
    """The pinned Jellyfin with a Movies and a Shows library, an admin, and a viewer. No internet metadata.

    `library` is the library root on the host; Jellyfin sees it read-only, like at home.
    """

    def __init__(self, monitor_delay: int = 60):
        self.tmp = Path(tempfile.mkdtemp(prefix="clean-audio-jf-"))
        self.library = self.tmp / "library"
        for part in ("movies", "series"):
            (self.library / part / "Library").mkdir(parents=True)
        for part in ("config", "cache"):
            (self.tmp / part).mkdir()
        self.truth: dict[str, int] = {}  # title -> inode of the file that is really finished
        self._arr: Container | None = None
        self.container = Container(
            pinned_image("jellyfin/compose.yaml", "jellyfin"), 8096, "--user", f"{os.getuid()}:{os.getgid()}",
            "-v", f"{self.tmp}/config:/config", "-v", f"{self.tmp}/cache:/cache",
            "-v", f"{self.library}/movies:/media/movies:ro", "-v", f"{self.library}/series:/media/series:ro")
        try:
            self._set_up(monitor_delay)
        except BaseException:
            print(self.container.logs()[-3000:], file=sys.stderr)
            self.close()
            raise

    def _set_up(self, monitor_delay: int) -> None:
        anon = Jellyfin(self.container.url, "")
        self._await_up(anon)
        anon.call("POST", "Startup/Configuration", body={"UICulture": "en-US", "MetadataCountryCode": "US",
                                                         "PreferredMetadataLanguage": "en"})
        anon.get("Startup/User")
        anon.call("POST", "Startup/User", body={"Name": "admin", "Password": PASSWORD})
        anon.call("POST", "Startup/RemoteAccess", body={"EnableRemoteAccess": True})
        anon.call("POST", "Startup/Complete")
        admin = self.login("admin")
        admin.call("POST", "Auth/Keys", {"app": "clean-audio-test"})
        self.key = admin.get("Auth/Keys")["Items"][0]["AccessToken"]
        self.jf = Jellyfin(self.container.url, self.key)
        settings = self.jf.get("System/Configuration")
        settings["LibraryMonitorDelay"] = monitor_delay
        self.jf.call("POST", "System/Configuration", body=settings)
        self.viewer_id = self.jf.call("POST", "Users/New", body={"Name": "viewer", "Password": PASSWORD})["Id"]
        for name, kind, folder in (("Movies", "movies", "movies"), ("Shows", "tvshows", "series")):
            self.jf.call("POST", "Library/VirtualFolders",
                         {"name": name, "collectionType": kind, "refreshLibrary": False},
                         {"LibraryOptions": {"Enabled": True, "EnableRealtimeMonitor": True, "EnableInternetProviders": False,
                                             "SaveLocalMetadata": False, "MetadataSavers": [],
                                             "PathInfos": [{"Path": f"/media/{folder}/Library"}],
                                             "TypeOptions": [{"Type": t, "MetadataFetchers": [], "ImageFetchers": []}
                                                             for t in ("Movie", "Series", "Season", "Episode")]}})
        self.viewer = self.login("viewer")
        self.store = Store(self.tmp / "state")
        (self.tmp / "api-key").write_text(self.key, encoding="utf-8")

    def _await_up(self, client: Jellyfin) -> None:
        wait("Jellyfin to start", lambda: client.get("System/Info/Public").get("Version"), 120)
        wait("the startup screen to go", lambda: client.get("Branding/Configuration") is not None, 60)

    def config(self, **jellyfin: Any) -> dict:
        return load_config(library_root=str(self.library), state_dir=str(self.tmp / "state"), jellyfin={
            "url": self.container.url, "api_key_file": str(self.tmp / "api-key"),
            "path_map": {"/media/movies": "movies", "/media/series": "series"},
            "viewers": {self.viewer_id: "launch"}, **jellyfin})

    def login(self, name: str) -> Jellyfin:
        """A client signed in as this person, the way an app is."""
        client = Jellyfin(self.container.url, "", device=name)
        client.token = client.call("POST", "Users/AuthenticateByName",
                                   body={"Username": name, "Pw": PASSWORD})["AccessToken"]
        return client

    def restart(self) -> None:
        self.container.start()
        self.jf.url = self.viewer.url = self.container.url
        self._await_up(self.jf)

    def scan(self) -> None:
        """Start a library scan and wait for it to finish."""
        def task() -> dict:
            return next(t for t in self.jf.get("ScheduledTasks") if t["Key"] == "RefreshLibrary")
        before = (task().get("LastExecutionResult") or {}).get("EndTimeUtc")
        self.jf.call("POST", "Library/Refresh")
        wait("the library scan", lambda: task()["State"] == "Idle"
             and (task().get("LastExecutionResult") or {}).get("EndTimeUtc") != before, 120)

    def by_path(self) -> dict[str, dict]:
        """Every item, keyed by its path inside the library."""
        rows = self.jf.items(IncludeItemTypes="Movie,Series,Season,Episode", Fields="Path,Tags,Settings,Overview")
        return {r["Path"].removeprefix("/media/"): r for r in rows if r.get("Path")}

    def record(self, title: str, status: str = READY, codes: tuple = ("mis",), **extra: Any) -> TitleRecord:
        """Say that the file as it is now is finished."""
        path = self.library / title
        record = TitleRecord(title=title, kind="episode" if title.startswith("series/") else "film", status=status,
                             version="test", source=Fingerprint.of(path), output=Fingerprint.of(path),
                             clean_codes=list(codes) if status == READY else [], duration=60.0, **extra)
        self.store.save(record)
        return record

    def script(self, title: str) -> subprocess.CompletedProcess:
        """Run the import script for this file inside the pinned Sonarr image, as Sonarr would."""
        shared = self.tmp / "arr"
        if self._arr is None:
            shared.mkdir()
            (self.tmp / "state/imports").mkdir(parents=True, exist_ok=True)
            for name in ("state", "state/imports", "arr"):
                (self.tmp / name).chmod(0o777)
            shutil.copy(ARR_SCRIPT, shared)
            shutil.copy(self.tmp / "api-key", shared / "jellyfin-api-key")
            self._arr = Container(pinned_image("media-arr/compose.yaml", "sonarr"), None, "--network", "host",
                                  "-v", f"{shared}:/clean-audio", "-v", f"{self.tmp}/state/imports:/clean-audio/imports",
                                  "--entrypoint", "sleep", command=["3600"])
        (shared / "clean-audio-import.conf").write_text(
            f"JELLYFIN_URL={self.jf.url}\nAPI_KEY_FILE=/clean-audio/jellyfin-api-key\n"
            "MARKERS=/clean-audio/imports\nMAX_SECONDS=20\n", encoding="utf-8")
        env = self.import_env(title)
        flags = [x for k, v in env.items() for x in ("-e", f"{k}={v}")]
        done = docker("exec", "-u", "1000:1000", *flags, self._arr.name, f"/clean-audio/{ARR_SCRIPT.name}",
                      "/media/downloads/x.mkv", f"/media/{title}", check=False)
        if done.returncode or done.stdout.splitlines()[-1:] != ["[MoveStatus] DeferMove"]:
            raise AssertionError(f"the import would have failed: {done}")
        return done

    @contextmanager
    def watched(self) -> Iterator[list[str]]:
        """Ask for the viewer's lists all the time, and note every title shown whose file isn't finished.
        Yields the list of sightings; also counts the rounds in `self.rounds`."""
        sightings: list[str] = []
        stop, started = threading.Event(), time.monotonic()
        self.rounds, uid = 0, self.viewer_id
        eyes = Jellyfin(self.viewer.url, self.viewer.token, timeout=10, device="viewer")

        def look() -> None:
            queries = [("Items", {"Recursive": True, "IncludeItemTypes": "Movie,Episode"}),
                       ("Items/Latest", {"GroupItems": False}), ("Shows/NextUp", {}), ("UserItems/Resume", {})]
            while not stop.is_set():
                eyes.url = self.viewer.url
                for path, params in queries:
                    try:
                        rows = eyes.get(path, UserId=uid, Fields="Path", Limit=500, **params)
                    except JellyfinError as exc:
                        if exc.status == 401:
                            sightings.append("the watcher was signed out")
                            return
                        time.sleep(0.1)
                        continue
                    for row in rows if isinstance(rows, list) else rows["Items"]:
                        title = (row.get("Path") or "").removeprefix("/media/")
                        try:
                            real = (self.library / title).stat().st_ino
                        except OSError:  # listed, but there is nothing to play
                            continue
                        if row["Type"] in ("Movie", "Episode") and self.truth.get(title) != real:
                            sightings.append(f"{time.monotonic() - started:.2f}s {path}: {title}")
                self.rounds += 1

        thread = threading.Thread(target=look, daemon=True)
        thread.start()
        try:
            yield sightings
            if not self.rounds:
                raise AssertionError("the watcher never completed a round")
        finally:
            stop.set()
            thread.join(30)

    def seen(self, item: dict, viewer: Jellyfin | None = None) -> set[str]:
        """Every place where the viewer can find or open this item. Empty means hidden."""
        viewer = viewer or self.viewer
        wanted, uid = key(item["Id"]), self.viewer_id
        series, parent = item.get("SeriesId") or item["Id"], item.get("SeasonId") or item.get("ParentId")
        lists = {
            "all items": ("Items", {"Recursive": True, "Limit": 1000}),
            "items by type": ("Items", {"Recursive": True, "IncludeItemTypes": item["Type"], "Limit": 1000}),
            "items by id": ("Items", {"Ids": item["Id"]}),
            "item search": ("Items", {"Recursive": True, "SearchTerm": item["Name"], "Limit": 1000}),
            "search hints": ("Search/Hints", {"SearchTerm": item["Name"], "Limit": 1000}),
            "latest": ("Items/Latest", {"GroupItems": False, "Limit": 1000}),
            "latest grouped": ("Items/Latest", {"Limit": 1000}),
            "suggestions": ("Items/Suggestions", {"Limit": 1000}),
            "resume": ("UserItems/Resume", {"Limit": 1000}),
            "next up": ("Shows/NextUp", {"Limit": 1000}),
            "next up, any": ("Shows/NextUp", {"SeriesId": series, "Limit": 1000, "DisableFirstEpisode": False}),
            "upcoming": ("Shows/Upcoming", {"Limit": 1000}),
            "children": ("Items", {"ParentId": parent, "Limit": 1000}),
            "series episodes": (f"Shows/{series}/Episodes", {"Limit": 1000}),
            "series seasons": (f"Shows/{series}/Seasons", {}),
            "episodes from here": (f"Shows/{series}/Episodes", {"StartItemId": item["Id"], "Limit": 1000}),
            "neighbours": (f"Shows/{series}/Episodes", {"AdjacentTo": item["Id"]}),
            "genre and year filters": ("Items", {"Recursive": True, "Filters": "IsUnplayed", "Limit": 1000}),
        }
        viewer.get("Users/Me")  # a 401 below must mean this item, not a lost sign-in
        found = set()
        for name, (path, params) in lists.items():
            try:
                answer = viewer.get(path, UserId=uid, **params)
            except JellyfinError as exc:
                if exc.status not in (400, 401, 403, 404):
                    raise
                continue
            rows = answer if isinstance(answer, list) else answer.get("Items") or answer.get("SearchHints") or []
            if any(key(r["Id"]) == wanted for r in rows):
                found.add(name)
        for name, method, path in (("the item page", "GET", f"Items/{item['Id']}"),
                                   ("playback info", "POST", f"Items/{item['Id']}/PlaybackInfo"),
                                   ("similar", "GET", f"Items/{item['Id']}/Similar"),
                                   ("special features", "GET", f"Items/{item['Id']}/SpecialFeatures")):
            try:
                viewer.call(method, path, {"UserId": uid}, {} if method == "POST" else None)
                found.add(name)
            except JellyfinError as exc:
                if exc.status not in (400, 401, 403, 404):
                    raise
        return found

    def releaser(self, **jellyfin: Any) -> Releaser:
        return Releaser(self.config(**jellyfin))

    def reconcile(self, **jellyfin: Any) -> list[str]:
        releaser = self.releaser(**jellyfin)
        done = releaser.reconcile(dry_run=False)
        if releaser.last_problems:
            raise AssertionError(releaser.last_problems)
        return done

    def finish(self, title: str, code: str = "mis", repeat: int = 1, **extra: Any) -> None:
        """What the job does: a new file with a clean track replaces the old one, and the record describes it."""
        path = video(self.library / title, code, repeat=repeat)
        self.record(title, codes=(code,), **extra)
        self.truth[title] = path.stat().st_ino

    def import_env(self, title: str) -> dict[str, str]:
        """The variables Sonarr or Radarr sets, in lower case as .NET passes them on."""
        path = f"/media/{title}"
        if title.startswith("movies/"):
            return {"radarr_movie_path": str(Path(path).parent), "radarr_destinationpath": path,
                    "radarr_sourcepath": "/media/downloads/x.mkv"}
        return {"sonarr_series_path": "/media/" + "/".join(title.split("/")[:3]), "sonarr_destinationpath": path,
                "sonarr_sourcepath": "/media/downloads/x.mkv"}

    def close(self) -> None:
        if self._arr:
            self._arr.remove()
        self.container.remove()
        shutil.rmtree(self.tmp, ignore_errors=True)
