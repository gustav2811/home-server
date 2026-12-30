"""Replaces a library file without ever being without a complete copy.

    writing   the original gets a second name in the holding folder. Only then is the new file written, under a
              hidden temporary name on the library's drive
    verified  compared with the original, read back from the drive
    saving    the caller is saving its record of the new file
    recorded  that record is saved; from here a crash is finished, before it is undone
    swapped   the new file has the title's name. hold_hours later it is read once more, and only then does the
              original go. If a download shares the original's storage, our link goes right after the swap
Each state is written to <state_dir>/jobs/ on the system disk before the step it allows. recover() goes by what is
really on the drive, and uses the state only where the drive can't tell.

Sonarr, Radarr or a person may put another file under the same name at any moment, and no check can rule out the
moment after it. So no name in the library is ever overwritten or deleted directly. Two names are exchanged, or the
name is first moved aside; then the file that came out is looked at, and if it isn't the expected one it goes back.
A file that has nowhere to go back to is kept in the holding folder.
"""
from __future__ import annotations

import errno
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

from contract.interfaces import Addition, Busy, Downloads, DriveTrouble, ReplaceResult
from contract.record import NOTHING, RELEASED, Fingerprint, Store, write_json

from . import mux
from .compare import (AVI, CONTAINERS, Packets, Probe, compare, extra_subtitles, label, our_title, ours, packets,
                      probe)
from .downloads import DownloadsError, Gone, NoDownloads
from .drive import Drive
from .tools import DRIVE_ERRNOS, ToolFailed, exchange, fingerprint_from_disk, forget, fsync_path, rename_new, run

WRITING, VERIFIED, SAVING, RECORDED, SWAPPED = "writing", "verified", "saving", "recorded", "swapped"


SHORTEST = 0.97  # of the original's length; a newer release may lack a logo or a recap


class Refused(Exception):
    """This title wasn't changed, and trying again won't help until something about it changes."""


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


def _state(path: str | Path) -> list[int]:
    """Changes when anyone writes to the file, or puts another in its place."""
    s = os.stat(path)
    return [s.st_ino, s.st_size, s.st_mtime_ns]


def _state_now(path: str | Path) -> list[int] | None:
    try:
        return _state(path)
    except FileNotFoundError:
        return None


def _uptime() -> list:
    """This start of the computer, and the seconds since, asleep or not. Nobody can set this clock."""
    return [Path("/proc/sys/kernel/random/boot_id").read_text().strip(), time.clock_gettime(time.CLOCK_BOOTTIME)]


def _length(info: Probe, found: dict[int, Packets]) -> float:
    """Seconds with both picture and sound, from the packets that are really there."""
    ends = {kind: max((found.get(s["index"], Packets()).end for s in info.streams if s["codec_type"] == kind), default=0)
            for kind in ("video", "audio")}
    return min(ends.values())


def _inode(path: str | Path | None) -> int | None:
    """Without the device number, which can change when a USB drive is mounted again."""
    try:
        return os.stat(path).st_ino if path else None
    except FileNotFoundError:
        return None


