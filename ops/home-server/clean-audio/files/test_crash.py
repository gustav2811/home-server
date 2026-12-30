"""SIGKILL at every named step, and before and after every call that changes the library, the holding folder or
the journal. Whatever the moment, one complete copy is there, both before and after recover()."""
import json
import os
import random
import shutil
import signal
import subprocess
import time
import traceback
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

from contract.record import Fingerprint, write_json

from . import mux, replacer as module
from .compare import Comparison, compare, probe
from .fixtures import _CACHE, AnyDrive, Library, additions, clip, decodes, sha
from .replacer import SafeReplacer

BEFORE = ["tried", "prepared", "written", "synced", "compared", "verified", "link planned", "link made", "linked",
          "saving"]
STEPS = BEFORE + ["recorded", "exchanged", "exchange done", "swapped"]
AVI_STEPS = BEFORE + ["recorded", "mkv linked", "temp gone", "moved aside", "removed", "swapped"]
WORKERS = 4


def in_child(work) -> int:
    """Run in a forked process, which may be killed. Returns its pid."""
    if pid := os.fork():
        return pid
    try:
        os.setpgid(0, 0)
        work()
        os._exit(0)
    except BaseException:
        traceback.print_exc()
        os._exit(1)


def wait(pid: int) -> int:
    return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])


@contextmanager
def killing_at(call: int, after: bool):
    """Dies right before, or right after, the nth call that changes something durable."""
    count = 0

    def wrap(real):
        def inner(*args, **kw):
            nonlocal count
            count += 1
            mine = count == call
            if mine and not after:
                os.kill(os.getpid(), signal.SIGKILL)
            try:
                return real(*args, **kw)
            finally:
                if mine:
                    os.kill(os.getpid(), signal.SIGKILL)
        return inner

    with mock.patch.multiple(os, link=wrap(os.link), replace=wrap(os.replace), unlink=wrap(os.unlink),
                             mkdir=wrap(os.mkdir), rename=wrap(os.rename)), mock.patch.multiple(
            module, exchange=wrap(module.exchange), rename_new=wrap(module.rename_new)):
        yield


class Cases(Library):
    """One case is one little library of its own."""

    def case(self, name: str, folder: str, seeding: bool = False) -> dict:
        """Without `seeding`, nothing but the code under test keeps a second copy."""
        root = self.root / folder
        lib, hold, state = root / "household", root / "holding", self.tmp / f"state-{folder}"
        lib.mkdir(parents=True)
        source = lib / f"Film{Path(name).suffix}"
        shutil.copyfile(clip(name).path, source)
        if seeding:
            os.link(source, root / "seeding")  # a hard-linked download, which must never change
        cfg = {**self.cfg, "library_root": str(lib), "holding_dir": str(hold), "state_dir": str(state)}
        return {"name": name, "root": root, "lib": lib, "hold": hold, "state": state, "source": source, "cfg": cfg}

    def tool(self, case: dict, on_step=lambda s: None, now=1e6) -> SafeReplacer:
        return SafeReplacer(case["cfg"], on_step=on_step, clock=lambda: now, drive=AnyDrive(case["cfg"], errors=self.errors))

    def replace(self, case: dict, on_step=lambda s: None) -> None:
        def save(path, mark):
            write_json(case["state"] / "record.json", [str(path), mark.sha256])
        result = self.tool(case, on_step).replace(case["source"], additions(case["name"]), Fingerprint.of(case["source"]),
                                                  save, dry_run=False)
        assert not result.differences, result.differences

    def checkCopies(self, case: dict, when: str) -> None:
        """The title is there under its own name, complete; until the day is over, so is the true original."""
        whole = sha(clip(case["name"]).path)
        films = [p for p in case["lib"].iterdir() if not p.name.startswith(".")]
        self.assertTrue(films, f"{when}: no film in the library")
        for film in films:
            self.assertTrue(self.complete(film, case["name"], whole), f"{when}: {film.name} isn't complete")
        if (seeding := case["root"] / "seeding").exists():
            self.assertEqual(sha(seeding), whole, f"{when}: the download changed")
        ours = [p for p in [*films, *case["hold"].glob("[!.]*")] if sha(p) == whole]
        self.assertTrue(ours, f"{when}: the original is gone, or only in the download")

    seen: dict = {}

    @classmethod
    def complete(cls, film: Path, name: str, whole: str) -> bool:
        digest = sha(film)
        if digest not in cls.seen:
            cls.seen[digest] = decodes(film) and (digest == whole or compare(clip(name).path, film).differences == [])
        return cls.seen[digest]

    def checkSettled(self, case: dict, when: str) -> None:
        """After recover: nothing half-done, one film, and a second recover has nothing to do."""
        self.checkCopies(case, when)
        self.assertEqual([p.name for p in case["root"].rglob(".clean-audio-*")], [], when)
        self.assertEqual(len(list(case["lib"].iterdir())), 1, when)
        self.assertEqual(self.tool(case).recover(dry_run=False), [], when)
        pending = self.tool(case).pending()
        film = next(case["lib"].iterdir())
        if sha(film) == sha(clip(case["name"]).path):
            self.assertEqual((pending, list(case["hold"].glob("*"))), ([], []), when)
        else:  # swapped: then the saved record describes exactly this file
            record = json.loads((case["state"] / "record.json").read_text())
            self.assertEqual(record, [str(film), sha(film)], when)
            self.assertEqual((len(pending), len(list(case["hold"].iterdir()))), (1, 1), when)

    def run_cases(self, cases: list[tuple[dict, str, object]]) -> list[int]:
        """Each work in its own child, a few at a time."""
        codes = []
        for i in range(0, len(cases), WORKERS):
            pids = [in_child(work) for _, _, work in cases[i:i + WORKERS]]
            codes += [wait(pid) for pid in pids]
        return codes


