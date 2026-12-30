"""All four areas on one generated film and one generated series, with the pinned Jellyfin deciding what is visible.

For real: the sound, the muxing, the swap, Jellyfin, the import script. Stand-ins: the recognisers, the separator and
the judge, except in test_with_real_models, where only the judge is one.
"""
import contextlib
import functools
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

import run
from contract import job, media
from contract.config import WordList, load_config
from contract.record import NOTHING, READY, Store
from eval import replay
from eval.__main__ import main as eval_main
from eval.testset import HELD_BACK, TestSet
from eval.widesearch import search_title
from files.fixtures import AnyDrive, Quiet, decodes, sha
from files.replacer import SafeReplacer
from jellyfin.testkit import Server, need_docker, pinned_image
from pipeline.__main__ import main as pipeline_main
from pipeline.build import make_pipeline
from pipeline.judge import decide
from pipeline.run import CleanPipeline
from pipeline.standins import Ear, FixedJudge, TrueBackground

HERE = Path(__file__).resolve().parent.parent
WORDS = WordList.load(HERE / "words.example.json")
FILM = "movies/Library/The Garden (2001)/The Garden (2001).mkv"
SHOW = "series/Library/Garden Tales/Season 01/Garden Tales - S01E0"
E1, E2, E3 = f"{SHOW}1.mkv", f"{SHOW}2.mkv", f"{SHOW}3.avi"
FILM_LINES = ["We should look at the garden today.", "What the banana are you doing?", "Nothing at all my friend.",
              "He called me a turnip yesterday."]
EPISODE_LINES = ["Come and see the river today.", "This banana road is very long.", "We can walk home together."]
QUIET_LINES = ["Come and see the river today.", "The road is very long.", "We can walk home together."]


def spoken(*scripts):
    return {w.strip(".,?!") for lines in scripts for line in lines for w in line.split()}


def judge_script(request):
    """Better cuts for "What the banana", a story moment for the turnip, everything else as flagged."""
    text = {t["i"]: t["text"] for t in request["dialogue"]}
    out = []
    for f in request["flagged"]:
        first, last = f["tokens"][0], f["tokens"][-1]
        if f["category"] == "slur":
            out.append({"id": f["id"], "decision": "keep", "keep_kind": "story", "cut": None, "reason": "the scene is about it"})
            continue
        if text.get(first - 1) == "the" and text.get(first - 2) == "What":
            first -= 1
        out.append({"id": f["id"], "decision": "remove", "keep_kind": None, "cut": [first, last], "reason": "anger"})
    return json.dumps({"decisions": out})


class Household:
    """The library, the job and its state. `judge` and the models can be swapped."""

    def __init__(self, config, drive_root):
        self.cfg, self.store = config, Store(config["state_dir"])
        self.root, self.clips, self.time = Path(config["library_root"]), {}, None
        self.drive_root = drive_root

    def put(self, title, lines, layout, **kw):
        path = self.root / title
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".new{path.suffix}")
        clip = media.make_clip(tmp, lines, layout, **kw)
        os.replace(tmp, path)
        self.clips[title] = clip
        return clip

    def replacer(self, later=0.0):
        import time
        clock = lambda: time.time() + later  # noqa: E731
        return SafeReplacer(self.cfg, clock=clock, drive=AnyDrive(self.cfg, errors=Quiet(), clock=clock))

    def pipeline(self, title):
        words = spoken(FILM_LINES, EPISODE_LINES, QUIET_LINES)
        return CleanPipeline(self.cfg, WORDS, Ear(words, "stand-in:first"), Ear(words, "stand-in:second", aligns=True),
                             FixedJudge(judge_script), TrueBackground(self.clips[title]), self.store)

    def run(self, title, releaser=None, dry_run=False, pipeline=None):
        kind = "film" if title.startswith("movies/") else "episode"
        return job.run_title(title, kind, self.cfg, self.store, pipeline or self.pipeline(title), self.replacer(),
                             releaser, dry_run=dry_run)