class SafeReplacer:
    """Implements contract.interfaces.Replacer. `on_step` is called after each step; the crash tests use it."""

    def __init__(self, config: dict, downloads: Downloads | None = None, *, drive: Drive | None = None,
                 on_step: Callable[[str], None] = lambda name: None, clock: Callable[[], float] = time.time,
                 uptime: Callable[[], list] | None = None):
        self.library = Path(config["library_root"])
        if not config["holding_dir"]:
            raise Refused("holding_dir isn't set: it must be on the library's drive, outside the library")
        self.holding = Path(config["holding_dir"])
        self.state = Path(config["state_dir"])
        self.jobs = self.state / "jobs"
        self.hold_seconds = config["files"]["hold_hours"] * 3600
        self.codes = sorted({*mux.CODES, *(level["code"] for level in config["levels"].values())})
        keep = config["files"]["keep_subtitles"] or []
        if isinstance(keep, str) or not all(re.fullmatch("[a-z]{3}", str(code)) for code in keep):
            raise Refused(f"files.keep_subtitles is a list of three-letter codes such as [\"eng\"], not {keep!r}")
        self.keep_subtitles = keep
        self.downloads = downloads or NoDownloads()
        self.drive = drive or Drive(config, clock=clock)
        self.step, self.clock = on_step, clock
        self.uptime = uptime or (_uptime if clock is time.time else lambda: ["", clock()])
        self.warning = config["warning"]["text"]
        self.unreadable: list[Path] = []  # journal entries, found by pending()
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
                raise Busy("another clean-audio job is replacing files") from None
            yield

    def _save(self, job: Job, state: str | None = None) -> None:
        if state:
            job["state"] = state
        write_json(self.jobs / f"{job.id}.json", dict(job))

    def _forget(self, job: Job) -> None:
        (self.jobs / f"{job.id}.json").unlink(missing_ok=True)
        fsync_path(self.jobs)

    def pending(self) -> list[Job]:
        found, self.unreadable = [], []
        for p in sorted(self.jobs.glob("[!.]*.json")):
            try:
                job = Job(json.loads(p.read_text(encoding="utf-8")))
                if job.id != p.stem or not all(job.get(k) for k in ("state", "source", "final", "temp", "expected")):
                    raise ValueError
                found.append((job.started, job.id, job))
            except (ValueError, TypeError):
                self.unreadable.append(p)
        return [job for *_, job in sorted(found, key=lambda f: f[:2])]

    def _damaged_entries(self) -> list[str]:
        self.pending()
        return [f"journal entry {p.stem} can't be read, so its title is left as it is. Look at the title and at "
                f"{self.holding}/{p.stem}-*, move back what you need, then use discard with {p.stem}"
                for p in self.unreadable]

    def _allowed(self, dry_run: bool) -> None:
        if not dry_run and not self.drive.configured:
            raise Refused("set files.drive_uuid in the config first, so a wrong or missing drive is noticed")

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

        Our own earlier clean tracks with the same language code are replaced, not doubled. Subtitles in languages
        that files.keep_subtitles doesn't name are left out."""
        if not additions:
            raise Refused("nothing to add")
        if odd := [a.title for a in additions if not our_title(a.title, self.warning)]:
            raise Refused(f"a clean track is called Clean, or has the warning as its name, not {odd[0]!r}: "
                          "a redo or strip has to know it from the film's own tracks")
        return self._rewrite(Path(source).absolute(), additions, expected, before_rename, dry_run,
                             {a.language for a in additions})

    def strip(self, source: Path, codes: Sequence[str] | None = None, dry_run: bool = True) -> ReplaceResult:
        """Undo: the same file without our clean tracks, by the same safe path. Subtitles that were left out when
        the clean track came don't come back."""
        source = Path(source).absolute()
        return self._rewrite(source, [], Fingerprint.of(source), lambda path, output: None, dry_run,
                             set(codes or self.codes))

    def _rewrite(self, source: Path, additions: Sequence[Addition], expected: Fingerprint, before_rename,
                 dry_run: bool, codes: set[str]) -> ReplaceResult:
        self._allowed(dry_run)
        with self._lock(), self._watching():
            earlier = [j for j in self.pending() if source in (Path(j.source), Path(j.final))]
            if any(j.state != SWAPPED or j.exchange or j.aside for j in earlier):
                raise Refused(f"an interrupted job for {source.name} comes first: run recover")
            self.drive.check(self._room(source, additions))
            before = self._suitable(source, expected)
            job = Job(id=uuid.uuid4().hex[:12], state=WRITING, dry=dry_run, started=self.clock(), source=str(source),
                      final=str(source.with_suffix(".mkv") if CONTAINERS[source.suffix.lower()] == AVI else source),
                      expected=_mark(expected), source_ino=before.st_ino,
                      source_state=[before.st_ino, before.st_size, before.st_mtime_ns], supersedes=[j.id for j in earlier])
            job["temp"] = str((self.holding if dry_run else source.parent) / f".clean-audio-{job.id}.tmp")
            # A linked .avi must not replace an .mkv that has nothing to do with it.
            if job.final != job.source and os.path.lexists(job.final):
                raise Refused(f"{Path(job.final).name} already exists next to the AVI")
            self._holding_folder()
            job["trial"] = str(self.holding / f".clean-audio-{job.id}.trial")
            self._save(job)
            try:
                if not dry_run:
                    self._link(job)
                self._try(job)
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

    def _try(self, job: Job) -> None:
        """Before a whole film is written: can a link reach the holding folder, and can names be exchanged? With
        two bind mounts of one drive, a link can't, although they look like the same drive."""
        folder = Path(job.trial)
        a, b = folder / "a", folder / "b"
        folder.mkdir()
        if job.dry:  # a real run has its lasting link already
            self._link_original(job, folder / "link")
        self.step("tried")
        a.write_bytes(b"a")
        b.write_bytes(b"b")
        try:
            exchange(a, b)
        except OSError as exc:
            if exc.errno in (errno.EINVAL, errno.ENOSYS, errno.EOPNOTSUPP):
                raise Refused("this filesystem can't exchange two names in one step, so an upgrade that lands at "
                              "the wrong moment could be lost") from None
            raise
        self._end_trial(job)

    @staticmethod
    def _link_original(job: Job, to: Path) -> None:
        try:
            os.link(job.source, to)
        except OSError as exc:
            if exc.errno in (errno.EXDEV, errno.EPERM, errno.EMLINK, errno.EOPNOTSUPP, errno.EACCES):
                raise Refused(f"the original can't be linked into the holding folder: {exc.strerror}") from None
            raise

    def _end_trial(self, job: Job) -> None:
        if job.trial:
            shutil.rmtree(job.trial, ignore_errors=True)

    def _run(self, job: Job, before: os.stat_result, additions, before_rename, codes) -> ReplaceResult:
        source, final, temp = Path(job.source), Path(job.final), Path(job.temp)
        kind = mux.target_kind(source)
        (self.state / "work").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="mux-", dir=self.state / "work") as folder:
            work = Path(folder)
            old = probe(source)
            same_code = [n for n, s in enumerate(old.streams) if s.get("tags", {}).get("language") in codes]
            dropped = [n for n in same_code if ours(old.streams[n], self.codes, self.warning)]
            if foreign := [label(old.streams[n], n) for n in same_code if n not in dropped]:
                if additions:
                    raise Refused(f"the original already uses this language code: {', '.join(foreign)}")
            if not additions and not dropped:
                raise Refused("there are no clean tracks to strip")
            extra = extra_subtitles(old, self.keep_subtitles) if additions else []
            left_out = [label(old.streams[n], n) for n in extra]
            dropped = sorted({*dropped, *extra})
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
            job["duration"] = _length(result.old, result.old_packets)
            del result
        self.step("compared")
        if differences:
            self._undo(job)
            return ReplaceResult(source, job.source_mark, None, job.dry, differences, left_out)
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
            return ReplaceResult(final, output, None, True, left_out=left_out)

        self.drive.check(None)  # writing a whole film is when a weak drive drops off
        self._save(job, SAVING)
        self.step("saving")
        before_rename(final, output)
        self._save(job, RECORDED)
        self.step("recorded")
        self._still_there()
        self._unchanged(job, before)
        job["renaming"] = True  # in memory only: after this, leave everything to recover()
        if not self._place(job):
            self._undo(job)
            raise Refused(f"{source.name} was replaced or deleted at the last moment, so nothing of ours stays there")
        self._swapped(job)
        self._share(job)
        return ReplaceResult(final, output, Path(job.held) if job.held else None, False, left_out=left_out)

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
        """Before anything is written: a bad file may replace the title, or its torrent go, at any time from here."""
        source = Path(job.source)
        name = source.name.encode()[-200:].decode(errors="ignore")
        job["held"] = str(self.holding / f"{job.id}-{name}")
        self._save(job)
        self.step("link planned")
        self._link_original(job, Path(job.held))
        self.step("link made")
        fsync_path(self.holding)
        if _inode(job.held) != job.source_ino:
            raise Refused(f"{source.name} was replaced while it was being linked")
        self.step("linked")

    def _share(self, job: Job) -> None:
        """Notes which download has the same storage. Our own link stays for the day all the same: it takes no space,
        and someone may remove the torrent with its files before the new file has been read again."""
        if not job.held:
            return
        try:
            job["torrent"] = self.downloads.copy_of(Path(job.held))
        except Exception:
            return  # finish_held asks again
        self._save(job)

    def _unchanged(self, job: Job, before: os.stat_result) -> None:
        """Right before the swap, which checks once more what it took away."""
        source = Path(job.source)
        same = job.source_mark.matches(source)
        try:
            now = os.stat(source)
        except FileNotFoundError:
            now = None
        if not same or now is None or [now.st_ino, now.st_size, now.st_mtime_ns] != job.source_state:
            raise Refused(f"{source.name} was replaced while it was being processed, so the newer file stays")
        if _inode(job.held) != before.st_ino:
            raise Refused(f"the second copy of {source.name} is gone")

    def _place(self, job: Job) -> bool:
        """The swap. For an AVI the new .mkv appears first, then the .avi goes. False if another file, or nothing,
        turned out to be under the original's name; then that is how it stays."""
        if job.final == job.source:
            return self._exchange(job, Path(job.final), job.source_state)
        try:
            os.link(job.temp, job.final)  # unlike a rename, this never overwrites
        except FileExistsError:
            return False
        self.step("mkv linked")
        fsync_path(Path(job.final).parent)
        os.unlink(job.temp)
        self.step("temp gone")
        if self._remove(job, Path(job.source), job.source_state):
            return True
        self._remove(job, Path(job.final), [job.output_ino, job.output.get("size"), job.output_mtime])
        return False

    # ---------- names in the library ----------

    def _exchange(self, job: Job, name: Path | None = None, expected: list[int] | None = None) -> bool:
        """Puts the file at job.temp under `name`, if the file there is still `expected`. Otherwise everything goes
        back. Without arguments it carries on after a crash. Each round is written down first, so whatever has
        another inode than the one we put in came from the library."""
        temp = Path(job.temp)
        if name:
            job["exchange"] = {"name": str(name), "ours": _inode(temp), "put": _inode(temp), "wanted": expected}
            self._save(job)
        plan = job.exchange
        name = Path(plan["name"])
        while True:
            if _inode(temp) == plan["put"]:
                try:
                    exchange(temp, name)
                except FileNotFoundError:  # deleted, and not ours to bring back
                    done = False
                    break
                self.step("exchanged")
                fsync_path(name.parent)
            got = _state(temp)
            # While we put something back, only the inode counts: someone may still be writing to that file.
            if got == plan["wanted"] or plan["put"] != plan["ours"] and got[0] == plan["wanted"][0]:
                done = plan["put"] == plan["ours"]
                break
            plan.update(put=got[0], wanted=[plan["put"]])
            self._save(job)
            self.step("putting back")
        self._clear_temp(job, temp)
        del job["exchange"]
        self._save(job)
        self.step("exchange done")
        return done

    def _remove(self, job: Job, name: Path | None = None, expected: list[int] | None = None) -> bool | None:
        """Removes `name` from the library if it is still `expected`; False if it isn't, None if it was gone.
        Without arguments it carries on after a crash."""
        if name:
            job["aside"] = {"name": str(name), "at": str(name.parent / f".clean-audio-{job.id}.aside"), "wanted": expected}
            self._save(job)
        name, aside, expected = Path(job.aside["name"]), Path(job.aside["at"]), job.aside["wanted"]
        if not os.path.lexists(aside):
            try:
                rename_new(name, aside)
            except FileNotFoundError:
                pass
        self.step("moved aside")
        done = None
        if os.path.lexists(aside):
            if done := _state(aside) == expected:
                self._clear_temp(job, aside)
            else:
                try:
                    rename_new(aside, name)
                except FileExistsError:
                    self._clear_temp(job, aside)
        fsync_path(name.parent)
        del job["aside"]
        self._save(job)
        self.step("removed")
        return done

    def _clear_temp(self, job: Job, temp: Path) -> None:
        """Deletes a hidden name of ours. A file we didn't write, or an original without a second name, is kept in
        the holding folder instead."""
        try:
            stat = os.stat(temp)
        except FileNotFoundError:
            return
        elsewhere = stat.st_ino in (_inode(job.held), _inode(job.source)) or job.torrent and stat.st_nlink > 1
        original = stat.st_ino == job.source_ino
        if stat.st_ino == job.output_ino or job.output_ino is None or original and elsewhere:
            os.unlink(temp)
        elif original and _inode(job.held) is None:  # its torrent went away meanwhile
            job["held"] = str(self.holding / f"{job.id}-original{Path(job.source).suffix}")
            self._save(job)
            rename_new(temp, job.held)
            fsync_path(self.holding)
        else:
            kept = self.holding / f"{job.id}-displaced-{stat.st_ino}{Path(job.source).suffix}"
            job["displaced"] = sorted({*(job.displaced or ()), str(kept)})
            self._save(job)
            os.rename(temp, kept)
            fsync_path(self.holding)
        fsync_path(temp.parent)

    def _resume(self, job: Job) -> bool | None:
        """Finishes an exchange or removal that a crash interrupted. None if there was none."""
        if job.exchange:
            if _inode(job.temp) is None:  # it was over, except for the note
                done = _inode(job.exchange["name"]) == job.exchange["ours"]
                del job["exchange"]
                return done
            if _inode(job.temp) == job.exchange["put"] == job.exchange["ours"]:
                del job["exchange"]  # it never happened; the caller decides again
                return None
            return self._exchange(job)
        return self._remove(job) is not False if job.aside else None

    def _swapped(self, job: Job) -> None:
        job.update(swapped_at=self.clock(), uptime=self.uptime())
        self._save(job, SWAPPED)
        self.step("swapped")

    def _undo(self, job: Job) -> bool:
        """Back to only the original. False if another file, or nothing, has taken its place. That file may be cut
        off, so our link has to stay until finish_held has read it, as it does when a title is upgraded after the
        swap."""
        self._end_trial(job)
        self._clear_temp(job, Path(job.temp))
        if _inode(job.held) not in (None, job.source_ino, _inode(job.source)):  # we linked a newer file, now gone too
            job.update(displaced=[*(job.displaced or ()), job.held], held=None)
        held = _inode(job.held)
        if job.displaced or held is not None and _inode(job.source) != held:  # the title last, right before the unlink
            # Our file is nowhere, and its inode number may be used again.
            job.update(output=_mark(Fingerprint(-1, "")), output_ino=-1)
            self._swapped(job)
            return False
        if job.held:
            Path(job.held).unlink(missing_ok=True)
            fsync_path(self.holding)
        self._forget(job)
        return True

    # ---------- after a crash ----------

    def recover(self, dry_run: bool = True) -> list[str]:
        self._allowed(dry_run)
        with self._lock(), self._watching():
            out = self._damaged_entries()
            jobs = [j for j in self.pending() if j.state != SWAPPED or j.exchange or j.aside or os.path.lexists(j.temp)]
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
        name = Path(job.source).name
        would = "would be " if dry_run else ""
        if job.state == SWAPPED:  # stopped while putting the original back; finish_held looks at it again
            if not dry_run:
                self._resume(job)
                self._clear_temp(job, Path(job.temp))
                self._save(job)
            return f"{name}: {would}tidied up"
        if job.state == RECORDED and self._finish_swap(job, dry_run):
            return f"{name}: {would}finished, the new file is complete"
        if dry_run:
            return f"{name}: would be undone, the original stays"
        if self._undo(job):
            return f"{name}: undone, the original stays"
        return f"{name}: the original isn't in the library any more; its copy stays in the holding folder for now"

    def _finish_swap(self, job: Job, dry_run: bool) -> bool:
        final, source, output = Path(job.final), Path(job.source), job.output_mark
        placed = _inode(final) == job.output_ino and output.matches(final)
        if dry_run and (placed or job.aside or job.exchange and _inode(job.temp) != job.output_ino):
            return placed
        withdrawing = final != source and job.aside and job.aside["name"] == job.final
        done = None if dry_run else self._resume(job)
        if withdrawing:
            done = False
        if done is None and not (placed and final == source):
            try:
                intact = job.source_mark.matches(source) and _state(source) == job.source_state
            except FileNotFoundError:
                intact = False
            # The original needs another name to live on under.
            if not intact or os.stat(source).st_nlink < 2:
                done = placed and not source.exists()
            elif placed:
                self._clear_temp(job, Path(job.temp))
                done = bool(self._remove(job, source, job.source_state))
            elif final != source and os.path.lexists(final) or not self._good(job.temp, output):
                done = False
            elif dry_run:
                return True
            else:
                done = self._place(job)
        if done is False:
            if final != source and _inode(final) == job.output_ino:
                self._remove(job, final, [job.output_ino, output.size, job.output_mtime])
            return False
        fsync_path(final.parent)
        self._clear_temp(job, Path(job.temp))
        self._swapped(job)
        self._share(job)
        return True

    @staticmethod
    def _good(path: str | Path, mark: Fingerprint | None) -> bool:
        """Read in full, from the drive. The full hash isn't known if the job stopped before the original was read;
        then the size and the quick fingerprint have to do."""
        if not mark or not os.path.exists(path):
            return False
        found = fingerprint_from_disk(path)
        return (found.size, found.sampled) == (mark.size, mark.sampled) and mark.sha256 in (None, found.sha256)

    # ---------- a day later ----------

    def finish_held(self, now: float | None = None, dry_run: bool = True) -> list[str]:
        """Read every new file once more, then let its original go. Says what it did, or would do."""
        self._allowed(dry_run)
        with self._lock(), self._watching():
            out = self._damaged_entries()
            jobs = [j for j in self.pending() if j.state == SWAPPED]
            out += [f"{Path(j.final).name}: an interrupted job comes first: run recover" for j in jobs if j.exchange or j.aside]
            jobs = [j for j in jobs if not j.exchange and not j.aside]
            covered = {i for j in self.pending() for i in j.supersedes or ()}
            due = [j for j in jobs if j.id not in covered and not j.checked
                   and self._age(j, now, dry_run) >= self.hold_seconds]
            if not due and not any(j.checked for j in jobs):
                return out
            self.drive.check(None)
            for job in due:
                if not dry_run:
                    self._clear_temp(job, Path(job.temp))  # from a put-back that was killed early
                out.append(f"{Path(job.final).name}: {self._judge(job, dry_run)}")
            out += self._torrents(dry_run)
        return out

    def _age(self, job: Job, now: float | None, dry_run: bool) -> float:
        """Seconds since the swap. The clock may have been wrong then, or be wrong now, so while the computer
        stays on its uptime counts too. If the clock went back, the wait starts again. `now` from a caller is
        taken as it is."""
        if now is not None:
            return now - job.swapped_at
        age, (boot, seconds) = self.clock() - job.swapped_at, self.uptime()
        if job.uptime and job.uptime[0] == boot:
            return min(age, seconds - job.uptime[1]) if age >= 0 else seconds - job.uptime[1]
        if age < 0 and not dry_run:
            job.update(swapped_at=self.clock(), uptime=[boot, seconds])
            self._save(job)
        return age

    def _chain(self, job: Job) -> list[Job]:
        """This job and the earlier rewrites of the same title that it replaced."""
        known = {j.id: j for j in self.pending()}
        found, todo = [job], list(job.supersedes or ())
        while todo:
            if earlier := known.get(todo.pop()):
                found.append(earlier)
                todo += earlier.supersedes or ()
        return found

    def _judge(self, job: Job, dry_run: bool, tries: int = 3) -> str:
        """Reading takes long enough for the file to be deleted or replaced. Then what was read says nothing."""
        if not tries:
            return "the file keeps changing. The original is kept, and the next run looks again"
        final, source, output = Path(job.final), Path(job.source), job.output_mark
        would = "would let the original go" if dry_run else "the original has gone"
        here = final if final.exists() else self._moved(job) or (source if source.exists() else None)
        if here is None:
            return ("the file is missing. It may have been deleted on purpose, so nothing was put back. "
                    + (f"Kept: {self._kept(job)}. Use restore with {job.id}, or discard to delete that" if self._kept(job) else
                       f"The original is still with its torrent. Use discard with {job.id} to close this; the torrent "
                       "is left alone" if job.torrent else
                       f"There is no other copy. Use discard with {job.id} to close this")
                    + ". If the title has a newer file under another name, discard is right")
        state = _state_now(here)
        if state is None:
            return self._judge(job, dry_run, tries - 1)
        if state[0] == job.output_ino:
            try:
                correct = fingerprint_from_disk(here) == output
            except OSError:
                if _state_now(here) == state:
                    raise
                correct = False
            if _state_now(here) != state:
                return self._judge(job, dry_run, tries - 1)
            if correct:
                if not dry_run and not self._let_go(job, here, state):
                    return self._judge(job, dry_run, tries - 1)
                return f"read back in full and correct; {would}"
            if state[1:] != [output.size, job.output_mtime]:
                return f"someone changed the new file. The original is kept: use restore or discard with {job.id}"
            if dry_run:
                return "the new file is damaged; would put the original back and stop"
            self.drive.trouble(f"{here.name} no longer reads back as it was written")  # noted before the next step
            fate = ("the original is back in its place" if self._put_back(job, here, state) else
                    "the original is with its torrent, which stays" if job.torrent else
                    "the original couldn't be put back; look in the holding folder")
            raise self.drive.trouble(f"{here.name} no longer reads back as it was written; {fate}")
        if _inode(source) == job.source_ino:  # an interrupted job whose original came back
            if job.displaced:
                return (f"the original is in the library. A newer file that was pushed aside is kept at "
                        f"{', '.join(job.displaced)}: move it, or use discard with {job.id}")
            if not dry_run:
                self._drop_link(job)
                self._forget(job)
            return "the original is in the library; its extra link isn't needed"
        # Another file: Sonarr or Radarr brought in an upgrade, and would have deleted the old file itself.
        problem = self._unreadable(here, job)
        if _state_now(here) != state:
            return self._judge(job, dry_run, tries - 1)
        if problem:
            return (f"another file has taken its place, but {problem}. "
                    + (f"Kept: {self._kept(job)}. Use restore or discard with {job.id}" if self._kept(job) else
                       f"Use discard with {job.id} to close this; no torrent is touched"))
        if not dry_run:
            for j in reversed(self._chain(job)):
                j.update(checked=True, seen=state, good=[str(here), state])
                self._save(j)
                if not self._release(j):
                    return self._judge(job, dry_run, tries - 1)
        return f"a newer file has taken its place and reads well; {would}"

    def _moved(self, job: Job) -> Path | None:
        """Renamed inside its folder, such as by Sonarr. An inode number alone may be in use again by another file."""
        if job.output_ino is None:
            return None
        ours = [job.output_ino, job.output.get("size"), job.output_mtime]
        try:
            with os.scandir(Path(job.final).parent) as entries:
                return next((Path(e.path) for e in entries
                             if e.is_file(follow_symlinks=False) and e.inode() == ours[0] and _state_now(e.path) == ours), None)
        except FileNotFoundError:
            return None

    def _unreadable(self, path: Path, job: Job) -> str | None:
        """Plays from start to end, and is about as long as the original. A file that is still being copied, or was
        cut off, reads well up to where it stops."""
        try:
            info = probe(path)
            if not {"audio", "video"} <= {s["codec_type"] for s in info.streams}:
                return "it has no picture or no sound"
            if not job.duration and job.held and os.path.exists(job.held):  # stopped before it was measured
                job["duration"] = _length(probe(job.held), packets(job.held))
            if not job.duration:
                return "the original's length isn't known"
            if (length := _length(info, packets(path))) < job.duration * SHORTEST:
                return f"it stops after {length:.0f} s, and the original lasted {job.duration:.0f} s"
            _, said = run(["ffmpeg", "-v", "error", "-xerror", "-i", path, "-map", "0:v", "-map", "0:a", "-f", "null", "-"])
            # ffmpeg skips over damage and still ends well, so any message counts, except about its own dummy output.
            if noise := [ln for ln in said.splitlines() if ln.strip() and not ln.startswith("[null ")]:
                return f"it can't be read without errors ({noise[0][:100]})"
        except (ToolFailed, ValueError) as exc:
            if getattr(exc, "drive", False):
                raise
            return f"it can't be read ({str(exc)[:100]})"
        return None

    def _drop_link(self, job: Job, displaced: bool = False) -> None:
        for path in (displaced and job.displaced) or ():
            Path(path).unlink(missing_ok=True)
        if job.held:
            Path(job.held).unlink(missing_ok=True)
            fsync_path(self.holding)
            self.step("held link gone")

    def _kept(self, job: Job) -> str:
        return ", ".join(p for p in [job.held, *(job.displaced or ())] if p and os.path.exists(p))

    def _release(self, job: Job) -> bool:
        """Lets the held copies go, if the file that was read is still exactly there. Otherwise the title has to be
        judged again."""
        if self._kept(job):
            here, state = job.good or ("", 0)
            if _state_now(here) != state:
                job.update(checked=False, seen=None, good=None)
                self._save(job)
                return False
            self._drop_link(job, displaced=True)
        return True

    def _let_go(self, job: Job, here: Path, state: list[int]) -> bool:
        for j in reversed(self._chain(job)):  # the newest last: while it's there it covers the others
            j.update(final=str(here), output=job.output, output_ino=job.output_ino, output_mtime=job.output_mtime)
            if j.held and _inode(j.held) is not None:
                try:  # qBittorrent may have been away when the title was rewritten
                    j["torrent"] = j.torrent or self.downloads.copy_of(Path(j.held))
                except Exception:
                    self._save(j)
                    if os.stat(j.held).st_nlink > 1:  # something shares it: keep the link until we can ask
                        continue
            # Written down first: once the original is gone, this job must not judge again.
            j.update(checked=True, good=[str(here), state])
            self._save(j)
            self.step("checked")
            if not self._release(j):
                return False
            if not j.torrent:
                self._forget(j)
        return True

    def _put_back(self, job: Job, here: Path | None, before: list[int] | None = None) -> bool:
        """`here` is our own file, which makes way. False if the original stays where it was kept, because it
        doesn't read well either or another file has turned up. `before` is the state in which `here` was judged."""
        if not job.held or not self._good(job.held, job.source_mark):
            return False
        source, temp = Path(job.source), Path(job.temp)
        self._clear_temp(job, temp)
        if source == here:
            os.link(job.held, temp)
            self.step("original linked")
            if not self._exchange(job, source, before):
                return False
        else:
            try:
                os.link(job.held, source)
            except FileExistsError:
                if _inode(source) != job.source_ino:
                    return False
            fsync_path(source.parent)
            if here and self._remove(job, here, before) is False:
                self._remove(job, source, _state(job.held))
                return False
        fsync_path(source.parent)
        if _inode(source) != _inode(job.held):  # replaced or deleted again already
            return False
        self._drop_link(job)
        if not job.displaced:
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
                    self._release(j)
        for torrent in sorted({j.torrent for j in jobs if j.checked and j.torrent}):
            mine = [j for j in jobs if j.torrent == torrent]
            looked: dict[Path, list[int]] = {}
            try:
                stopped = self.downloads.finished_seeding(torrent)  # or Gone, and then nothing else matters
                if waiting := [j for j in mine if not j.checked]:
                    out.append(f"torrent {torrent[:8]} stays: {len(waiting)} of its titles are still in their first day")
                    continue
                if not stopped:
                    out.append(f"torrent {torrent[:8]} stays: it is still seeding")
                    continue
                if why := next(filter(None, (self._lost(j, dry_run, looked) for j in mine)), None):
                    out.append(f"torrent {torrent[:8]} stays: {why}")
                    continue
                if all(j.seen for j in mine):
                    out.append(f"torrent {torrent[:8]} is left alone: newer files have replaced its titles")
                    if not dry_run:
                        for j in mine:
                            self._forget(j)
                    continue
                if why := self._must_stay(torrent, mine):
                    out.append(f"torrent {torrent[:8]} stays: {why}")
                    continue
                if changed := [p for p, state in looked.items() if _state_now(p) != state]:
                    out.append(f"torrent {torrent[:8]} stays: {changed[0].name} changed while the others were read")
                    continue
                if not dry_run:
                    self.downloads.remove(torrent)
                    self.step("torrent removed")
            except Gone:
                out.append(f"torrent {torrent[:8]} is gone already")
                if not dry_run:
                    for j in mine:
                        if j.checked:
                            self._forget(j)
                continue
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
                self._forget(j)
        return out

    def _must_stay(self, torrent: str, mine: list[Job]) -> str | None:
        """Not everything in it lives on in the library."""
        done = {j.source_ino for j in mine} | self._settled()
        films = {}
        for path in self.downloads.files_of(torrent):
            try:
                stat = os.stat(path)
            except FileNotFoundError:
                return f"it lists {path.name}, which isn't there; downloads.path_map may be wrong"
            if path.suffix.lower() in VIDEO:
                films[path] = stat
        if lost := [j for j in mine if j.source_ino not in {s.st_ino for s in films.values()}]:
            return f"the original of {Path(lost[0].final).name} isn't among its files"
        largest = max((s.st_size for s in films.values()), default=0)
        for path, stat in films.items():
            if stat.st_ino not in done and not _is_sample(path, stat.st_size, largest):
                return (f"{path.name} is a library file that hasn't been rewritten" if stat.st_nlink > 1 else
                        f"{path.name} isn't in the library, so this would be the only copy")
        return None

    def _lost(self, job: Job, dry_run: bool, looked: dict[Path, list[int]]) -> str | None:
        """Why the title may still need its torrent, although it was checked a day after the swap."""
        final = Path(job.final)
        here = final if final.exists() else self._moved(job)
        now = here and _state_now(here)
        if not now:
            return (f"{final.name} isn't in the library any more, so this may be the only copy. Use discard with {job.id} "
                    "to close this; the torrent is left alone")
        looked[here] = now
        if now[0] == job.output_ino:
            return None if job.output_mark.matches(here) else f"{here.name} has changed since it was checked"
        if job.seen != now:
            if problem := self._unreadable(here, job):
                return (f"another file has replaced {here.name}, but {problem}. Use discard with {job.id} to close this; "
                        "the torrent is left alone")
            if _state_now(here) != now:
                return f"{here.name} changed while it was read"
            job["seen"] = now
            if not dry_run:
                self._save(job)
        return None

    def _settled(self) -> set[int]:
        """Library files that need no rewrite, so they never will be."""
        found = set()
        for record in Store(self.state).all():
            path = self.library / record.title
            if record.status in (NOTHING, RELEASED) and record.output and record.output.matches(path):
                found.add(_inode(path))
        return found

    # ---------- the owner decides ----------

    def _discard_entry(self, entry: Path, keep_original: bool, dry_run: bool) -> str:
        """The way out for a journal entry that can't be read. Nothing says what belongs where, so putting files
        back is up to the owner."""
        held = sorted(self.holding.glob(f"{entry.stem}-*"))
        names = ", ".join(map(str, held)) or "no held files"
        if keep_original:
            raise Refused(f"the journal entry can't be read, so move the original back by hand: {names}")
        if not dry_run:
            for path in held:
                path.unlink()
            fsync_path(self.holding)
            entry.unlink()
            fsync_path(self.jobs)
        return f"{'would delete' if dry_run else 'deleted'} the journal entry {entry.stem} and {names}"

    def decide(self, job_id: str, keep_original: bool, dry_run: bool = True) -> str:
        """For what finish_held reports and won't settle by itself: put the original back, or let it go."""
        self._allowed(dry_run)
        with self._lock(), self._watching():
            job = next((j for j in self.pending() if j.id == job_id and j.state == SWAPPED), None)
            if entry := next((p for p in self.unreadable if p.stem == job_id), None):
                return self._discard_entry(entry, keep_original, dry_run)
            if job is None:
                raise Refused(f"no finished job with the id {job_id}")
            if job.exchange or job.aside:
                raise Refused("this job was interrupted: run recover first")
            self.drive.check(None)
            if not dry_run:
                self._clear_temp(job, Path(job.temp))
            source, final = Path(job.source), Path(job.final)
            if keep_original:
                if source.exists() and _inode(source) != job.output_ino:
                    raise Refused(f"another file is at {source}; move it away first")
                now = _state_now(final)
                ours = now is not None and now[0] == job.output_ino
                kept = [p for p in [job.held, *(job.displaced or ())] if p and os.path.exists(p)]
                copy = next((p for p in kept if self._good(p, job.source_mark)), None)
                if copy is None:
                    return self._restore_newer(job, dry_run)
                if not dry_run:
                    source.parent.mkdir(parents=True, exist_ok=True)
                    if copy != job.held:  # from here on it is the held one
                        job.update(held=copy, source_ino=_inode(copy), displaced=[p for p in kept if p != copy])
                        self._save(job)
                    if not self._put_back(job, final if ours else None, now if ours else None):
                        raise Refused(f"another file turned up at {source}, so the original stays at {copy}")
                return f"{'would put' if dry_run else 'put'} the original back at {source}, from {copy}"
            # Without a held copy this only closes the entry. A torrent whose title isn't accounted for stays.
            held = self._kept(job)
            if not dry_run:
                self._drop_link(job, displaced=True)
                self._forget(job)
            if held:
                return f"{'would delete' if dry_run else 'deleted'} {held}"
            return (f"{'would close' if dry_run else 'closed'} the entry of {source.name}; no file is deleted"
                    + (", and its torrent is left alone" if job.torrent else ""))

    def _restore_newer(self, job: Job, dry_run: bool) -> str:
        """The original isn't here, but a newer file that was pushed aside may be."""
        source = Path(job.source)
        copy = next((p for p in job.displaced or () if os.path.exists(p) and not self._unreadable(Path(p), job)), None)
        if copy is None:
            raise Refused("no held copy reads back correctly" + (
                "; the original is with its torrent" if job.torrent else ""))
        if source.exists():
            raise Refused(f"another file is at {source}; move it away first")
        if not dry_run:
            source.parent.mkdir(parents=True, exist_ok=True)
            try:
                rename_new(copy, source)
            except FileExistsError:
                raise Refused(f"another file turned up at {source}, so nothing was moved") from None
            fsync_path(source.parent)
            fsync_path(self.holding)
            job["displaced"] = [p for p in job.displaced if p != copy]
            self._save(job)
            if not self._kept(job):
                self._forget(job)
        return f"{'would put' if dry_run else 'put'} the newer file back at {source}, from {copy}"


VIDEO = {".mkv", ".mp4", ".m4v", ".avi", ".ts", ".m2ts", ".mov", ".wmv", ".webm", ".mpg", ".mpeg", ".iso", ".vob",
         ".divx", ".flv", ".ogm", ".ogv", ".rmvb", ".asf", ".3gp", ".mts", ".m2v"}


def _is_sample(path: Path, size: int, largest: int) -> bool:
    """A short extract that nobody misses. Small, and in a Sample folder or with "sample" as the first or last part
    of its name; "The Free Sample" is an episode."""
    if size > min(largest // 10, 200_000_000):
        return False
    return path.parent.name.lower() in ("sample", "samples") or bool(
        re.search(r"^sample([._-]|$)|[._-]sample$", path.stem, re.I))
