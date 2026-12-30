"""The commands: hand-made cuts for M0, the comparison for M1, and what process refuses."""
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from contract.config import load_config
from contract.media import RATE, make_clip, read_audio

from pipeline import build, manual
from pipeline.__main__ import main
from pipeline.manual import CutsError, HandCut, parse_cuts
from pipeline.recognise import FasterWhisper
from pipeline.remove import VOC_FT_SHA256
from pipeline.standins import Ear, FixedJudge, TrueBackground

LINES = ["We should look at the garden.", "What the banana are you doing?"]


def level(x):
    return float(np.sqrt(np.mean(np.square(x, dtype=np.float64))))


class Commands(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def call(self, *args, **env):
        out, err = io.StringIO(), io.StringIO()
        clean = {k: v for k, v in os.environ.items() if k != "CLEAN_AUDIO_MODELS"} | env
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), mock.patch.dict(os.environ, clean, True):
            code = main([str(a) for a in args])
        return code, out.getvalue(), err.getvalue()

    def test_reading_cuts(self):
        self.assertEqual(parse_cuts("# mine\n1:02:03.5 1:02:04 banana you # why\n\n 61.4 62\n"),
                         [HandCut(61.4, 62.0, ""), HandCut(3723.5, 3724.0, "banana you")])
        for bad in ("1", "2 1", "x 2", "-1 2", "nan 2"):
            with self.subTest(bad), self.assertRaises(CutsError):
                parse_cuts(bad)

    def test_a_hand_made_cut_without_any_model(self):
        clip = make_clip(self.tmp / "a.mkv", LINES, "5.1")
        w = clip.find("banana")[0]
        (self.tmp / "cuts.txt").write_text(f"{w.start - 0.05:.3f} {w.end + 0.05:.3f} the banana\n")
        code, out, err = self.call("cut", clip.path, "--cuts", self.tmp / "cuts.txt", "--method", "centre-mute",
                                   "--out", self.tmp / "out")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual({p.name for p in (self.tmp / "out").iterdir()}, {"clean.m4a", "clean.srt"})
        self.assertIn("What are you doing?", (self.tmp / "out" / "clean.srt").read_text("utf-8"))
        after = read_audio(self.tmp / "out" / "clean.m4a")
        a, b = int(w.start * RATE), int(w.end * RATE)
        self.assertLess(level(after[2, a:b]), 0.01 * level(clip.mix[2, a:b]))
        self.assertGreater(level(after[0, a:b]), 0.8 * level(clip.mix[0, a:b]))
        report = json.loads(out)
        self.assertEqual(report["warnings"], [])
        self.assertAlmostEqual(report["edits"][0]["gap"], w.end - w.start + 0.1, places=2)

    def test_words_that_arent_there_are_mentioned(self):
        clip = make_clip(self.tmp / "a.mkv", LINES, extras=False)
        (self.tmp / "cuts.txt").write_text("1.0 1.2 turnip\n2.0 2.2\n")
        code, _, err = self.call("cut", clip.path, "--cuts", self.tmp / "cuts.txt", "--method", "silence",
                                 "--out", self.tmp / "out")
        self.assertEqual((code, err.count("warning")), (0, 2))

    def test_comparing_the_methods(self):
        for layout, methods in (("5.1", ["centre-mute", "centre-separate", "mix-separate"]),
                                ("stereo", ["mix-separate"])):
            clip = make_clip(self.tmp / f"{layout}.mkv", LINES, layout, extras=False)
            w = clip.find("banana")[0]
            report = manual.compare(clip.path, [HandCut(w.start, w.end, "banana")], self.tmp / layout, load_config(),
                                    TrueBackground(clip))
            self.assertEqual(report["methods"], methods)
            scene = report["scenes"][0]
            self.assertEqual(set(scene["files"]), {"original", *methods})
            sounds = {k: read_audio(self.tmp / layout / v) for k, v in scene["files"].items()}
            self.assertEqual({s.shape for s in sounds.values()}, {sounds["original"].shape})
            at = slice(int((w.start - scene["start"] + 0.03) * RATE), int((w.end - scene["start"] - 0.03) * RATE))
            for name in methods:
                self.assertLess(level(sounds[name][:, at]), 0.5 * level(sounds["original"][:, at]))
            self.assertTrue((self.tmp / layout / "compare.json").exists())

    def test_the_models_come_from_the_config(self):
        (self.tmp / "small").mkdir()
        config = load_config(models={"folder": str(self.tmp), "threads": 2, "recogniser": {"model": "small"},
                                     "checker": {"engine": "faster-whisper", "model": "small"},
                                     "separator": {"model": "other.onnx"}})
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CLEAN_AUDIO_MODELS", None)
            ear, voice = build.make_recogniser("recogniser", config), build.make_separator(config)
            self.assertEqual((ear.model, ear.threads), (self.tmp / "small", 2))
            self.assertIsInstance(build.make_recogniser("checker", config), FasterWhisper)
            self.assertEqual((voice.path, voice.threads, voice.sha256), (self.tmp / "other.onnx", 2, VOC_FT_SHA256))
            os.environ["CLEAN_AUDIO_MODELS"] = "/env"
            self.assertEqual(build.make_separator(config).path, Path("/env/other.onnx"))
            self.assertEqual(build.make_separator(config, "/given").path, Path("/given/other.onnx"))
        config["models"]["separator"]["sha256"] = "abc"
        self.assertEqual(build.make_separator(config).sha256, "abc")
        config["models"]["recogniser"]["engine"] = "other"
        with self.assertRaises(ValueError):
            build.make_recogniser("recogniser", config)

    def test_process_writes_only_to_its_folder(self):
        clip = make_clip(self.tmp / "a.mkv", LINES, extras=False)
        words = Path(__file__).parent.parent / "words.example.json"
        spoken = " ".join(LINES).split()
        with mock.patch.object(build, "make_recogniser", lambda which, *a: Ear(spoken, which, aligns=True)), \
                mock.patch.object(build, "make_separator", lambda *a: TrueBackground(clip)), \
                mock.patch.object(build, "ClaudeJudge", lambda config: FixedJudge()):
            before = clip.path.read_bytes()
            code, out, err = self.call("process", clip.path, "--kind", "film", "--words", words, "--models", "x",
                                       "--out", self.tmp / "out")
        self.assertEqual((code, err, json.loads(out)["removed"]), (0, "", 1))
        self.assertEqual({p.name for p in (self.tmp / "out").iterdir()},
                         {"clean.m4a", "clean.srt", "record.json", "transcript.json", "details.json", "heard.json"})
        self.assertEqual(clip.path.read_bytes(), before)

    def test_refusals(self):
        library = self.tmp / "library"
        library.mkdir()
        (self.tmp / "config.json").write_text(json.dumps({"library_root": str(library)}))
        clip = make_clip(library / "a.mkv", LINES[:1], extras=False)
        (self.tmp / "cuts.txt").write_text("1 2 look\n")
        rest = ["--cuts", self.tmp / "cuts.txt", "--config", self.tmp / "config.json", "--out"]
        for out in (library, library / "new"):
            with self.assertRaises(SystemExit):
                self.call("cut", clip.path, *rest, out)
        code, _, err = self.call("cut", clip.path, *rest, self.tmp / "out")  # stereo needs a model
        self.assertEqual(code, 1)
        self.assertIn("no voice model at /var/lib/clean-audio/models/", err)
        (self.tmp / "cuts.txt").write_text("100 200\n")
        code, _, err = self.call("cut", clip.path, "--method", "silence", *rest, self.tmp / "out")
        self.assertEqual((code, "past the end" in err), (1, True))
        self.assertEqual([p.name for p in library.iterdir()], ["a.mkv"])


if __name__ == "__main__":
    unittest.main()
