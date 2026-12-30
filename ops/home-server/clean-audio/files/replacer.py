"""Replaces a library file without ever being without a complete copy.

    writing   the new file is being written under a hidden temporary name on the library's drive
    verified  compared with the original, read back from the drive
    linked    the original also has a name in the holding folder, unless a download still shares its storage
    saving    the caller is saving its record of the new file
    recorded  that record is saved; from here a crash is finished, before it is undone
    swapped   the new file has the title's name. hold_hours later it is read once more, and only then does the
              original go
Each state is written to <state_dir>/jobs/ on the system disk before the step it allows. recover() goes by what is
really on the drive, and uses the state only where the drive can't tell.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import tempfile
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator, Sequence

from contract.interfaces import Addition, Downloads, DriveTrouble, ReplaceResult
from contract.record import NOTHING, RELEASED, Fingerprint, Store, write_json

from . import mux
from .compare import AVI, CONTAINERS, compare, label, ours, probe
from .downloads import DownloadsError, Gone, NoDownloads
from .drive import Drive
from .tools import DRIVE_ERRNOS, ToolFailed, fingerprint_from_disk, forget, fsync_path

WRITING, VERIFIED, LINKED, SAVING, RECORDED, SWAPPED = "writing", "verified", "linked", "saving", "recorded", "swapped"


class Refused(Exception):
    """This title wasn't changed, and trying again won't help until something about it changes."""


class Active(Exception):
    """Another run is using the state folder."""


class Job(dict):
    """A journal entry. Paths are strings, fingerprints are dictionaries."""
    __getattr__ = dict.get

    @property
    def output_mark(self) -> Fingerprint | None:
        return Fingerprint(**self["output"]) if self.get("output") else None

    @property
    def source_mark(self) -> Fingerprint:
        return Fingerprint(**self["expected"])


def _mark(f: Fingerprint) -> dict:
    return {"size": f.size, "sampled": f.sampled, "sha256": f.sha256}


def _inode(path: str | Path | None) -> int | None:
    """Without the device number, which can change when a USB drive is mounted again."""
    try:
        return os.stat(path).st_ino if path else None
    except FileNotFoundError:
        return None


class SafeReplacer:
    """Implements contract.interfaces.Replacer. `on_step` is called after each step; the crash tests use it."""

    def __init__(self, config: dict, downloads: Downloads | None = None, *, drive: Drive | None = None,
                 on_step: Callable[[str], None] = lambda name: None, clock: Callable[[], float] = time.time):
        self.library = Path(config["library_root"])
        if not config["holding_dir"]:
            raise Refused("holding_dir isn't set: it must be on the library's drive, outside the library")
        self.holding = Path(config["holding_dir"])
        self.state = Path(config["state_dir"])
        self.jobs = self.state / "jobs"
        self.hold_seconds = config["files"]["hold_hours"] * 3600
        self.codes = sorted({*mux.CODES, *(level["code"] for level in config["levels"].values())})
        self.downloads = downloads or NoDownloads()
        self.drive = drive or Drive(config, clock=clock)
        self.step, self.clock = on_step, clock
        a, b = self.library.resolve(), self.holding.resolve()
        if a == b or a in b.parents or b in a.parents:
            raise Refused("the holding folder must be outside the library, and the library outside it")

    # ---------- the journal ----------

    @contextmanager
    def _lock(self) -> Iterator[None]:
        self.jobs.mkdir(parents=True, exist_ok=True)
        with open(self.jobs / ".lock", "w") as fh:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Active("another clean-audio job is replacing files") from None
            yield

    def _save(self, job: Job, state: str | None = None) -> None:
        if state:
            job["state"] = state
        write_json(self.jobs / f"{job.id}.json", dict(job))

    def _forget(self, job: Job) -> None:
        (self.jobs / f"{job.id}.json").unlink(missing_ok=True)
        fsync_path(self.jobs)

    def pending(self) -> list[Job]:
        found = [Job(json.loads(p.read_text(encoding="utf-8"))) for p in self.jobs.glob("[!.]*.json")]
        return sorted(found, key=lambda j: j.started)

    # ---------- trouble ----------

    @contextmanager
    def _watching(self) -> Iterator[None]:
        """Turns any sign of a failing drive into DriveTrouble, which stops the whole run."""
        try:
            yield
        except DriveTrouble:
            raise
        except Exception as exc:
            gone = self.drive.failing()
            if gone or getattr(exc, "drive", False) or isinstance(exc, OSError) and exc.errno in DRIVE_ERRNOS:
                raise self.drive.trouble("; ".join([*gone, f"{type(exc).__name__}: {exc}"])) from exc
            raise

    def _still_there(self) -> None:
        if gone := self.drive.identity():
            raise self.drive.trouble("; ".join(gone))

    # ---------- replace ----------

    def replace(self, source: Path, additions: Sequence[Addition], expected: Fingerprint,
                before_rename: Callable[[Path, Fingerprint], None], dry_run: bool = True) -> ReplaceResult:
        """A dry run writes and checks the new file in the holding folder, then throws it away. It says exactly
        what a real run would find, and never touches the library.

        Our own earlier clean tracks with the same language code are replaced, not doubled."""
        if not additions:
            raise Refused("nothing to add")
        return self._rewrite(Path(source).absolute(), additions, expected, before_rename, dry_run,
                             {a.language for a in additions})

    def strip(self, source: Path, codes: Sequence[str] | None = None, dry_run: bool = True) -> ReplaceResult:
        """Undo: the same file without our clean tracks, by the same safe path."""
        source = Path(source).absolute()
        return self._rewrite(source, [], Fingerprint.of(source), lambda path, output: None, dry_run,
                             set(codes or self.codes))

    def _rewrite(self, source: Path, additions: Sequence[Addition], expected: Fingerprint, before_rename,
                 dry_run: bool, codes: set[str]) -> ReplaceResult:
        with self._lock(), self._watching():
            earlier = [j for j in self.pending() if source in (Path(j.source), Path(j.final))]
            if any(j.state != SWAPPED for j in earlier):
                raise Refused(f"an interrupted job for {source.name} comes first: run recover")
            self.drive.check(self._room(source, additions))
            before = self._suitable(source, expected)
            job = Job(id=uuid.uuid4().hex[:12], state=WRITING, dry=dry_run, started=self.clock(), source=str(source),
                      final=str(source.with_suffix(".mkv") if CONTAINERS[source.suffix.lower()] == AVI else source),
                      expected=_mark(expected), source_ino=before.st_ino, supersedes=[j.id for j in earlier])
            job["temp"] = str((self.holding if dry_run else source.parent) / f".clean-audio-{job.id}.tmp")
            # A linked .avi must not replace an .mkv that has nothing to do with it.
            if job.final != job.source and os.path.lexists(job.final):
                raise Refused(f"{Path(job.final).name} already exists next to the AVI")
            self._holding_folder()
            self._save(job)
            try:
                return self._run(job, before, additions, before_rename, codes)
            except BaseException:
                # Undo only what certainly hasn't happened yet, and only on a drive that is really there.
                if not job.renaming and not self.drive.identity():
                    try:
                        self._undo(job)
                    except OSError:
                        pass  # recover() does it later
                raise

    def _room(self, source: Path, additions: Sequence[Addition]) -> int:
        size = os.stat(source).st_size + sum(os.stat(a.path).st_size for a in additions)
        return size + size // 50  # packaging around the added tracks

    def _suitable(self, source: Path, expected: Fingerprint) -> os.stat_result:
        if source.suffix.lower() not in CONTAINERS:
            raise Refused(f"can't rewrite {source.suffix} files")
        if source.is_symlink() or not source.is_file():
            raise Refused(f"{source} isn't an ordinary file")
        if self.library.resolve() not in source.resolve().parents:
            raise Refused(f"{source} isn't in the library")
        before = os.stat(source)
        if not expected.matches(source):
            raise Refused(f"{source.name} is no longer the file that was processed")
        return before

    def _holding_folder(self) -> None:
        if not self.holding.exists():
            self.holding.mkdir(mode=0o750)
            fsync_path(self.holding.parent)
        if os.stat(self.holding).st_dev != os.stat(self.library).st_dev:
            raise Refused("the holding folder isn't on the library's drive, so the original can't be linked there")

    def _run(self, job: Job, before: os.stat_result, additions, before_rename, codes) -> ReplaceResult:
        source, final, temp = Path(job.source), Path(job.final), Path(job.temp)
        kind = mux.target_kind(source)
        (self.state / "work").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="mux-", dir=self.state / "work") as folder:
            work = Path(folder)
            old = probe(source)
            same_code = [n for n, s in enumerate(old.streams) if s.get("tags", {}).get("language") in codes]
            dropped = [n for n in same_code if ours(old.streams[n], self.codes)]
            if foreign := [label(old.streams[n], n) for n in same_code if n not in dropped]:
                if additions:
                    raise Refused(f"the original already uses this language code: {', '.join(foreign)}")
            if not additions and not dropped:
                raise Refused("there are no clean tracks to strip")
            prepared = [mux.prepare(a, kind, work, n) for n, a in enumerate(additions)]
            self.step("prepared")
            mux.write(old, additions, prepared, temp, kind, dropped, work)
            self.step("written")
            self._copy_owner(before, source, temp)
            # First what the kernel believes it wrote, then what the drive gives back.
            meant = Fingerprint.of(temp, full=True)
            forget(temp)
            self.step("synced")
            result = compare(source, temp, dropped, new_kind=kind)
            differences = result.differences + mux.check_additions(result, additions, prepared)
            del result
        self.step("compared")
        if differences:
            self._undo(job)
            return ReplaceResult(source, job.source_mark, None, job.dry, differences)
        output = fingerprint_from_disk(temp)
        if output != meant:
            raise self.drive.trouble(f"the drive gave back something else than was written for {source.name}")
        original = fingerprint_from_disk(source)  # its full hash decides, a day later, whether it may be put back
        if original.sampled != job.source_mark.sampled or job.source_mark.sha256 not in (None, original.sha256):
            raise Refused(f"{source.name} changed while it was being rewritten")
        stat = os.stat(temp)
        job.update(output=_mark(output), expected=_mark(original), output_ino=stat.st_ino, output_mtime=stat.st_mtime_ns)
        self._save(job, VERIFIED)
        self.step("verified")
        if job.dry:
            self._undo(job)
            return ReplaceResult(final, output, None, True)

        self.drive.check(None)  # writing a whole film is when a weak drive drops off
        self._link(job)
        self.step("linked")
        self._save(job, SAVING)
        self.step("saving")
        before_rename(final, output)
        self._save(job, RECORDED)
        self.step("recorded")
        self._still_there()
        self._unchanged(job, before)
        job["renaming"] = True  # in memory only: after this, leave everything to recover()
        self._place(job)
        self._swapped(job)
        return ReplaceResult(final, output, Path(job.held) if job.held else None, False)

    def _copy_owner(self, before: os.stat_result, source: Path, temp: Path) -> None:
        """Same owner, group, mode and access list as the original, as far as this user may.

        The modified time is deliberately new: Jellyfin rereads a file's tracks only when that time changes."""
        for owner, group in ((before.st_uid, before.st_gid), (-1, before.st_gid)):
            try:
                os.chown(temp, owner, group)
                break
            except PermissionError:
                pass
        os.chmod(temp, before.st_mode & 0o7777)
        for name in os.listxattr(source):
            if name.startswith(("user.", "system.posix_acl_access")):
                try:
                    os.setxattr(temp, name, os.getxattr(source, name))
                except OSError:
                    pass

    def _link(self, job: Job) -> None:
        source = Path(job.source)
        try:
            job["torrent"] = self.downloads.copy_of(source)
        except Exception:
            job["torrent"] = None  # can't tell, so keep our own link; finish_held asks again
        if job.torrent and os.stat(source).st_nlink > 1:
            self._save(job, LINKED)
            return
        name = source.name.encode()[-200:].decode(errors="ignore")
        job["held"] = str(self.holding / f"{job.id}-{name}")
        self._save(job)
        self.step("link planned")
        os.link(source, job.held)
        self.step("link made")
        fsync_path(self.holding)
        if _inode(job.held) != job.source_ino:
            raise Refused(f"{source.name} was replaced while it was being linked")
        self._save(job, LINKED)

    def _unchanged(self, job: Job, before: os.stat_result) -> None:
        """Right before the rename. An upgrade that lands in the microseconds after this check would be lost."""
        source = Path(job.source)
        same = job.source_mark.matches(source)
        try:
            now = os.stat(source)
        except FileNotFoundError:
            now = None
        if not same or now is None or (now.st_ino, now.st_size, now.st_mtime_ns) != (
                before.st_ino, before.st_size, before.st_mtime_ns):
            raise Refused(f"{source.name} was replaced while it was being processed, so the newer file stays")
        if job.held and _inode(job.held) != before.st_ino or not job.held and now.st_nlink < 2:
            raise Refused(f"the second copy of {source.name} is gone")

    def _place(self, job: Job) -> None:
        """The swap. For an AVI the new .mkv appears first, then the .avi goes."""
        if job.final == job.source:
            os.replace(job.temp, job.final)
            self.step("renamed")
        else:
            os.link(job.temp, job.final)  # unlike a rename, this never overwrites
            self.step("mkv linked")
            fsync_path(Path(job.final).parent)
            os.unlink(job.temp)
            self.step("temp gone")
            os.unlink(job.source)
            self.step("avi gone")
        fsync_path(Path(job.final).parent)
        self.step("folder synced")

    def _swapped(self, job: Job) -> None:
        job["swapped_at"] = self.clock()
        self._save(job, SWAPPED)
        self.step("swapped")

    def _undo(self, job: Job) -> bool:
        """Back to only the original. False if another file has taken its place, so our link has to stay until
        finish_held has judged that file, as it does when a title is upgraded after the swap."""
        Path(job.temp).unlink(missing_ok=True)
        if job.held and _inode(job.held) is not None:
            if _inode(job.source) != _inode(job.held):
                job["output"] = job.output or _mark(Fingerprint(-1, ""))
                self._swapped(job)
                return False
            os.unlink(job.held)
            fsync_path(self.holding)
        self._forget(job)
        return True

    # ---------- after a crash ----------

    def recover(self, dry_run: bool = True) -> list[str]:
        out = []
        with self._lock(), self._watching():
            jobs = [j for j in self.pending() if j.state != SWAPPED]
            if jobs or not dry_run:
                self.drive.check(None)
            for job in jobs:
                out.append(self._recover(job, dry_run))
            work = self.state / "work"
            if not dry_run and work.exists():
                for left in work.glob("mux-*"):
                    shutil.rmtree(left, ignore_errors=True)
        return out

    def _recover(self, job: Job, dry_run: bool) -> str:
        name, final, source = Path(job.source).name, Path(job.final), Path(job.source)
        would = "would be " if dry_run else ""
        output = job.output_mark
        if job.state == RECORDED:
            placed = output.matches(final) and _inode(final) == job.output_ino
            intact = job.source_mark.matches(source)
            room = final == source or not os.path.lexists(final)
            safe = intact and os.stat(source).st_nlink > 1  # the original has another name to live on under
            if placed or safe and room and self._good(job.temp, output):
                if not dry_run:
                    if not placed:
                        self._place(job)
                    elif final != source:
                        Path(job.temp).unlink(missing_ok=True)
                        if safe:
                            os.unlink(source)
                    fsync_path(final.parent)
                    self._swapped(job)
                return f"{name}: {would}finished, the new file is complete"
        if dry_run:
            return f"{name}: would be undone, the original stays"
        if self._undo(job):
            return f"{name}: undone, the original stays"
        return f"{name}: the original isn't in the library any more; its copy stays in the holding folder for now"

    @staticmethod
    def _good(path: str | Path, mark: Fingerprint | None) -> bool:
        """Read in full, from the drive."""
        return bool(mark) and os.path.exists(path) and fingerprint_from_disk(path) == mark

    # ---------- a day later ----------

    def finish_held(self, now: float | None = None, dry_run: bool = True) -> list[str]:
        """Read every new file once more, then let its original go. Says what it did, or would do."""
        now = self.clock() if now is None else now
        out = []
        with self._lock(), self._watching():
            jobs = [j for j in self.pending() if j.state == SWAPPED]
            covered = {i for j in self.pending() for i in j.supersedes or ()}
            due = [j for j in jobs if j.id not in covered and not j.checked and now - j.swapped_at >= self.hold_seconds]
            if not due and not any(j.checked for j in jobs):
                return out
            self.drive.check(None)
            for job in due:
                out.append(f"{Path(job.final).name}: {self._judge(job, dry_run)}")
            out += self._torrents(dry_run)
        return out

    def _chain(self, job: Job) -> list[Job]:
        """This job and the earlier rewrites of the same title that it replaced."""
        known = {j.id: j for j in self.pending()}
        found, todo = [job], list(job.supersedes or ())
        while todo:
            if earlier := known.get(todo.pop()):
                found.append(earlier)
                todo += earlier.supersedes or ()
        return found

    def _judge(self, job: Job, dry_run: bool) -> str:
        final, source, output = Path(job.final), Path(job.source), job.output_mark
        would = "would let the original go" if dry_run else "the original has gone"
        here = final if final.exists() else self._moved(job) or (source if source.exists() else None)
        if here is None:
            return ("the new file is missing. It may have been deleted on purpose, so nothing was put back. "
                    + (f"The original is kept: use restore or discard with {job.id}" if job.held else
                       "The original is still with its torrent" if job.torrent else "There is no other copy"))
        stat = os.stat(here)
        if stat.st_ino == job.output_ino:
            if fingerprint_from_disk(here) == output:
                if not dry_run:
                    self._let_go(job, here)
                return f"read back in full and correct; {would}"
            if (stat.st_size, stat.st_mtime_ns) != (output.size, job.output_mtime):
                return f"someone changed the new file. The original is kept: use restore or discard with {job.id}"
            if dry_run:
                return "the new file is damaged; would put the original back and stop"
            fate = ("the original is back in its place" if self._put_back(job, here) else
                    "the original is with its torrent, which stays" if job.torrent else
                    "the original couldn't be put back; look in the holding folder")
            raise self.drive.trouble(f"{here.name} no longer reads back as it was written; {fate}")
        if _inode(source) == job.source_ino:  # an interrupted job whose original came back
            if not dry_run:
                self._drop_link(job)
                self._forget(job)
            return "the original is in the library; its extra link isn't needed"
        # Another file: Sonarr or Radarr brought in an upgrade, and would have deleted the old file itself.
        if problem := self._unreadable(here, job):
            return f"another file has taken its place, but {problem}. The original is kept: {job.id}"
        if not dry_run:
            for j in self._chain(job):
                self._drop_link(j)
                j["checked"] = j["replaced"] = True
                self._save(j)
        return f"a newer file has taken its place and reads well; {would}"

    def _moved(self, job: Job) -> Path | None:
        """Renamed inside its folder, such as by Sonarr."""
        try:
            with os.scandir(Path(job.final).parent) as entries:
                return next((Path(e.path) for e in entries
                             if e.is_file(follow_symlinks=False) and e.inode() == job.output_ino), None)
        except FileNotFoundError:
            return None

    def _unreadable(self, path: Path, job: Job) -> str | None:
        try:
            info = probe(path)
            fingerprint_from_disk(path)
        except (ToolFailed, ValueError) as exc:
            return f"it can't be read ({str(exc)[:100]})"
        kinds = {s["codec_type"] for s in info.streams}
        return None if {"audio", "video"} <= kinds else "it has no picture or no sound"

    def _drop_link(self, job: Job) -> None:
        if job.held:
            Path(job.held).unlink(missing_ok=True)
            fsync_path(self.holding)
            self.step("held link gone")

    def _let_go(self, job: Job, here: Path) -> None:
        for j in self._chain(job):
            j.update(final=str(here), output=job.output, output_ino=job.output_ino, output_mtime=job.output_mtime)
            if j.held and _inode(j.held) is not None:
                try:  # qBittorrent may have been away when the title was rewritten
                    j["torrent"] = j.torrent or self.downloads.copy_of(Path(j.held))
                except Exception:
                    self._save(j)
                    if os.stat(j.held).st_nlink > 1:  # something shares it: keep the link until we can ask
                        continue
            # Written down first: once the original is gone, this job must not judge again.
            j["checked"] = True
            self._save(j)
            self.step("checked")
            self._drop_link(j)
            if not j.torrent:
                self._forget(j)

    def _put_back(self, job: Job, here: Path) -> bool:
        if not job.held or not self._good(job.held, job.source_mark):
            return False
        source = Path(job.source)
        if source == here:
            temp = Path(job.temp)
            temp.unlink(missing_ok=True)
            os.link(job.held, temp)
            os.replace(temp, source)
        elif _inode(source) in (None, job.source_ino):
            if not source.exists():
                os.link(job.held, source)
                fsync_path(source.parent)
            os.unlink(here)
        else:
            return False
        fsync_path(source.parent)
        self._drop_link(job)
        self._forget(job)
        return True

    # ---------- torrents ----------

    def _torrents(self, dry_run: bool) -> list[str]:
        """Remove a finished torrent once every title in it has been rewritten and checked."""
        out, jobs = [], self.pending()
        covered = {i for j in jobs for i in j.supersedes or ()}
        jobs = [j for j in jobs if j.id not in covered]
        if not dry_run:
            for j in jobs:
                if j.checked:  # a crash may have left the link
                    self._drop_link(j)
        for torrent in sorted({j.torrent for j in jobs if j.checked and j.torrent}):
            mine = [j for j in jobs if j.torrent == torrent]
            try:
                for j in mine:  # upgraded or deleted since our check
                    if j.checked and _inode(j.final) != j.output_ino:
                        j["replaced"] = True
                if all(j.checked and j.replaced for j in mine):
                    out.append(f"torrent {torrent[:8]} is left alone: its titles were replaced by newer files, not by us")
                    if not dry_run:
                        for j in mine:
                            self._forget(j)
                    continue
                if why := self._must_stay(torrent, mine):
                    out.append(f"torrent {torrent[:8]} stays: {why}")
                    continue
                if not dry_run:
                    self.downloads.remove(torrent)
                    self.step("torrent removed")
            except Gone:
                pass
            except DownloadsError as exc:
                out.append(f"torrent {torrent[:8]} stays: {exc}")
                continue
            out.append(f"torrent {torrent[:8]} {'would be' if dry_run else 'is'} removed: "
                       "its titles are rewritten and checked")
            if not dry_run:
                for j in mine:
                    self._forget(j)
        for j in jobs:  # upgraded titles without a torrent have nothing left to wait for
            if j.checked and not j.torrent and not dry_run:
                self._drop_link(j)
                self._forget(j)
        return out

    def _must_stay(self, torrent: str, mine: list[Job]) -> str | None:
        if waiting := [j for j in mine if not j.checked]:
            return f"{len(waiting)} of its titles are still in their first day"
        for j in mine:
            if not j.replaced and not j.output_mark.matches(j.final):
                return f"{Path(j.final).name} has changed since it was checked"
        if not self.downloads.finished_seeding(torrent):
            return "it is still seeding"
        done = {j.source_ino for j in mine} | self._settled()
        for path in self._files_of(torrent):
            if path.suffix.lower() not in VIDEO or re.search(r"\bsample\b", str(path), re.I):
                continue
            try:
                stat = os.stat(path)
            except FileNotFoundError:
                continue
            if stat.st_ino not in done:
                return (f"{path.name} is a library file that hasn't been rewritten" if stat.st_nlink > 1 else
                        f"{path.name} isn't in the library, so this would be the only copy")
        return None

    def _files_of(self, torrent: str) -> list[Path]:
        listing = getattr(self.downloads, "files_of", None)
        return listing(torrent) if listing else []

    def _settled(self) -> set[int]:
        """Library files that need no rewrite, so they never will be."""
        found = set()
        for record in Store(self.state).all():
            path = self.library / record.title
            if record.status in (NOTHING, RELEASED) and record.output and record.output.matches(path):
                found.add(_inode(path))
        return found

    # ---------- the owner decides ----------

    def decide(self, job_id: str, keep_original: bool, dry_run: bool = True) -> str:
        """For what finish_held reports and won't settle by itself: put the original back, or let it go."""
        with self._lock(), self._watching():
            job = next((j for j in self.pending() if j.id == job_id and j.state == SWAPPED), None)
            if job is None or not job.held:
                raise Refused(f"no held original with the id {job_id}")
            self.drive.check(None)
            source, final = Path(job.source), Path(job.final)
            if keep_original:
                if not self._good(job.held, job.source_mark):
                    raise Refused("the held original doesn't read back correctly")
                if source.exists() and _inode(source) != job.output_ino:
                    raise Refused(f"another file is at {source}; move it away first")
                if not dry_run:
                    source.parent.mkdir(parents=True, exist_ok=True)
                    if source.exists():
                        self._put_back(job, source)
                    else:
                        os.link(job.held, source)
                        fsync_path(source.parent)
                        if final != source and _inode(final) == job.output_ino:
                            os.unlink(final)
                        self._drop_link(job)
                        self._forget(job)
                return f"{'would put' if dry_run else 'put'} the original back at {source}"
            if not dry_run:
                self._drop_link(job)
                self._forget(job)
            return f"{'would delete' if dry_run else 'deleted'} the held original of {source.name}"


VIDEO = {".mkv", ".mp4", ".m4v", ".avi", ".ts", ".m2ts", ".mov", ".wmv", ".webm", ".mpg", ".mpeg", ".iso", ".vob"}