class Crash(Cases):
    def test_killed_at_every_step(self):
        for name, steps in (("stereo.mkv", STEPS), ("stereo.avi", AVI_STEPS), ("stereo.mp4", STEPS[1::3])):
            additions(name)  # made before forking
            whole = []
            case = self.case(name, f"{name}-whole")
            self.replace(case, whole.append)
            self.assertLessEqual(set(steps), set(whole))
            if name != "stereo.mp4":
                self.assertEqual(set(steps), set(whole), "a new step needs a test")
            cases = []
            for step in steps:
                case = self.case(name, f"{name}-{step}", seeding=name == "stereo.mp4")

                def on_step(at, step=step):
                    if at == step:
                        os.kill(os.getpid(), signal.SIGKILL)

                cases.append((case, step, lambda case=case, on_step=on_step: self.replace(case, on_step)))
            self.assertEqual(set(self.run_cases(cases)), {-signal.SIGKILL})
            for case, step, _ in cases:
                with self.subTest(name=name, step=step):
                    self.checkCopies(case, "before recover")
                    self.tool(case).recover(dry_run=True)
                    self.checkCopies(case, "after a dry recover")
                    said = self.tool(case).recover(dry_run=False)
                    self.checkSettled(case, "after recover")
                    if step != "swapped":
                        self.assertIn("undone" if step in BEFORE else "finished", said[0])

    def test_killed_at_random_moments(self):
        """Also in the middle of writing. The muxer must die with the job."""
        additions("5.1.mkv")
        rng, cases = random.Random(5), []
        for n in range(8):
            case = self.case("5.1.mkv", f"random-{n}", seeding=n % 2 == 0)
            delay = rng.uniform(0.02, 0.9)

            def work(case=case, delay=delay):
                signal.setitimer(signal.ITIMER_REAL, delay)
                signal.signal(signal.SIGALRM, lambda *a: os.kill(os.getpid(), signal.SIGKILL))
                self.replace(case)

            cases.append((case, f"{delay:.2f} s", work))
        self.run_cases(cases)
        time.sleep(0.2)
        left = subprocess.run(["pgrep", "-fa", str(self.root)], capture_output=True, text=True).stdout
        self.assertEqual([ln for ln in left.splitlines() if "mkvmerge" in ln or "ff" in ln.split()[1]], [])
        for case, when, _ in cases:
            with self.subTest(when):
                self.checkCopies(case, "before recover")
                self.tool(case).recover(dry_run=False)
                self.checkSettled(case, "after recover")


