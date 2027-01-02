"""Which tracks are chosen for a viewer: through the API, and in the real web client that the pinned container
serves, driven by Chromium. Also what saving the web client's settings pages does to the language codes."""
import json
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

from . import web
from .releaser import Releaser
from .testkit import PASSWORD, Server, need_docker, pinned_image, video

SCRIPT = Path(__file__).with_name("web_client.js")
MIS_MKV, MIS_MP4, QAA_MKV, QAA_MP4, PLAIN_MKV, PLAIN_MP4 = (
    f"movies/Library/{name} (2001)/{name} (2001).{kind}" for name, kind in (
        ("Turnip", "mkv"), ("Pumpkin", "mp4"), ("Cucumber", "mkv"), ("Marrow", "mp4"), ("Radish", "mkv"), ("Leek", "mp4")))


def episode(n: int) -> str:
    return f"series/Library/Garden Tales/Season 01/Garden Tales - S01E{n:02}.mkv"



class Tracks(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        need_docker(pinned_image("jellyfin/compose.yaml", "jellyfin"))
        cls.server = s = Server(monitor_delay=600)
        cls.addClassCleanup(s.close)
        for title in (MIS_MKV, MIS_MP4, episode(1), episode(2)):
            s.finish(title, repeat=12)
        for title in (QAA_MKV, QAA_MP4):
            s.finish(title, "qaa", repeat=12)
        for title in (PLAIN_MKV, PLAIN_MP4):
            video(s.library / title, None, repeat=12)
            s.record(title, status="nothing-to-remove")
            s.truth[title] = (s.library / title).stat().st_ino
        video(s.library / episode(3), None, repeat=12)   # not ready
        s.scan()
        cls.use("mis")
        cls.ids = {t: r["Id"] for t, r in s.by_path().items()}

    @classmethod
    def use(cls, code: str) -> None:
        config = cls.server.config()
        config["levels"]["launch"]["code"] = code
        releaser = Releaser(config)
        releaser.reconcile(dry_run=False)
        assert not releaser.last_problems, releaser.last_problems

    def preferences(self) -> tuple[str, str]:
        user = self.server.jf.get(f"Users/{self.server.viewer_id}")["Configuration"]
        return user["AudioLanguagePreference"], user["SubtitleLanguagePreference"]

    def chosen(self, title: str) -> tuple:
        """(language, title) of the audio and the subtitle the server picks for the viewer."""
        s = self.server
        source = s.viewer.call("POST", f"Items/{self.ids[title]}/PlaybackInfo", {"userId": s.viewer_id}, {})["MediaSources"][0]
        streams = {m["Index"]: (m.get("Language"), m.get("Title")) for m in source["MediaStreams"]}
        return streams.get(source.get("DefaultAudioStreamIndex")), streams.get(source.get("DefaultSubtitleStreamIndex"))

    def browse(self, **job) -> dict:
        s = self.server
        try:
            done = subprocess.run(["node", str(SCRIPT), json.dumps({"url": s.container.url, "user": "viewer", "password": PASSWORD,
                                   "screenshot": os.environ.get("CLEAN_AUDIO_SCREENSHOT"), **job})],
                                  capture_output=True, text=True, timeout=240)
        except FileNotFoundError:
            self.skip_loudly("no node")
        if "Cannot find module 'playwright'" in done.stderr or "Executable doesn't exist" in done.stderr:
            self.skip_loudly("no Playwright browser")
        self.assertEqual(done.returncode, 0, done.stderr[-2000:])
        out = json.loads(done.stdout)
        self.assertNotIn("failed", out)
        return out

    def skip_loudly(self, why: str) -> None:
        print(f"\nSKIPPED, NOT TESTED: the web client ({why})", file=sys.stderr)
        self.skipTest(why)

    def test_1_api(self) -> None:
        for code, films in (("mis", (MIS_MKV, MIS_MP4)), ("qaa", (QAA_MKV, QAA_MP4))):
            self.use(code)
            # Everything is tagged by hand here, so that each code is also tried on films without its track.
            for title in (MIS_MKV, MIS_MP4, QAA_MKV, QAA_MP4):
                self.server.jf.edit(self.ids[title], Tags=["clean-ready"])
            for title in films:
                with self.subTest(code=code, title=title):
                    audio, subtitle = self.chosen(title)
                    self.assertEqual((audio[0], subtitle[0]), (code, code))   # not the English original
            for title in (PLAIN_MKV, PLAIN_MP4):                            # no such track: the default one
                with self.subTest(code=code, title=title):
                    audio, subtitle = self.chosen(title)
                    self.assertEqual(audio[0], "eng")
                    self.assertNotEqual(audio[1], "Commentary")
                    self.assertIsNone(subtitle)

    def test_2_a_pick_of_the_original_does_not_stick(self) -> None:
        self.use("mis")
        s, item = self.server, self.ids[MIS_MKV]
        body = {"ItemId": item, "MediaSourceId": item, "AudioStreamIndex": 1, "SubtitleStreamIndex": 5, "PositionTicks": 0}
        s.viewer.call("POST", "Sessions/Playing", body=body)
        s.viewer.call("POST", "Sessions/Playing/Stopped", body={**body, "PositionTicks": 10**8})
        self.assertEqual([t[0] for t in self.chosen(MIS_MKV)], ["mis", "mis"])

    def test_3_web_client_with_mis(self) -> None:
        self.use("mis")
        out = self.browse(play=[self.ids[t] for t in (MIS_MKV, MIS_MP4, PLAIN_MKV)], thenNext=self.ids[episode(1)], settings=True)
        for played in out["played"][:2]:
            self.assertEqual(len(played["audio"]["chosen"]), 1, played)
            self.assertIn("Clean", played["audio"]["chosen"][0])
            self.assertIn("Uncoded languages", played["subtitles"]["chosen"][0])
            self.assertEqual(int(played["streamAudio"]), played["chosenAudio"])  # what is really streamed
        plain = out["played"][2]
        self.assertIn("Main - English", plain["audio"]["chosen"][0])
        self.assertIn(plain["subtitles"]["chosen"], (["Off"], []))
        following = out["next"]
        self.assertIn(self.ids[episode(2)], following["next"]["asked"].replace("-", ""))
        self.assertIn("Clean", following["next"]["audio"]["chosen"][0])
        self.assertIn("Uncoded languages", following["next"]["subtitles"]["chosen"][0])
        self.assertNotIn(self.ids[episode(3)], following["opened"])     # autoplay never reaches the unready one
        self.assertFalse(following["stillPlaying"])
        self.assertEqual(out["settings"], {"mypreferencesplayback": "mis", "mypreferencessubtitles": "mis"})
        self.assertEqual(self.preferences(), ("mis", "mis"))
        print(f"\nMEASURED: the web client plays the clean track, but not as direct play: {out['played'][0]['why']}; "
              f"the plain film: {plain['why'] or 'direct play'}", file=sys.stderr)

    def test_5_our_tags_and_the_odd_name_stay_off_the_pages(self) -> None:
        self.use("mis")
        for title, tags in ((MIS_MKV, ["first", "clean-ready", "vegetable"]), (MIS_MP4, ["clean-ready"]),
                            (PLAIN_MKV, ["vegetable", "clean-ready"])):
            self.server.jf.edit(self.ids[title], Tags=tags)
        script = web.SCRIPT.read_text(encoding="utf-8").replace("'__TAGS__'", '["clean-ready", "clean-pending"]')
        out = self.browse(tidy={"ids": [self.ids[t] for t in (MIS_MKV, MIS_MP4, PLAIN_MKV)], "script": script})["tidied"]
        self.assertEqual([p["tags"].count("clean-ready") for p in out["before"]], [1, 1, 1], out)
        self.assertTrue(any("Uncoded languages" in name for name in out["before"][0]["subtitles"]), out)
        self.assertEqual([re.sub(r"\s+", " ", p["tags"]) for p in out["after"]],
                         ["Tags: first, vegetable", "", "Tags: vegetable", "Tags: first, vegetable"])
        for before, after in zip(out["before"], out["after"]):
            self.assertEqual(after["subtitles"], [n.replace(" - Uncoded languages", "") for n in before["subtitles"]])

    def test_4_web_client_with_qaa(self) -> None:
        self.use("qaa")
        out = self.browse(play=[self.ids[QAA_MKV], self.ids[QAA_MP4]], settings=True)
        for played in out["played"]:
            self.assertRegex(played["audio"]["chosen"][0], "(?i)qaa|clean")
            self.assertRegex(played["subtitles"]["chosen"][0], "(?i)qaa|clean")
            self.assertEqual(int(played["streamAudio"]), played["chosenAudio"])
        # Just opening and saving the settings pages wipes it; the reconciler puts it back.
        self.assertEqual(out["settings"], {"mypreferencesplayback": "", "mypreferencessubtitles": ""})
        self.assertEqual(self.preferences(), ("", ""))
        audio, _ = self.chosen(QAA_MKV)
        self.assertEqual(audio[0], "eng")                               # until then the original plays
        self.use("qaa")
        self.assertEqual(self.preferences(), ("qaa", "qaa"))
        self.assertEqual(self.chosen(QAA_MKV)[0][0], "qaa")


if __name__ == "__main__":
    unittest.main()