def clean_track(path):
    streams = json.loads(media.run(["ffprobe", "-v", "error", "-show_streams", "-of", "json", path]).stdout)["streams"]
    sound = [s for s in streams if s["codec_type"] == "audio"]
    n = next(i for i, s in enumerate(sound) if s["tags"].get("language") == "mis")
    subs = [s for s in streams if s["codec_type"] == "subtitle"]
    m = next(i for i, s in enumerate(subs) if s["tags"].get("language") == "mis")
    text = media.run(["ffmpeg", "-v", "error", "-i", path, "-map", f"0:s:{m}", "-f", "srt", "-"]).stdout.decode()
    return sound[n], media.read_audio(path, f"0:a:{n}"), text


class Sound(unittest.TestCase):
    def assertGone(self, clip, heard, word, channel):
        """The span holds the background and hardly any of the voice; the words around it are still there."""
        w = clip.find(word)[0]
        a, b = int(w.start * media.RATE), int(w.end * media.RATE)
        voice, left = clip.voice[channel, a:b], heard[channel, a:b] - clip.background[channel, a:b]
        self.assertLess(float(np.sqrt(np.mean(left ** 2))), 0.12 * float(np.sqrt(np.mean(voice ** 2))), word)

    def assertThere(self, clip, heard, word, channel):
        w = clip.find(word)[0]
        a, b = int(w.start * media.RATE), int(w.end * media.RATE)
        best = max(np.corrcoef(heard[channel, a + o:b + o], clip.mix[channel, a:b])[0, 1] for o in range(-150, 151, 3))
        self.assertGreater(best, 0.9, word)


