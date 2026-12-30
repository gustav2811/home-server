import json
import tempfile
import unittest
from pathlib import Path

import numpy as np

from contract import config, job, media
from contract.interfaces import PipelineResult, ReplaceResult
from contract.record import (KEEP, NOTHING, PROCESSING, READY, REMOVE, STORY, ContractError, Fingerprint, Store,
                             TitleRecord, Token, Transcript, WordRecord, from_dict, to_dict)

LINES = ["We should look at the garden.", "What the banana are you doing?", "Nothing at all."]


def word(**kw):
    base = dict(id="w0", start=1.0, end=1.5, category="strong", source="both", text="banana", decision=REMOVE,
                reason="curse", tokens=[3], cut_tokens=[3], cut_start=0.9, cut_end=1.6)
    return WordRecord(**{**base, **kw})


class Tmp(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)


class Records(Tmp):
    def test_fingerprint(self):
        f = self.tmp / "a"
        f.write_bytes(b"x" * 5_000_000)
        mark = Fingerprint.of(f, full=True)
        self.assertTrue(mark.matches(f) and mark.matches(f, full=True))
        data = bytearray(f.read_bytes())
        data[2_000_001] ^= 1  # between samples: only the full hash can see it
        f.write_bytes(data)
        self.assertFalse(mark.matches(f, full=True))
        data[-1] ^= 1
        f.write_bytes(data)
        self.assertFalse(mark.matches(f))
        f.unlink()
        self.assertFalse(mark.matches(f))

    def test_round_trip_and_store(self):
        mark = Fingerprint(5, "ab")
        rec = TitleRecord("movies/A (2020)/A.mkv", "film", READY, "v", mark, mark, ["mis"],
                          [word(), word(id="w1", decision=KEEP, keep_kind=STORY, cut_start=None, cut_end=None)])
        store = Store(self.tmp)
        store.save(rec)
        self.assertEqual(store.load(rec.title), rec)
        self.assertEqual(list(store.all()), [rec])
        self.assertIsNone(store.load("movies/B.mkv"))
        script = Transcript(rec.title, "film", mark, 3.0, "en", None, [Token(0, "Hi", 0, 1, "subtitle")])
        store.save_transcript(script)
        self.assertEqual(store.load_transcript(rec.title), script)

    def test_bad_records_are_refused(self):
        mark = Fingerprint(5, "ab")
        ok = dict(title="a.mkv", kind="film", status=READY, version="v", source=mark, output=mark, clean_codes=["mis"])
        for change in ({"kind": "clip"}, {"output": None}, {"clean_codes": []}, {"words": [word(), word()]},
                       {"words": [word(cut_start=1.2)]}, {"words": [word(decision=KEEP)]},
                       {"status": NOTHING, "words": [word()]}):
            with self.subTest(change), self.assertRaises(ContractError):
                TitleRecord(**{**ok, **change}).validate()
        with self.assertRaises(ContractError):
            from_dict(TitleRecord, {**to_dict(TitleRecord(**ok)), "extra": 1})
        for bad in ("/etc/passwd", "../x.mkv", ""):
            with self.assertRaises(ContractError):
                Store(self.tmp).load(bad)


class Config(Tmp):
    def test_merge_and_owner_points(self):
        cfg = config.load_config(judge={"story_moments": False})
        self.assertFalse(cfg["judge"]["story_moments"])
        self.assertEqual(cfg["judge"]["story_limit"]["film"], 2)
        with self.assertRaises(ContractError):
            config.load_config(judge={"story_moment": False})
        for key, _, _ in config.OWNER:
            config.get(cfg, key)

    def test_examples_load(self):
        here = Path(__file__).resolve().parent.parent
        config.load_config(here / "clean-audio.json.example")
        words = config.WordList.load(here / "words.example.json")
        self.assertIn("banana", words.groups["strong"]["words"])
        with self.assertRaises(ContractError):
            config.WordList.parse({"mild": {}})