class EveryCall(Cases):
    """The same, between every two calls. To keep it quick the new file is made and compared once, then copied."""

    def shortcuts(self, name: str):
        good = _CACHE / f"ready-{name}"
        if not good.exists():
            source = clip(name).path
            kind = mux.target_kind(source)
            prepared = [mux.prepare(a, kind, _CACHE, n) for n, a in enumerate(additions(name))]
            mux.write(probe(source), additions(name), prepared, good, kind, (), _CACHE)
        return mock.patch.multiple(
            mux, write=lambda *a: shutil.copyfile(good, a[3]) and "", prepare=lambda a, *rest: a.path,
            check_additions=lambda *a: []), mock.patch.multiple(
            module, compare=lambda *a, **kw: Comparison([], [], None, {}, {}, None), _length=lambda *a: 6.0)

    def sweep(self, name: str, prefix: str, prepare, work, check) -> int:
        """Kill `work` before and after its 1st, 2nd, ... call until it survives. Returns the number of calls."""
        a, b = self.shortcuts(name)
        with a, b:
            for start in range(1, 200, WORKERS // 2):
                cases = []
                for call in range(start, start + WORKERS // 2):
                    for after in (False, True):
                        case = self.case(name, f"{prefix}-{call}-{after}")
                        prepare(case)

                        def run(case=case, call=call, after=after):
                            with killing_at(call, after):
                                work(case)

                        cases.append((case, f"{'after' if after else 'before'} call {call}", run))
                codes = self.run_cases(cases)
                for (case, when, _), code in zip(cases, codes):
                    self.assertIn(code, (0, -signal.SIGKILL))
                    with self.subTest(name=name, when=when):
                        check(case)
                    shutil.rmtree(case["root"])
                if 0 in codes:
                    return start
        self.fail("never finished")

    def test_replace(self):
        def check(case):
            self.checkCopies(case, "before recover")
            self.tool(case).recover(dry_run=False)
            self.checkSettled(case, "after recover")

        for name in ("stereo.mkv", "stereo.avi"):
            calls = self.sweep(name, f"replace-{name}", lambda case: None, self.replace, check)
            self.assertGreater(calls, 10)

    def test_recover_itself(self):
        """recover() killed at every call, after a crash that it has to finish and one that it has to undo."""
        def crash(step):
            def prepare(case):
                def on_step(at):
                    if at == step:
                        os.kill(os.getpid(), signal.SIGKILL)
                self.assertEqual(wait(in_child(lambda: self.replace(case, on_step))), -signal.SIGKILL)
            return prepare

        def check(case):
            self.checkCopies(case, "after a killed recover")
            self.tool(case).recover(dry_run=False)
            self.checkSettled(case, "after a second recover")

        for name, step in (("stereo.mkv", "saving"), ("stereo.mkv", "recorded"), ("stereo.avi", "mkv linked")):
            self.sweep(name, f"recover-{name}-{step}", crash(step), lambda case: self.tool(case).recover(dry_run=False), check)

    def test_finish_held(self):
        """Killed while the original goes: the new file is complete by then, and the next run tidies up."""
        def finish(case):
            self.tool(case, now=1e6 + 90000).finish_held(dry_run=False)

        def check(case):
            film = next(case["lib"].iterdir())
            self.assertTrue(self.complete(film, case["name"], ""))
            finish(case)
            self.assertEqual((len(list(case["lib"].iterdir())), list(case["hold"].iterdir()), self.tool(case).pending()),
                             (1, [], []))
        self.sweep("stereo.mkv", "finish", self.replace, finish, check)

    def test_put_back(self):
        """Killed while a damaged new file makes way for the original."""
        def damage(case):
            self.replace(case)
            film = next(case["lib"].iterdir())
            stat = os.stat(film)
            data = bytearray(film.read_bytes())
            data[len(data) // 2] ^= 1
            with open(film, "r+b") as fh:
                fh.write(data)
            os.utime(film, ns=(stat.st_atime_ns, stat.st_mtime_ns))

        def finish(case):
            try:
                self.tool(case, now=1e6 + 90000).finish_held(dry_run=False)
            except module.DriveTrouble:
                pass

        def check(case):
            whole = sha(clip(case["name"]).path)
            self.assertIn(whole, [sha(p) for p in [*case["lib"].iterdir(), *case["hold"].iterdir()]])
            self.tool(case).drive.clear(dry_run=False)
            self.tool(case).recover(dry_run=False)
            finish(case)
            self.assertEqual([sha(p) for p in case["lib"].iterdir()], [whole])

        for name in ("stereo.mkv", "stereo.avi"):
            self.sweep(name, f"back-{name}", damage, finish, check)


if __name__ == "__main__":
    unittest.main()