class Together(Sound):
    @classmethod
    def setUpClass(cls):
        need_docker(pinned_image("jellyfin/compose.yaml", "jellyfin"))
        need_docker(pinned_image("media-arr/compose.yaml", "sonarr"))
        cls.server = s = Server(monitor_delay=1)
        cls.addClassCleanup(s.close)
        cls.home = Household({**s.config(), "holding_dir": str(s.tmp / "holding"), "words_file": str(HERE / "words.example.json"),
                              "files": {**s.config()["files"], "min_free_gb": 0},
                              "tuning": {**s.config()["tuning"], "held_back_titles": 1}}, s.tmp)

    def shown(self, title):
        s = self.server
        item = s.by_path().get(title)
        self.assertIsNotNone(item, f"Jellyfin doesn't have {title}")
        return "the item page" in s.seen(item)

    def pass_(self):
        releaser = self.server.releaser()
        releaser.reconcile(dry_run=False)
        self.assertEqual(releaser.last_problems, [])
        return releaser

    def test_1_from_new_files_to_visible_titles(self):
        s, home = self.server, self.home
        film = home.put(FILM, FILM_LINES, "5.1")
        first = home.put(E1, EPISODE_LINES, "stereo")
        home.put(E2, QUIET_LINES, "stereo", extras=False)
        home.put(E3, EPISODE_LINES, "stereo")
        before = {t: sha(home.root / t) for t in home.clips}
        s.scan()
        # The viewer watched the AVI before any of this existed; that has to survive its new name.
        s.jf.call("POST", f"UserPlayedItems/{s.by_path()[E3]['Id']}", {"userId": s.viewer_id})
        releaser = self.pass_()
        self.assertEqual([t for t in before if self.shown(t)], [])

        self.assertEqual(home.run(FILM, releaser, dry_run=True).status, "processing")
        self.assertEqual({t: sha(home.root / t) for t in before}, before)
        self.assertIsNone(home.store.load(FILM))

        records = {t: home.run(t, releaser) for t in before}
        self.assertEqual([r.error for r in records.values()], [None] * 4)
        self.assertEqual([r.status for r in records.values()], [READY, READY, NOTHING, READY])
        self.assertEqual(sha(home.root / E2), before[E2])
        self.assertEqual([(w.text, w.decision, w.keep_kind) for w in records[FILM].words],
                         [("banana", "remove", None), ("turnip", "keep", "story")])
        self.assertFalse((home.root / E3).exists())
        new = E3.replace(".avi", ".mkv")

        for title, clip, channel, layout in ((FILM, film, media.CENTRE, "5.1"), (E1, first, 0, "stereo")):
            stream, heard, text = clean_track(home.root / title)
            self.assertEqual((stream["channel_layout"], stream["codec_name"]), (layout, "aac"))
            self.assertGone(clip, heard, "banana", channel)
            self.assertNotIn("banana", text.lower())
            self.assertThere(clip, heard, "today" if title == FILM else "road", channel)
            self.assertTrue(decodes(home.root / title))
        self.assertIn("What are you doing?", clean_track(home.root / FILM)[2])
        self.assertIn("turnip", clean_track(home.root / FILM)[2])

        s.scan()
        for _ in range(3):  # the renamed episode's history needs Jellyfin to know the new file first
            job.finish_conversions(home.cfg, home.store, releaser)
            s.releaser().reconcile(dry_run=False)
        self.pass_()
        for title in (FILM, E1, E2, new):
            self.assertTrue(self.shown(title), title)
        played = s.viewer.get(f"Items/{s.by_path()[new]['Id']}", UserId=s.viewer_id)["UserData"]["Played"]
        self.assertTrue(played)
        self.assertFalse(home.store.load(new).history_pending)

        # The clean tracks pick themselves for the viewer, and the original for the admin.
        for title in (FILM, new):
            item = s.by_path()[title]["Id"]
            source = s.viewer.call("POST", f"Items/{item}/PlaybackInfo", {"UserId": s.viewer_id}, {})["MediaSources"][0]
            chosen = {st["Index"]: st for st in source["MediaStreams"]}
            self.assertEqual(chosen[source["DefaultAudioStreamIndex"]]["Language"], "mis")
            self.assertEqual(chosen[source["DefaultSubtitleStreamIndex"]]["Language"], "mis")

    def test_2_upgrade_hides_it_until_it_is_done_again(self):
        s, home = self.server, self.home
        with s.watched() as sightings:
            for title in (FILM, E1, E2, E3.replace(".avi", ".mkv")):
                s.truth[title] = (home.root / title).stat().st_ino
            (home.root / FILM).unlink()
            s.script(FILM)
            clip = home.put(FILM, FILM_LINES[:2], "stereo")
            s.scan()
            self.pass_()
            self.assertFalse(self.shown(FILM))
            s.truth.pop(FILM)
            original = home.root / FILM
            record = home.run(FILM, s.releaser())
            self.assertEqual((record.status, record.error), (READY, None))
            s.truth[FILM] = original.stat().st_ino
            self.assertGone(clip, clean_track(original)[1], "banana", 0)
            s.scan()
            self.pass_()
            self.assertTrue(self.shown(FILM))
        self.assertEqual(sightings, [])

    def test_3_a_day_later_the_originals_go(self):
        home = self.home
        early = home.replacer().finish_held(dry_run=False)
        self.assertTrue(any((home.root.parent / "holding").iterdir()), early)
        home.replacer(later=25 * 3600).finish_held(dry_run=False)
        left = [p for p in (home.root.parent / "holding").rglob("*") if p.is_file()]
        self.assertEqual(left, [])
        for record in home.store.all():
            self.assertTrue(record.output.matches(home.root / record.title), record.title)
            self.assertTrue(decodes(home.root / record.title))
        self.assertEqual([p.name for p in home.root.rglob(".*")], [])

    def test_4_the_saved_transcripts_replay_and_compare(self):
        home, cfg = self.home, self.home.cfg
        tests = TestSet(cfg["state_dir"])
        search_title(tests, home.store.load_transcript(E1), WORDS, HELD_BACK)
        cache = Path(cfg["state_dir"]) / "cache"

        def run(words, label):
            judge = FixedJudge(judge_script)
            version = replay.version_for(cfg, words, judge, replay.recogniser_of(home.store))
            done = replay.replay(home.store, replay.transcripts(home.store), decide, words, judge, cfg, version, cache, label)
            self.assertEqual(done.failed, {})
            path = Path(cfg["state_dir"]) / f"{label}.json"
            done.save(path)
            return done, str(path)
        now, old = run(WordList.parse({"slur": {"words": ["turnip"]}}), "7")
        better, new = run(WORDS, "8")
        preview = replay.preview(now, better)
        self.assertGreater(preview.more, 0)
        config = Path(cfg["state_dir"]) / "config.json"
        config.write_text(json.dumps({k: cfg[k] for k in ("state_dir", "library_root", "words_file", "tuning")}))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            replay.import_run(tests, better)
            refused = eval_main(["--config", str(config), "compare", old, new])
            title = tests.load(E1)
            for mark in title.marks:
                mark.verdict, mark.judged_by = "remove", "owner"
            tests.save(title)
            accepted = eval_main(["--config", str(config), "compare", old, new])
            worse = eval_main(["--config", str(config), "compare", new, old])
        self.assertEqual((refused, accepted, worse), (1, 0, 1), out.getvalue())
        self.assertEqual(replay.from_records(home.store).failed, {})


    def test_5_the_commands_for_m0_and_m1(self):
        """The steps of the owner's M0 checklist: cut by hand, put in, reconcile. Then the M1 command."""
        s, home = self.server, self.home
        by_hand, other = (f"movies/Library/{n}/{n}.mkv" for n in ("By Hand (2002)", "By Machine (2003)"))
        clip = home.put(by_hand, FILM_LINES, "5.1")
        home.put(other, FILM_LINES, "stereo")
        s.scan()
        self.pass_()
        config, cuts, out = s.tmp / "run.json", s.tmp / "cuts.txt", s.tmp / "by-hand"
        config.write_text(json.dumps(home.cfg))
        w = clip.find("banana")[0]
        cuts.write_text(f"{w.start - 0.03} {w.end + 0.03} banana\n")
        before = sha(home.root / by_hand)

        def command(*args):
            text = io.StringIO()
            drive = functools.partial(SafeReplacer, drive=AnyDrive(home.cfg, errors=Quiet()))
            with contextlib.redirect_stdout(text), contextlib.redirect_stderr(text), \
                    mock.patch.object(run, "SafeReplacer", drive), \
                    mock.patch.object(run, "judge_as", lambda *a: FixedJudge(judge_script)), \
                    mock.patch("pipeline.build.make_pipeline", lambda *a, **kw: home.pipeline(other)):
                return run.main(["--config", str(config), *map(str, args)]), text.getvalue()
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(pipeline_main(["cut", str(home.root / by_hand), "--cuts", str(cuts), "--method", "centre-mute",
                                            "--out", str(out), "--config", str(config)]), 0)
        made = {p.suffix: p for p in out.iterdir()}
        add = ("add", by_hand, "--audio", made[".m4a"], "--srt", made[".srt"])
        code, text = command(*add)
        self.assertEqual(code, 0, text)
        self.assertEqual((sha(home.root / by_hand), home.store.load(by_hand)), (before, None))
        for args in (add, ("title", other)):
            code, text = command(*args, "--apply")
            self.assertEqual(code, 0, text)
        self.assertNotIn("banana", clean_track(home.root / by_hand)[2].lower())
        self.assertEqual(command("title", "movies/none.mkv")[0], 1)
        s.scan()
        self.pass_()
        self.assertTrue(self.shown(by_hand))
        self.assertTrue(self.shown(other))
        for name in ("recover", "finish"):
            self.assertEqual(command(name, "--apply")[0], 0)