class Media(Tmp):
    def probe(self, path):
        return json.loads(media.run(["ffprobe", "-v", "error", "-show_streams", "-show_chapters", "-of", "json",
                                     path]).stdout)

    def test_every_container_and_layout(self):
        for ext, layout, streams in ((".mkv", "5.1", 9), (".mkv", "stereo", 9), (".mp4", "5.1", 7), (".avi", "stereo", 2)):
            with self.subTest(ext=ext, layout=layout):
                clip = media.make_clip(self.tmp / f"{layout}{ext}", LINES, layout)
                info = self.probe(clip.path)
                kinds = [s["codec_type"] for s in info["streams"] if s["codec_type"] != "data"]
                self.assertEqual(len(kinds), streams)
                if ext != ".avi":
                    self.assertEqual(len(info["chapters"]), 3)
                    main = next(s for s in info["streams"] if s["codec_type"] == "audio")
                    self.assertEqual(main["channels"], media.LAYOUTS[layout])
                heard = media.read_audio(clip.path)
                w = clip.find("banana")[0]
                ch = media.CENTRE if layout == "5.1" else 0
                a, b = int(w.start * media.RATE), int(w.end * media.RATE)
                late = 1105 if ext == ".avi" else 0  # AVI can't record the MP3 encoder's delay
                # MKV timestamps are whole milliseconds, so allow one either way
                same = max(np.corrcoef(heard[ch, a + o:b + o], clip.mix[ch, a:b])[0, 1]
                           for o in range(late - 48, late + 49, 2))
                self.assertGreater(same, 0.95)


class Glue(Tmp):
    """The joining code against stand-ins for all areas."""

    def setUp(self):
        super().setUp()
        self.cfg = config.load_config(library_root=str(self.tmp / "lib"), state_dir=str(self.tmp / "state"))
        self.file = self.tmp / "lib" / "a.mkv"
        self.file.parent.mkdir()
        self.file.write_bytes(b"old")
        self.store = Store(self.tmp / "state")
        self.refuse = []

    def process(self, source, title, kind, workdir):
        mark = Fingerprint.of(source)
        rec = TitleRecord(title, kind, PROCESSING, "v1", mark, words=[word()])
        return PipelineResult(rec, Transcript(title, kind, mark, 1.0, "en", None), workdir / "a.m4a")

    def replace(self, source, additions, expected, before_rename, dry_run=True):
        new = self.tmp / "new"
        new.write_bytes(b"new!")
        mark = Fingerprint.of(new, full=True)
        if not dry_run and not self.refuse:
            before_rename(source, mark)
            new.replace(source)
        return ReplaceResult(source, mark, None, dry_run, self.refuse)

    def test_ready_dry_run_and_failure(self):
        rec = job.run_title("a.mkv", "film", self.cfg, self.store, self, self)
        self.assertEqual((self.file.read_bytes(), self.store.load("a.mkv")), (b"old", None))
        self.assertIsNone(self.store.load_transcript("a.mkv"))
        rec = job.run_title("a.mkv", "film", self.cfg, self.store, self, self, dry_run=False)
        self.assertEqual(rec.status, READY)
        self.assertTrue(self.store.load("a.mkv").output.matches(self.file))
        self.refuse = ["a stream is missing"]
        self.file.write_bytes(b"upgrade")
        for n in (1, 2):
            rec = job.run_title("a.mkv", "film", self.cfg, self.store, self, self, dry_run=False)
            self.assertEqual((rec.status, rec.failures), ("failed", n))


class Conversions(Tmp):
    """An AVI that became an MKV, where the job died before the watch history was copied."""

    def test_history_is_copied_once_and_retried(self):
        cfg = config.load_config(library_root=str(self.tmp))
        store, calls = Store(self.tmp / "state"), []
        (self.tmp / "a.mkv").write_bytes(b"new")
        mark = Fingerprint.of(self.tmp / "a.mkv")
        store.save(TitleRecord("a.avi", "film", PROCESSING, "v", Fingerprint(1, "x")))
        store.save(TitleRecord("a.mkv", "film", READY, "v", Fingerprint(1, "x"), mark, ["mis"],
                               previous_title="a.avi", history_pending=True))

        class Jellyfin:
            down = True

            def copy_history(self, old, new, dry_run=True):
                if self.down:
                    raise OSError("down")
                calls.append((old, new, dry_run))

        jellyfin = Jellyfin()
        self.assertEqual(len(job.finish_conversions(cfg, store, jellyfin)), 1)
        self.assertIsNotNone(store.load("a.avi"))
        jellyfin.down = False
        for _ in range(2):
            self.assertEqual(job.finish_conversions(cfg, store, jellyfin), [])
        self.assertEqual(calls, [("a.avi", "a.mkv", False)])
        self.assertIsNone(store.load("a.avi"))


if __name__ == "__main__":
    unittest.main()