class RealModels(Sound):
    def test_with_real_models(self):
        if not os.environ.get("CLEAN_AUDIO_MODELS"):
            print("\nSKIPPED, NOT TESTED: CLEAN_AUDIO_MODELS isn't set", file=sys.stderr)
            self.skipTest("no models")
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        home = Household(load_config(library_root=str(tmp / "library"), state_dir=str(tmp / "state"),
                                     holding_dir=str(tmp / "holding"), files={"min_free_gb": 0}), tmp)
        for title, layout, channel in ((FILM, "5.1", media.CENTRE), (E1, "stereo", 0)):
            with self.subTest(layout):
                clip = home.put(title, FILM_LINES[:3], layout)
                pipeline = make_pipeline(home.cfg, WORDS, judge=FixedJudge(judge_script), store=home.store)
                record = home.run(title, pipeline=pipeline)
                self.assertEqual((record.status, record.error, record.hold_reason), (READY, None, None))
                _, heard, text = clean_track(home.root / title)
                self.assertNotIn("banana", text.lower())
                self.assertGone(clip, heard, "banana", channel)
                self.assertThere(clip, heard, "doing", channel)
                self.assertNotIn("banana", " ".join(t.text.lower() for t in home.store.load_heard(title).tokens))


if __name__ == "__main__":
    unittest.main()
