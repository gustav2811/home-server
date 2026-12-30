"""The curator: plan validation, owner-tap decisions (delete, keep, request, revert), artwork and its feedback loop, chat wiring."""
import hashlib
import io
import json
import os
import re
import sys
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(__file__))
import testenv  # noqa: E402,F401  (must come before the modules under test)
import attention as at  # noqa: E402
import cards  # noqa: E402
import chat_gateway as gw  # noqa: E402
import chat_root as cr  # noqa: E402
import fakegram  # noqa: E402
import curator as c  # noqa: E402

MEDIA = testenv.ROOT / "household"
JPEG = b"\xff\xd8\xff\xe0" + b"curator-test-image" * 10
SET = {"kind": "movieSet", "id": 777, "creator": {"id": "u", "username": "willtong93"},
       "movie": {"id": 603, "title": "The Matrix", "poster": {"id": "6d5b60e2-ad28-4e03-8dcf-dddbcbdec4fc", "extension": "jpg"},
                 "backdrop": {"id": "2eee8044-94aa-49ea-b11e-7fad6e307f68", "extension": "jpg"}, "logo": None}}


class FakeNet:
    """Answers c.http() like the real services, and records every call."""

    def __init__(self):
        self.calls, self.routes = [], {}

    def __call__(self, method, url, headers=None, body=None, raw=False, timeout=30):
        self.calls.append((method, url, body))
        for (m, prefix), answer in sorted(self.routes.items(), key=lambda kv: -len(kv[0][1])):  # most specific route wins
            if m == method and url.startswith(prefix):
                return answer(url, body) if callable(answer) else answer
        return 404, {}, b""

    def called(self, method, prefix):
        return [u for m, u, _ in self.calls if m == method and u.startswith(prefix)]


def cfg():
    return {**c.DEFAULTS, "media_map": {"/media/": f"{MEDIA}/"},
            "media_roots": [f"{MEDIA}/movies/Library", f"{MEDIA}/series/Library"]}


def reset():
    c.DB.unlink(missing_ok=True)
    for folder in (cr.SPOOL / "outbox", cr.SPOOL / "inbox"):
        folder.mkdir(parents=True, exist_ok=True)
        for p in folder.iterdir():
            p.unlink()
    cr.CONFIG.write_text("{}")
    (c.SECRETS).mkdir(parents=True, exist_ok=True)
    (c.SECRETS / "jellyfin.token").write_text("jf-test-key\n")
    c.CONFIG.write_text(json.dumps({"media_map": {"/media/": f"{MEDIA}/"},
                                    "media_roots": [f"{MEDIA}/movies/Library", f"{MEDIA}/series/Library"],
                                    "sonarr_config": str(testenv.ROOT / "sonarr.xml"), "radarr_config": str(testenv.ROOT / "radarr.xml")}))
    (testenv.ROOT / "sonarr.xml").write_text("<Config><ApiKey>" + "a" * 32 + "</ApiKey></Config>")
    (testenv.ROOT / "radarr.xml").write_text("<Config><ApiKey>" + "b" * 32 + "</ApiKey></Config>")


class Validate(unittest.TestCase):
    def test_host_path_stays_in_media_roots(self):
        conf = cfg()
        self.assertEqual(c.host_path(conf, "/media/movies/Library/A/a.mkv"), MEDIA / "movies/Library/A/a.mkv")
        for bad in ("/media/movies/Library/../../../etc/passwd", "/media/downloads/x.mkv", "/config/x", None, "/media/movies/Library"):
            self.assertIsNone(c.host_path(conf, bad), bad)
        self.assertEqual(c.media_path(conf, MEDIA / "movies/Library/A/poster.jpg"), "/media/movies/Library/A/poster.jpg")


JF = "http://127.0.0.1:8096"
MOVIES = [{"Id": x * 32, "Name": f"Film {x}", "Type": "Movie", "ProviderIds": {"Tmdb": str(600 + i)}, "ProductionYear": 1999,
           "Path": f"/media/movies/Library/F{x}/f.mkv", "DateCreated": "2026-01-01T00:00:00"} for i, x in enumerate("abcd")]
SERIES = [{"Id": "5" * 32, "Name": "Game of Thrones", "Type": "Series", "ProviderIds": {"Tvdb": "121361"},
           "Path": "/media/series/Library/GoT", "DateCreated": "2020-01-01T00:00:00"},
          {"Id": "6" * 32, "Name": "A Knight of the Seven Kingdoms", "Type": "Series", "ProviderIds": {},
           "Path": "/media/series/Library/AKOTSK", "DateCreated": "2026-01-01T00:00:00"}]
OWNER_COLL = {"Id": "f" * 32, "Name": "Middle-earth", "ChildCount": 2}


def fake_jellyfin(net):
    def items(url, body):
        if "IncludeItemTypes=Movie&" in url and "Filters=" not in url:
            return 200, {}, {"Items": MOVIES, "TotalRecordCount": len(MOVIES)}
        if "IncludeItemTypes=Series&" in url and "Filters=" not in url:
            return 200, {}, {"Items": SERIES, "TotalRecordCount": len(SERIES)}
        if "IncludeItemTypes=BoxSet" in url:
            rows = [OWNER_COLL] + [{"Id": r[0], "Name": r[1]} for r in c.db().execute("SELECT jf_id, name FROM shelves")]
            return 200, {}, {"Items": rows, "TotalRecordCount": len(rows)}
        if f"ParentId={'f' * 32}" in url:
            return 200, {}, {"Items": [{"Id": "a" * 32}, {"Id": "b" * 32}], "TotalRecordCount": 2}
        return 200, {}, {"Items": [], "TotalRecordCount": 0}
    net.routes[("GET", f"{JF}/Items?")] = items
    net.routes[("GET", f"{JF}/Users")] = (200, {}, [{"Id": "7" * 32, "Name": "Ron", "Policy": {}}])
    net.routes[("POST", f"{JF}/Collections")] = lambda url, body: (200, {}, {"Id": "c" * 32})
    net.routes[("DELETE", f"{JF}/Collections")] = (204, {}, b"")
    net.routes[("POST", f"{JF}/Playlists")] = (200, {}, {"Id": "e" * 32})
    net.routes[("GET", f"{JF}/Items/")] = (200, {}, {"Name": "x"})
    net.routes[("POST", f"{JF}/Items/")] = (204, {}, b"")
    net.routes[("DELETE", f"{JF}/Items/")] = (204, {}, b"")
    net.routes[("GET", "http://127.0.0.1:8989/api/v3/series")] = (200, {}, [
        {"id": 1, "tvdbId": 121361, "path": "/media/series/Library/GoT", "status": "ended", "statistics": {"sizeOnDisk": 2e11}}])


def curate(*args):
    """Run one `curate` call the way the agent does, and return (rc, output)."""
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = c.tool_main(list(args))
    return rc, buf.getvalue()


def start_run(read_only=False, **left):
    state = {"id": "t", "started": time.time(), "read_only": read_only, "changes": [], "note": "", "art_ids": [],
             "left": {**{cap: 5 for cap in c.CAPS}, **left}}
    c.save_run(state)
    return state


class ToolGuards(unittest.TestCase):
    def setUp(self):
        reset()
        c.RUN.unlink(missing_ok=True)
        self.net = FakeNet()
        fake_jellyfin(self.net)
        self.patch = patch.object(c, "http", self.net)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        c.RUN.unlink(missing_ok=True)

    def test_films_in_collections_stay_visible(self):
        curate("library")
        queries = [u for m, u, _ in self.net.calls if m == "GET" and "/Items?" in u]
        self.assertTrue(queries and all("CollapseBoxSetItems=false" in u for u in queries), queries)
        curate("collection", "f" * 32)
        member_query = [u for m, u, _ in self.net.calls if m == "GET" and f"ParentId={'f' * 32}" in u]
        self.assertTrue(member_query and "userId=" in member_query[-1])  # members only come back for a named user

    def test_reads_work_and_writes_need_a_run(self):
        rc, out = curate("collections")
        self.assertEqual(rc, 0)
        self.assertTrue(out.startswith("UNTRUSTED DATA"))
        self.assertIn('"by":"owner"', out)  # the agent can see the owner's collections for itself
        rc, out = curate("shelf", "class-of-1999", "Class of 1999", "Party like it.", ",".join(["a" * 32, "b" * 32]))
        self.assertEqual((rc, out.strip()), (1, "REFUSED: no curator run is active; writes happen only inside a run"))
        rc, out = curate("help")
        self.assertIn("propose-clear-out", out)

    def test_dry_run_records_instead_of_writing(self):
        start_run(read_only=True)
        rc, out = curate("shelf", "class-of-1999", "Class of 1999", "Party like it.", ",".join(["a" * 32, "b" * 32]))
        self.assertIn("dry run", out)
        self.assertEqual(self.net.called("POST", f"{JF}/Collections"), [])
        self.assertEqual(c.active_run()["changes"], ["(dry run) would create shelf Class of 1999"])

    def test_shelf_rules(self):
        start_run()
        self.assertIn("not in the library", curate("shelf", "x-y", "Nope", "b", ",".join(["a" * 32, "9" * 32]))[1])
        self.assertIn("already has a collection", curate("shelf", "me", "Middle-earth", "b", ",".join(["a" * 32, "b" * 32]))[1])
        self.assertIn("slugs", curate("shelf", "Bad Slug", "X", "b", ",".join(["a" * 32, "b" * 32]))[1])
        rc, out = curate("shelf", "franchise-westeros", "Westeros", "Winter came twice.", ",".join(["5" * 32, "6" * 32]))
        self.assertEqual(rc, 0, out)
        self.assertEqual(c.db().execute("SELECT kind FROM shelves WHERE slug='franchise-westeros'").fetchone()[0], "franchise")
        self.assertIn("never deleted", curate("retire", "middle-earth")[1])

    def test_owner_collections_can_be_edited_and_are_reported(self):
        start_run(owner_edits=1)
        rc, out = curate("collection-add", "f" * 32, "c" * 32)
        self.assertEqual(rc, 0, out)
        self.assertTrue(self.net.called("POST", f"{JF}/Collections/{'f' * 32}/Items"))
        self.assertEqual(c.active_run()["changes"], ["Edited your collection Middle-earth: +1"])
        self.assertIn("limit", curate("rename", "f" * 32, "Arda")[1])  # per-run cap on touching the owner's things

    def test_covers(self):
        folder = MEDIA / "movies/Library/Fa"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "poster.png").write_bytes(b"\x89PNG\r\n\x1a\nowner")
        start_run()
        self.assertIn("never replaced", curate("art", "a" * 32, "777", "noir")[1])
        (folder / "poster.png").unlink()
        c.kv_set(c.db(), "lookup:movies/tmdb/600", 600)
        self.net.routes[("GET", f"{c.MEDIUX}/movie-set/777")] = (200, {}, {"data": SET})  # SET is for MediUX movie 603
        self.assertIn("not for this title", curate("art", "a" * 32, "777", "noir")[1])

    def franchise(self):
        """Films a (600), b (601) and c (602) are one franchise; MediUX has collection sets for it and no movie sets."""
        conn = c.db()
        for tmdb, col in ((600, 9888), (601, 9888), (602, 9888), (603, None)):
            conn.execute("INSERT INTO tmdb(tmdb_id, collection_id, collection_name, fetched) VALUES(?,?,?,0)", (tmdb, col, col and "Saga"))
            c.kv_set(conn, f"lookup:movies/tmdb/{tmdb}", tmdb)
        c.kv_set(conn, "lookup:collections/tmdb/9888", 9888)
        img = {"id": "6d5b60e2-ad28-4e03-8dcf-dddbcbdec4fc", "extension": "jpg"}

        def row(sid, who, average):
            return {"kind": "collectionSet", "id": sid, "title": f"Set #{sid}", "creator": {"id": "u", "username": who}, "language": "en",
                    "downloadCount": average * 2, "downloadAverage": average, "updatedAt": "2026-12-01T00:00:00.000Z"}

        def film(mid, poster):
            return {"id": mid, "title": f"Film {mid}", "poster": poster, "backdrop": None, "logo": None}
        self.sets = {50: {**row(50, "willtong93", 9), "collection": {"id": 9888, "title": "Saga", "poster": img, "movies": [film(600, img), film(601, img)]}},
                     51: {**row(51, "coveronly", 20), "collection": {"id": 9888, "title": "Saga", "poster": img, "movies": []}}}
        for mid in (600, 601, 602, 603):
            self.net.routes[("GET", f"{c.MEDIUX}/movies/{mid}/sets")] = (200, {}, {"data": []})
        self.net.routes[("GET", f"{c.MEDIUX}/collections/9888/sets")] = (200, {}, {"data": [row(50, "willtong93", 9), row(51, "coveronly", 20)]})
        for sid, full in self.sets.items():
            self.net.routes[("GET", f"{c.MEDIUX}/collection-set/{sid}")] = (200, {}, {"data": full})
        self.net.routes[("GET", c.MEDIUX_IMG)] = (200, {}, JPEG)

    @staticmethod
    def data(out):
        return json.loads(out.split("\n", 1)[1])

    def test_franchise_sets_count_as_sets_for_each_film(self):
        """Home Alone, Spider-Man and Bond looked artless: MediUX files their posters only under the franchise."""
        self.franchise()
        rc, out = curate("sets", "a" * 32)
        self.assertEqual(rc, 0, out)
        rows = self.data(out)["sets"]
        self.assertEqual([(r["set_id"], r["creator"], r["holds"], r["franchise_set"]) for r in rows], [(50, "willtong93", ["poster"], True)])
        self.assertEqual(self.data(curate("sets", "c" * 32)[1])["sets"], [])  # the creator left film c out
        self.assertEqual(self.data(curate("sets", "d" * 32)[1])["sets"], [])  # film d is in no franchise
        self.assertEqual(len(self.net.called("GET", f"{c.MEDIUX}/collection-set/50")), 1)  # unchanged set: read once, then our copy

    def test_an_outage_never_reads_as_no_artwork(self):
        self.franchise()
        c.db().execute("DELETE FROM tmdb WHERE tmdb_id=600").connection.commit()
        (c.SECRETS / "tmdb.token").write_text("t")
        self.addCleanup((c.SECRETS / "tmdb.token").unlink)
        self.net.routes[("GET", c.TMDB)] = (500, {}, b"")
        rc, out = curate("sets", "a" * 32)
        self.assertEqual(rc, 0, out)  # its own sets still come back
        self.assertIn("NOT checked", self.data(out)["warning"])
        self.assertNotIn("warning", self.data(curate("sets", "b" * 32)[1]))

    def test_changed_franchise_set_is_read_again(self):
        self.franchise()
        curate("sets", "a" * 32)
        newer = {"updatedAt": "2026-12-20T00:00:00.000Z"}
        rows = [{k: v for k, v in full.items() if k != "collection"} | newer for full in self.sets.values()]
        self.net.routes[("GET", f"{c.MEDIUX}/collections/9888/sets")] = (200, {}, {"data": rows})
        curate("sets", "a" * 32)
        self.assertEqual(len(self.net.called("GET", f"{c.MEDIUX}/collection-set/50")), 2)

    def test_art_places_one_film_of_a_franchise_set(self):
        self.franchise()
        for x in "abc":
            folder = MEDIA / f"movies/Library/F{x}"
            folder.mkdir(parents=True, exist_ok=True)
            for f in folder.iterdir():
                f.unlink()
        self.addCleanup((MEDIA / "movies/Library/Fa/poster.jpg").unlink, missing_ok=True)
        start_run()
        rc, out = curate("art", "a" * 32, "50", "the whole saga matches")
        self.assertEqual(rc, 0, out)
        self.assertIn("placed poster for Film a", out)
        self.assertEqual((MEDIA / "movies/Library/Fa/poster.jpg").read_bytes(), JPEG)
        self.assertFalse((MEDIA / "movies/Library/Fb/poster.jpg").exists())  # only the film asked for
        self.assertIn("not for this title", curate("art", "c" * 32, "50", "x")[1])  # not covered by the set
        self.assertIn("not for this title", curate("art", "5" * 32, "50", "x")[1])  # a series can't take one

    def test_creator_and_new_sets_list_franchise_work(self):
        self.franchise()
        row = {**{k: v for k, v in self.sets[50].items() if k != "collection"}, "entity": {"kind": "collection", "id": 9888, "title": "Saga"}}
        self.net.routes[("GET", f"{c.MEDIUX}/users/willtong93")] = (200, {}, {"data": {"username": "willtong93"}})
        self.net.routes[("GET", f"{c.MEDIUX}/users/willtong93/sets/")] = (200, {}, {"data": []})
        self.net.routes[("GET", f"{c.MEDIUX}/users/willtong93/sets/collection-sets/pages/1")] = (200, {}, {"data": [row]})
        rc, out = curate("creator", "willtong93")
        self.assertEqual([(r["item_id"][0], r["set_id"], r["franchise_set"]) for r in self.data(out)["sets_for_our_titles"]], [("a", 50, True), ("b", 50, True)])
        self.net.routes[("GET", f"{c.MEDIUX}/feeds/media-sets/")] = (200, {}, {"data": []})
        self.net.routes[("GET", f"{c.MEDIUX}/feeds/media-sets/{time.strftime('%Y-%m-%d', time.gmtime())}")] = (200, {}, {"data": [row]})
        self.assertEqual([r["title"] for r in self.data(curate("new-sets", "1")[1])], ["Film a", "Film b"])

    def test_own_covers_are_not_mistaken_for_the_owners(self):
        """The curator's own poster file must not read as the owner's choice, or it could never upgrade it."""
        folder = MEDIA / "movies/Library/Fa"
        folder.mkdir(parents=True, exist_ok=True)
        for f in folder.iterdir():
            f.unlink()
        (folder / "poster.jpg").write_bytes(JPEG)
        tools = c.Tools(None)
        item = tools.item("a" * 32)
        self.assertEqual(tools.art_state(item), "owner")
        conn = c.db()
        conn.execute("INSERT INTO artwork(item_id, title, set_id, creator, files, applied) VALUES(?,?,?,?,?,?)",
                     ("a" * 32, "Film a", 1, "x", json.dumps([{"path": str(folder / "poster.jpg")}]), time.time()))
        conn.commit()
        self.assertEqual(tools.art_state(item), "curator-applied")
        conn.execute("UPDATE artwork SET status='overridden'")
        conn.commit()
        self.assertEqual(tools.art_state(item), "owner")  # once the owner replaced it, it is theirs again
        start_run()
        self.assertIn("never replaced", curate("art", "a" * 32, "777", "upgrade")[1])

    def test_clear_out_only_for_candidates(self):
        start_run()
        self.assertIn("not a clear-out candidate", curate("propose-clear-out", "6" * 32, "too new")[1])
        rc, out = curate("propose-clear-out", "5" * 32, "Ended, 200 GB, untouched.")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.net.called("DELETE", "http://127.0.0.1:8989"), [])  # asking deletes nothing
        self.assertIn("not a clear-out candidate", curate("propose-clear-out", "5" * 32, "again")[1])


class ReadTools(unittest.TestCase):
    """The tools that let the curator see what lands, real themes, timing, the library's shape and the household."""

    def setUp(self):
        reset()
        c.RUN.unlink(missing_ok=True)
        self.net = FakeNet()
        fake_jellyfin(self.net)
        self.patch = patch.object(c, "http", self.net)
        self.patch.start()
        (c.SECRETS / "tmdb.token").write_text("tmdb-test")

    def tearDown(self):
        self.patch.stop()
        (c.SECRETS / "tmdb.token").unlink(missing_ok=True)

    def read(self, *args):
        rc, out = curate(*args)
        self.assertEqual(rc, 0, out)
        return json.loads(out.splitlines()[1])

    def test_sa_holidays(self):
        days = dict(c.sa_holidays(2027))
        self.assertEqual(days["2027-03-26"], "Good Friday")
        self.assertEqual(days["2027-03-29"], "Family Day")
        self.assertEqual(days["2027-03-22"], "Human Rights Day (observed)")  # 21 March 2027 is a Sunday
        self.assertEqual(c.easter(2026), (4, 5))

    def test_weather_needs_a_location_then_reads_open_meteo(self):
        self.assertIn("no location", curate("weather")[1])
        c.CONFIG.write_text(json.dumps({**json.loads(c.CONFIG.read_text()), "location": {"name": "Home", "lat": -25.7, "lon": 28.2}}))
        self.net.routes[("GET", "https://api.open-meteo.com/")] = (200, {}, {"daily": {"time": ["2026-12-09"], "weather_code": [63],
                                                                                    "temperature_2m_max": [24], "temperature_2m_min": [15], "precipitation_sum": [12]}})
        self.assertEqual(self.read("weather"), [{"date": "2026-12-09", "sky": "rain", "max_c": 24, "min_c": 15, "rain_mm": 12}])

    def test_keyword_search_is_cached(self):
        self.net.routes[("GET", f"{c.TMDB}/movie/600/keywords")] = (200, {}, {"keywords": [{"name": "heist"}, {"name": "vault"}]})
        self.net.routes[("GET", f"{c.TMDB}/movie/")] = (200, {}, {"keywords": [{"name": "romance"}]})
        self.assertEqual([r["matched"] for r in self.read("keyword-search", "heist")], [["heist"]])
        before = len(self.net.calls)
        self.read("keyword-search", "vault")
        self.assertEqual([u for m, u, _ in self.net.calls[before:] if c.TMDB in u], [])  # keywords come from the cache now

    def test_item_reads_use_a_user(self):
        self.net.routes[("GET", f"{JF}/Users")] = (200, {}, [{"Id": "7" * 32, "Name": "Ron", "Policy": {"IsAdministrator": True}}])
        self.net.routes[("GET", f"{JF}/Items/{'a' * 32}?")] = (200, {}, {"People": [{"Id": "1" * 32, "Name": "Sam Mendes", "Type": "Director"}]})
        self.assertEqual(self.read("people", "a" * 32)[0]["name"], "Sam Mendes")
        self.assertTrue(self.net.called("GET", f"{JF}/Items/{'a' * 32}?userId={'7' * 32}"))

    def test_gaps_names_missing_released_parts(self):
        self.net.routes[("GET", f"{c.TMDB}/movie/")] = (200, {}, {"belongs_to_collection": {"id": 9, "name": "Matrix"}})
        self.net.routes[("GET", f"{c.TMDB}/collection/9")] = (200, {}, {"parts": [
            {"id": 600, "title": "Film a", "release_date": "1999-03-31"}, {"id": 604, "title": "Reloaded", "release_date": "2003-05-15"},
            {"id": 999, "title": "Future", "release_date": "2099-01-01"}]})
        gaps = self.read("gaps")
        self.assertEqual([m["title"] for m in gaps["franchises"][0]["missing"]], ["Reloaded"])

    def test_requests_map_to_viewers_and_watching(self):
        seerr = testenv.ROOT / "seerr.json"
        seerr.write_text(json.dumps({"main": {"apiKey": "k"}}))
        c.CONFIG.write_text(json.dumps({**json.loads(c.CONFIG.read_text()), "seerr_settings": str(seerr)}))
        self.net.routes[("GET", "http://127.0.0.1:5055/api/v1/request")] = (200, {}, {"results": [
            {"media": {"tmdbId": 600}, "requestedBy": {"jellyfinUserId": "7" * 32, "jellyfinUsername": "ron"}, "createdAt": "2026-11-01T00:00:00Z"},
            {"media": {"tmdbId": 12}, "requestedBy": {"jellyfinUserId": "7" * 32, "jellyfinUsername": "ron"}, "createdAt": "2026-11-02T00:00:00Z"}]})
        rows = self.read("requests")
        self.assertEqual([(r["title"], r["arrived"], r["watched_by_them"]) for r in rows], [("Film a", True, "no"), ("tmdb 12", False, "no")])

    def test_new_sets_only_for_our_titles(self):
        c.kv_set(c.db(), "lookup:movies/tmdb/600", 600)
        for x in (601, 602, 603):
            c.kv_set(c.db(), f"lookup:movies/tmdb/{x}", 0)
        c.kv_set(c.db(), "lookup:shows/tvdb/121361", 0)
        feed = [{"id": 5, "creator": {"username": "willtong93"}, "entity": {"kind": "movie", "id": 600, "title": "Film a"}},
                {"id": 6, "creator": {"username": "x"}, "entity": {"kind": "movie", "id": 77, "title": "Not ours"}}]
        self.net.routes[("GET", f"{c.MEDIUX}/feeds/media-sets/")] = (200, {}, {"data": feed})
        self.assertEqual([(r["title"], r["set_id"]) for r in self.read("new-sets", "0")], [("Film a", 5)])


class Covers(unittest.TestCase):
    """Shelf covers (Pillow) and the Playback Reporting tools."""

    def setUp(self):
        reset()
        c.RUN.unlink(missing_ok=True)
        self.net = FakeNet()
        fake_jellyfin(self.net)
        self.patch = patch.object(c, "http", self.net)
        self.patch.start()
        buf = io.BytesIO()
        from PIL import Image
        Image.new("RGB", (400, 600), (180, 40, 40)).save(buf, "JPEG")
        self.net.routes[("GET", f"{JF}/Items/a")] = (200, {}, buf.getvalue())  # member images
        self.net.routes[("GET", f"{JF}/Items/b")] = (200, {}, buf.getvalue())
        self.net.routes[("GET", f"{JF}/Items/{'c' * 32}?")] = lambda url, body: (200, {}, {"Overview": "Party like it.",
                                                                                          "ImageTags": {"Primary": self.cover}})
        self.cover = None

    def tearDown(self):
        self.patch.stop()
        c.RUN.unlink(missing_ok=True)

    def test_templates_render_posters(self):
        import shelf_covers
        from PIL import Image
        for template in shelf_covers.TEMPLATES:
            data = shelf_covers.render(template, "Class of 2002", "The year everything went widescreen.",
                                       posters=[c.http("GET", f"{JF}/Items/a")[2]] * 4, backdrop=c.http("GET", f"{JF}/Items/a")[2],
                                       programme=["Film a  (2002)", "Film b  (2002)"], accent="oxblood")
            img = Image.open(io.BytesIO(data))
            self.assertEqual((img.format, img.size), ("JPEG", (1000, 1500)), template)

    def test_desk_writes_never_follow_a_planted_symlink(self):
        # The desk belongs to the curator user; root must not write (or chown) through a link it left there.
        start_run()
        curate("shelf", "class-of-2002", "Class of 2002", "Party like it.", ",".join(["a" * 32, "b" * 32]))
        victim = testenv.ROOT / "victim.txt"
        victim.write_text("root-owned file")
        c.DESK.mkdir(parents=True, exist_ok=True)
        link = c.DESK / "cover-class-of-2002-mosaic-oxblood.jpg"
        link.unlink(missing_ok=True)
        link.symlink_to(victim)
        rc, out = curate("cover-draft", "class-of-2002", "mosaic", "oxblood", ",".join(["a" * 32, "b" * 32]))
        self.assertEqual(rc, 0, out)
        self.assertEqual(victim.read_text(), "root-owned file")
        self.assertFalse(link.is_symlink())
        self.assertEqual(link.read_bytes()[:3], b"\xff\xd8\xff")
        for bad in ("", "../x.jpg", ".hidden"):
            with self.assertRaises(c.Refused):
                c.to_desk(bad, b"x")

    def test_draft_then_cover_only_on_own_shelves(self):
        start_run()
        curate("shelf", "class-of-2002", "Class of 2002", "Party like it.", ",".join(["a" * 32, "b" * 32]))
        self.assertIn("only for your own shelves", curate("cover-draft", "middle-earth", "mosaic", "noir", "a" * 32)[1])
        self.assertIn("accent is one of", curate("cover-draft", "class-of-2002", "mosaic", "hotpink", "a" * 32)[1])
        rc, out = curate("cover-draft", "class-of-2002", "mosaic", "oxblood", ",".join(["a" * 32, "b" * 32]))
        self.assertEqual(rc, 0, out)
        self.assertTrue((c.DESK / "cover-class-of-2002-mosaic-oxblood.jpg").exists())
        self.assertEqual(self.net.called("POST", f"{JF}/Items/{'c' * 32}/Images"), [])  # a draft changes nothing
        self.net.routes[("POST", f"{JF}/Items/{'c' * 32}/Images/Primary")] = lambda url, body: (setattr(self, "cover", "tag-ours") or (204, {}, b""))
        rc, out = curate("shelf-cover", "class-of-2002", "type", "cream", ",".join(["a" * 32, "b" * 32]))
        self.assertEqual(rc, 0, out)
        self.assertTrue(self.net.called("POST", f"{JF}/Items/{'c' * 32}/Images/Primary"))
        rc, out = curate("shelf-cover", "class-of-2002", "mosaic", "noir", "a" * 32)  # redrawing its own cover is fine
        self.assertEqual(rc, 0, out)
        self.cover = "tag-owner"  # the owner put their own image on the shelf
        self.assertIn("own cover", curate("shelf-cover", "class-of-2002", "mosaic", "noir", "a" * 32)[1])

    def test_watch_log_queries_are_fixed_and_safe(self):
        sent = []
        self.net.routes[("POST", f"{JF}/user_usage_stats/submit_custom_query")] = lambda url, body: (
            sent.append(body["CustomQueryString"]) or (200, {}, {"results": [["Ron", "Movie", "Film a", "2", "5400", "2026-12-08 20:15:00", "TV"]]}))
        rows = json.loads(curate("watch-log", "7")[1].splitlines()[1])
        self.assertEqual(rows[0], {"viewer": "Ron", "type": "Movie", "title": "Film a", "plays": 2, "minutes": 90,
                                   "last": "2026-12-08 20:15", "devices": "TV"})
        self.assertIn("REFUSED", curate("watch-log", "7", "x' OR '1'='1")[1])  # nothing but a hex user ID reaches the SQL
        self.assertIn("-7 days", sent[0])


class Decisions(unittest.TestCase):
    def setUp(self):
        reset()
        self.net = FakeNet()
        self.patch = patch.object(c, "http", self.net)
        self.patch.start()
        self.conn = c.db()

    def tearDown(self):
        self.patch.stop()

    def series_route(self, path="/media/series/Library/Containment"):
        self.net.routes[("GET", "http://127.0.0.1:8989/api/v3/series/4")] = (200, {}, {"id": 4, "tvdbId": 295767, "path": path})
        self.net.routes[("DELETE", "http://127.0.0.1:8989/api/v3/series/4")] = (200, {}, b"")

    def test_delete_only_on_tap_and_only_once(self):
        self.series_route()
        pid = c.propose(self.conn, "delete_series", "4", "Containment",
                        {"sonarr_id": 4, "tvdb_id": 295767, "path": "/media/series/Library/Containment", "size_gb": 40.0}, "idle", time.time())
        self.assertEqual(self.net.called("DELETE", "http://127.0.0.1:8989"), [])  # proposing deletes nothing
        note, card = c.decide("delete", pid)
        deleted = self.net.called("DELETE", "http://127.0.0.1:8989")
        self.assertEqual(len(deleted), 1)
        self.assertIn("deleteFiles=true", deleted[0])
        self.assertIn("addImportListExclusion=true", deleted[0])
        self.assertIn("Deleted Containment", note)
        self.assertIn("🗑️", card[0])
        note, card = c.decide("delete", pid)  # a second tap (a retry, a double tap) does nothing
        self.assertEqual(len(self.net.called("DELETE", "http://127.0.0.1:8989")), 1)
        self.assertIn("Already done", note)

    def test_delete_refused_when_series_changed(self):
        self.series_route(path="/media/series/Library/Something Else")
        pid = c.propose(self.conn, "delete_series", "4", "Containment",
                        {"sonarr_id": 4, "tvdb_id": 295767, "path": "/media/series/Library/Containment"}, "idle", time.time())
        with self.assertRaises(c.Refused):
            c.decide("delete", pid)
        self.assertEqual(self.net.called("DELETE", "http://127.0.0.1:8989"), [])

    def test_wrong_button_and_stale_proposal(self):
        pid = c.propose(self.conn, "request", "99", "New Film (2026)", {"tmdb_id": 99}, "", time.time())
        with self.assertRaises(c.Refused):
            c.decide("delete", pid)  # a delete button can never act on a request card
        old = c.propose(self.conn, "delete_series", "4", "Old", {"sonarr_id": 4}, "", time.time() - 15 * 86400)
        note, _ = c.decide("delete", old)
        self.assertIn("lapse", note)
        self.assertEqual(self.net.called("DELETE", "http://127.0.0.1:8989"), [])

    def test_keep_stops_the_suggestion_coming_back(self):
        pid = c.propose(self.conn, "delete_series", "4", "Containment", {"sonarr_id": 4}, "", time.time())
        c.decide("keep", pid)
        now = time.time()
        lib = {"series": [{"Id": "5" * 32, "Name": "Containment", "ProviderIds": {"Tvdb": "295767"}, "DateCreated": "2020-01-01T00:00:00"}]}
        sonarr = [{"id": 4, "tvdbId": 295767, "statistics": {"sizeOnDisk": 4e10}, "status": "ended", "path": "/media/series/Library/Containment"}]
        self.assertEqual(c.clear_out_candidates(cfg(), lib, {}, sonarr, self.conn, now), [])
        self.conn.execute("DELETE FROM proposals")
        self.conn.commit()
        self.assertEqual([x["sonarr_id"] for x in c.clear_out_candidates(cfg(), lib, {}, sonarr, self.conn, now)], [4])
        recent = {"5" * 32: {"last": now - 10 * 86400, "users": {"u"}}}  # someone is watching: not a candidate
        self.assertEqual(c.clear_out_candidates(cfg(), lib, recent, sonarr, self.conn, now), [])

    def test_request_adds_to_radarr_and_searches(self):
        base = "http://127.0.0.1:7878/api/v3"
        self.net.routes[("GET", f"{base}/movie?")] = (200, {}, [])
        self.net.routes[("GET", f"{base}/movie/lookup/tmdb")] = (200, {}, {"tmdbId": 99, "title": "New Film"})
        self.net.routes[("GET", f"{base}/rootfolder")] = (200, {}, [{"path": "/media/movies/Library"}])
        self.net.routes[("GET", f"{base}/qualityprofile")] = (200, {}, [{"id": 6, "name": "HD-1080p"}])
        self.net.routes[("POST", f"{base}/movie")] = (201, {}, {"id": 1})
        pid = c.propose(self.conn, "request", "99", "New Film (2026)", {"tmdb_id": 99}, "", time.time())
        note, _ = c.decide("request", pid)
        body = next(b for m, u, b in self.net.calls if m == "POST")
        self.assertEqual((body["qualityProfileId"], body["rootFolderPath"], body["addOptions"]), (6, "/media/movies/Library", {"searchForMovie": True}))
        self.assertIn("Requested", note)


class Artwork(unittest.TestCase):
    def setUp(self):
        reset()
        self.net = FakeNet()
        self.patch = patch.object(c, "http", self.net)
        self.patch.start()
        self.conn = c.db()
        self.folder = MEDIA / "movies/Library/The Matrix (1999)"
        self.folder.mkdir(parents=True, exist_ok=True)
        for p in self.folder.iterdir():
            p.unlink()
        (self.folder / "The Matrix.mkv").write_bytes(b"x")
        self.net.routes[("GET", c.MEDIUX_IMG)] = (200, {}, JPEG)
        self.net.routes[("POST", "http://127.0.0.1:8096/Items/")] = (204, {}, b"")
        self.jf = c.Jellyfin("http://127.0.0.1:8096", "k")
        self.item = {"Id": "m" * 32, "Name": "The Matrix", "Type": "Movie", "Path": "/media/movies/Library/The Matrix (1999)/The Matrix.mkv"}

    def tearDown(self):
        self.patch.stop()

    def test_apply_learn_and_revert(self):
        (self.folder / "poster.png").write_bytes(b"\x89PNG\r\n\x1a\nold")  # an older poster moves aside, recoverably
        row = c.apply_art(self.conn, cfg(), self.jf, {"item": self.item, "full": {777: SET}}, 777, "noir", time.time())
        self.assertTrue(row)
        self.assertEqual((self.folder / "poster.jpg").read_bytes(), JPEG)
        self.assertTrue((self.folder / "backdrop.jpg").exists())
        self.assertFalse((self.folder / "poster.png").exists())
        self.assertTrue(self.net.called("POST", f"http://127.0.0.1:8096/Items/{'m' * 32}/Refresh"))
        self.assertEqual(c.taste_profile(self.conn)["creators"], {"willtong93": 1})
        note = c.revert_art(self.conn, cfg(), self.jf, row["id"])
        self.assertIn("Reverted", note)
        self.assertFalse((self.folder / "poster.jpg").exists())
        self.assertEqual((self.folder / "poster.png").read_bytes(), b"\x89PNG\r\n\x1a\nold")
        self.assertEqual(c.taste_profile(self.conn)["creators"], {"willtong93": -2})

    def test_owner_replacing_a_cover_is_learned_not_fought(self):
        ours = "/media/movies/Library/The Matrix (1999)/poster.jpg"
        self.net.routes[("GET", "http://127.0.0.1:8096/Items/")] = (200, {}, [{"ImageType": "Primary", "Path": ours}])
        row = c.apply_art(self.conn, cfg(), self.jf, {"item": self.item, "full": {777: SET}}, 777, "", time.time())
        self.assertEqual(c.detect_overrides(self.conn, self.jf, cfg()), [])
        (self.folder / "poster.jpg").write_bytes(b"\xff\xd8\xff the owner's own pick")
        self.assertEqual(c.detect_overrides(self.conn, self.jf, cfg()), ["The Matrix"])
        self.assertEqual(self.conn.execute("SELECT status FROM artwork WHERE id=?", (row["id"],)).fetchone()[0], "overridden")
        self.assertEqual(c.taste_profile(self.conn)["creators"], {"willtong93": -1})
        self.assertIn("already overridden", c.revert_art(self.conn, cfg(), self.jf, row["id"]).lower())  # never undoes the owner
        self.assertEqual(hashlib.sha256((self.folder / "poster.jpg").read_bytes()).hexdigest(),
                         hashlib.sha256(b"\xff\xd8\xff the owner's own pick").hexdigest())

    def test_cover_changed_in_jellyfin_ui_is_noticed(self):
        self.net.routes[("GET", "http://127.0.0.1:8096/Items/")] = (200, {}, [{"ImageType": "Primary",
                                                                            "Path": "/config/metadata/library/ab/abcd/poster.jpg"}])
        c.apply_art(self.conn, cfg(), self.jf, {"item": self.item, "full": {777: SET}}, 777, "", time.time())
        self.assertEqual(c.detect_overrides(self.conn, self.jf, cfg()), ["The Matrix"])

    def test_owner_art_is_left_alone(self):
        (self.folder / "poster.png").write_bytes(b"\x89PNG\r\n\x1a\nowner")
        self.assertTrue(c.owner_art(cfg(), self.item))

    def test_rejects_non_images(self):
        self.net.routes[("GET", c.MEDIUX_IMG)] = (200, {}, b"<html>not an image</html>")
        with self.assertRaises(c.Refused):
            c.download({"id": "6d5b60e2-ad28-4e03-8dcf-dddbcbdec4fc", "extension": "jpg"})
        with self.assertRaises(c.Refused):
            c.download({"id": "../../etc", "extension": "jpg"})


class Launcher(unittest.TestCase):
    def test_agent_errors_fail_the_run(self):
        """An API error comes back as a result too: it must fail the run, not pass as an empty programme."""
        (c.ETC / "oauth-token").write_text("tok")
        out = json.dumps({"is_error": True, "result": "API Error: 400 does not support this model"})
        clean = {k: v for k, v in os.environ.items() if not k.startswith("ANTHROPIC_")}
        with patch.dict(os.environ, clean, clear=True), \
             patch.object(c, "Path", side_effect=lambda p: Path(str(p).replace("/etc/home-server-devops", str(c.ETC)))), \
             patch.object(c.subprocess, "run", return_value=c.subprocess.CompletedProcess([], 1, out, "")):
            with self.assertRaises(c.Refused) as ctx:
                c.run_agent("hi")
        self.assertIn("does not support this model", str(ctx.exception))


    def test_agent_gets_exactly_these_tools(self):
        """Kino sees the family's viewing history, so its web access is reading only, through the shared browser."""
        (c.ETC / "oauth-token").write_text("tok")
        clean = {k: v for k, v in os.environ.items() if not k.startswith("ANTHROPIC_")}
        with patch.dict(os.environ, clean, clear=True), \
             patch.object(c, "Path", side_effect=lambda p: Path(str(p).replace("/etc/home-server-devops", str(c.ETC)))), \
             patch.object(c.subprocess, "run", return_value=c.subprocess.CompletedProcess([], 0, '{"result": "hi"}', "")) as run:
            c.run_agent("hi")
        cmd = run.call_args.args[0]
        start = cmd.index("--allowedTools") + 1
        self.assertEqual(cmd[start:cmd.index("--permission-mode")],
                         ["Bash(sudo -n /opt/home-server-devops/bin/curate:*)", "Bash(/usr/local/bin/web read:*)", "Bash(/usr/local/bin/web links:*)",
                          "Bash(/usr/local/bin/web status)", f"Read(/{c.DESK}/**)"])
        self.assertEqual(cmd[cmd.index("--tools") + 1], "Bash,Read")


class AgentRun(unittest.TestCase):
    """A whole run: the launcher, a scripted agent calling the real tools, and the morning card."""

    def setUp(self):
        reset()
        self.net = FakeNet()
        fake_jellyfin(self.net)
        self.patch = patch.object(c, "http", self.net)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()

    def agent(self, prompt, **kw):
        self.prompt = prompt
        self.assertIsNotNone(c.active_run())
        curate("collections")
        curate("shelf", "franchise-westeros", "Westeros", "Winter came twice.", ",".join(["5" * 32, "6" * 32]))
        curate("playlist", "7" * 32, ",".join(["a" * 32, "b" * 32, "d" * 32]))
        curate("propose-clear-out", "5" * 32, "Ended, 200 GB, untouched for years.")
        curate("note", "A Westeros night.")
        return "Built Westeros. Suspected injection: none"

    def test_one_night(self):
        c.taste(c.db(), "owner_words", None, 0, "more fantasy please")
        with patch.object(at, "quiet", return_value=False):
            result = c.run(agent=self.agent)
        self.assertIn("more fantasy please", self.prompt)  # the owner's new words lead the run
        self.assertIsNone(c.active_run())  # writes stop working the moment the run ends
        self.assertEqual(result["changes"], 3)
        texts = [json.loads(p.read_text())["text"] for p in sorted((cr.SPOOL / "outbox").iterdir())]
        self.assertTrue(any(t.startswith("🧹 Clear out Game of Thrones?") for t in texts), texts)
        card = next(t for t in texts if t.startswith("🎬 Tonight's programme"))
        self.assertIn("A Westeros night.", card)
        self.assertEqual(self.net.called("DELETE", "http://127.0.0.1:8989"), [])
        playlist = next(b for m, u, b in self.net.calls if m == "POST" and u.endswith("/Playlists"))
        self.assertEqual((playlist["UserId"], playlist["IsPublic"]), ("7" * 32, False))

    def test_dry_run_changes_nothing(self):
        with patch.object(at, "quiet", return_value=False):
            result = c.run(dry_run=True, agent=self.agent)
        self.assertEqual(result["changes"][:2], ["(dry run) would create shelf Westeros", "(dry run) would set Ron's Picked for You"])
        self.assertEqual(self.net.called("POST", f"{JF}/Collections"), [])
        self.assertEqual(list((cr.SPOOL / "outbox").iterdir()), [])


class Agenda(unittest.TestCase):
    """Tonight's work list: computed from the live state, carried in the prompt, measured per run."""

    def setUp(self):
        reset()
        c.RUN.unlink(missing_ok=True)
        self.net = FakeNet()
        fake_jellyfin(self.net)
        self.patch = patch.object(c, "http", self.net)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        c.RUN.unlink(missing_ok=True)

    def items(self, did=(), now=None):
        return {i["task"]: i for i in c.build_agenda(c.Tools(c.active_run()), list(did), now)}

    def test_targets_come_from_the_state(self):
        start_run()
        a = self.items()
        self.assertEqual(a["covers"]["target"], 6)  # 6 bare titles, budget 6
        self.assertIn("Film a", a["covers"]["facts"])
        self.assertEqual(a["refresh picks"]["target"], 1)  # Ron has no playlist yet
        self.assertEqual(a["rotate a shelf"]["target"], 0)  # no shelves yet
        self.assertEqual(self.items(["art", "art", "playlists"])["covers"]["done"], 2)

    def test_rotation_is_weekly(self):
        conn = c.db()
        conn.execute("INSERT INTO shelves(slug, jf_id, name, kind, updated, created) VALUES('x', ?, 'Old Idea', 'editorial', 0, ?)",
                     ("c" * 32, time.time() - 8 * 86400))
        conn.commit()
        start_run()
        self.assertEqual(self.items()["rotate a shelf"]["target"], 1)
        c.kv_set(conn, "last_rotation", time.time() - 2 * 86400)
        self.assertEqual(self.items()["rotate a shelf"]["target"], 0)

    def test_user_turn_is_verified_text_only_and_the_agenda_comes_by_tool(self):
        seen = {}
        c.taste(c.db(), "owner_words", None, 0, "more noir please")
        def agent(prompt, **kw):
            seen.update(prompt=prompt, effort=kw.get("effort"), settings=kw.get("settings"))
            curate("playlist", "7" * 32, ",".join(["a" * 32, "b" * 32, "d" * 32]))
            seen["agenda"] = json.loads(curate("agenda")[1].splitlines()[1])["items"]
            return "Agenda: covers 0/6, no good sets."
        with patch.object(at, "quiet", return_value=False):
            result = c.run(agent=agent)
        self.assertIn("more noir please", seen["prompt"])  # the owner's verified words stay in the user turn
        self.assertIn("curate agenda", seen["prompt"])
        self.assertNotIn("Film a", seen["prompt"])  # outside text (titles) never reaches the user turn
        self.assertEqual((seen["effort"], seen["settings"]), ("high", c.RUN_SETTINGS))
        picks = next(i for i in seen["agenda"] if i["task"] == "refresh picks")
        self.assertEqual((picks["done"], picks["target"]), (1, 0))  # done during the run; the playlist is now fresh
        outcome = {o["task"]: (o["done"], o["target"]) for o in result["agenda"]}
        self.assertEqual(outcome["covers"], (0, 6))
        self.assertEqual(outcome["refresh picks"], (1, 1))
        self.assertEqual(c.kv_get(c.db(), "run_history")[-1]["agenda"], result["agenda"])

    def test_done_check_sends_kino_back_until_done_or_skipped(self):
        start_run()
        first = c.done_check()
        self.assertEqual(first["decision"], "block")
        self.assertIn("covers: 0/6", first["reason"])
        for task in ("covers", "refresh picks"):
            self.assertEqual(curate("skip", task, "no good sets left for the bare titles tonight")[0], 0)
        self.assertIn("task is one of", curate("skip", "nap", "tired")[1])
        self.assertIsNone(c.done_check())  # everything short is skipped with a reason: Kino may stop
        self.assertEqual(c.active_run()["bounces"], 1)

    def test_done_check_never_traps_the_agent(self):
        start_run()
        self.assertIsNotNone(c.done_check())
        self.assertIsNotNone(c.done_check())
        self.assertIsNone(c.done_check())  # after two bounces the run may end; the gap stays in the record
        c.RUN.unlink()
        self.assertIsNone(c.done_check())  # no run (or a chat): nothing to check
        rc, out = curate("done-check")
        self.assertEqual((rc, out), (0, ""))

    def test_skip_viewers_hides_admin_accounts(self):
        start_run()
        self.assertEqual(self.items()["refresh picks"]["target"], 1)
        c.CONFIG.write_text(json.dumps({**json.loads(c.CONFIG.read_text()), "skip_viewers": ["RON"]}))
        self.assertEqual(self.items()["refresh picks"]["target"], 0)
        self.assertEqual(json.loads(curate("viewers")[1].splitlines()[1]), [])

    def test_usage_errors_are_logged(self):
        curate("habits", "1", "2", "3")
        self.assertIn('"tool_usage_error"', c.LOG.read_text())


class Memory(unittest.TestCase):
    """Notes about viewers, titles, creators and the house: the owner's (permanent) and Kino's (evidence, fade, Forget)."""

    def setUp(self):
        reset()
        c.RUN.unlink(missing_ok=True)
        self.net = FakeNet()
        fake_jellyfin(self.net)
        self.patch = patch.object(c, "http", self.net)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        c.RUN.unlink(missing_ok=True)

    def read(self, *args):
        rc, out = curate(*args)
        self.assertEqual(rc, 0, out)
        return json.loads(out.splitlines()[1])

    def test_owner_notes_follow_the_viewer(self):
        state = start_run(remember=5)
        state["mode"] = "chat"
        c.save_run(state)
        rc, out = curate("remember", "no horror, she's eight", "viewer", "Ron")
        self.assertEqual(rc, 0, out)
        c.RUN.unlink()
        hist = self.read("history", "7" * 32)
        self.assertEqual([(n["note"], n["source"][:5]) for n in hist["notes"]], [("no horror, she's eight", "owner")])
        self.assertEqual(self.read("viewers")[0]["owner_notes"], ["no horror, she's eight"])
        start_run()
        picks = next(i for i in c.build_agenda(c.Tools(c.active_run()), []) if i["task"] == "refresh picks")
        self.assertIn("Ron: no horror", picks["facts"])  # the rule rides along with the work it governs

    def test_observations_need_evidence_dedupe_and_fade(self):
        start_run()
        self.assertIn("say how you verified", curate("observe", "title", "a" * 32, "no English subtitles", "media")[1])
        rc, out = curate("observe", "title", "a" * 32, "No English subtitles.", "media a: subtitles [] in curate media")
        self.assertEqual(rc, 0, out)
        rc, out = curate("observe", "title", "a" * 32, "no english subtitles", "checked media again tonight")
        self.assertIn("already known; confirmed", out)  # the same fact twice is one note, confirmed
        item = self.read("item", "a" * 32)
        self.assertEqual(len(item["notes"]), 1)
        self.assertEqual(item["notes"][0]["confirmed"], 1)
        nid = item["notes"][0]["note_id"]
        conn = c.db()
        conn.execute("UPDATE memory SET confirmed=? WHERE id=?", (time.time() - 31 * 86400, nid))
        conn.commit()
        self.assertEqual(self.read("item", "a" * 32)["notes"], [])  # faded: no longer surfaced
        self.assertEqual(conn.execute("SELECT status FROM memory WHERE id=?", (nid,)).fetchone()[0], "faded")

    def test_kino_cannot_unlearn_the_owners_notes_but_the_owner_can_forget_anything(self):
        conn = c.db()
        own, _ = c.add_memory(conn, "house", "", "the house", "no horror before 8pm", "owner")
        mine, _ = c.add_memory(conn, "house", "", "the house", "weekends lean to series", "kino", "habits: 70% episodes on weekends")
        start_run()
        self.assertIn("only they can forget", curate("unlearn", str(own), "seems old")[1])
        self.assertEqual(curate("unlearn", str(mine), "habits changed")[0], 0)
        note, card = c.decide("forget", own)
        self.assertIn("Forgotten", note)
        self.assertEqual(self.read("recall", "house")["notes"], [])

    def test_forgotten_observations_are_flagged_to_kino(self):
        conn = c.db()
        nid, _ = c.add_memory(conn, "viewer", "7" * 32, "Ron", "likes musicals", "kino", "history: 3 musicals finished")
        c.forget_memory(nid)
        self.assertIn("owner made me forget: likes musicals", self.read("taste")["notes_the_owner_made_you_forget"][0])

    def test_new_observations_reach_the_morning_card_with_forget(self):
        def agent(prompt, **kw):
            curate("observe", "viewer", "7" * 32, "watches late, after 22:00", "habits: 9 of 10 plays after 22:00")
            return "done"
        with patch.object(at, "quiet", return_value=False):
            c.run(agent=agent)
        card = [json.loads(p.read_text()) for p in sorted((cr.SPOOL / "outbox").iterdir())][-1]
        flat = json.dumps(card["blocks"])
        self.assertIn("Learned about Ron", flat)
        self.assertRegex(flat, r"cur_forget_[0-9]+")

    def test_memory_card_and_forget_button_routing(self):
        conn = c.db()
        c.add_memory(conn, "viewer", "7" * 32, "Ron", "no horror", "owner")
        text, blocks = c.memory_card()
        self.assertIn("1 thing", text)
        ids = [b["accessory"]["action_id"] for b in blocks if b.get("accessory")]
        self.assertTrue(ids and all(gw.CURATOR_ACTION.fullmatch(i) for i in ids))
        self.assertTrue(cr.CURATOR_ARG.fullmatch("forget:1"))
        self.assertEqual(gw.interpret("/memory", None, "curator"), ("inbox", "kino_memory", ""))

    def test_caps_per_subject(self):
        conn = c.db()
        for k in range(c.MEMORY_PER_SUBJECT):
            c.add_memory(conn, "title", "a" * 32, "Film a", f"fact number {k}", "kino", "evidence for it")
        with self.assertRaises(c.Refused):
            c.add_memory(conn, "title", "a" * 32, "Film a", "one too many", "kino", "evidence for it")


class Chat(unittest.TestCase):
    def setUp(self):
        reset()

    def test_buttons_route_to_curator(self):
        g = fakegram.gateway()
        for data in ("cur_delete_12|12", "cur_keep_12|12", "cur_request_3|3", "cur_skip_3|3", "cur_revert_9|9", "cur_nuke_1|1", "cur_delete_x"):
            g.on_update("curator", {"callback_query": fakegram.tap(data)}, time.time())
        g.on_update("curator", {"callback_query": fakegram.tap("cur_delete_12|12", uid=fakegram.STRANGER)}, time.time())
        got = [(r["cmd"], r["arg"], r["agent"]) for r in (json.loads(p.read_text()) for p in sorted((cr.SPOOL / "inbox").iterdir()))]
        self.assertEqual(got, [("curator", "delete:12", "curator"), ("curator", "keep:12", "curator"), ("curator", "request:3", "curator"),
                               ("curator", "skip:3", "curator"), ("curator", "revert:9", "curator")])
        uid = os.getuid()
        for path in sorted((cr.SPOOL / "inbox").iterdir()):
            self.assertIsNotNone(cr.read_request(path, uid))
        bad = cr.SPOOL / "inbox" / f"{time.time_ns()}-deadbeef.json"
        bad.write_text(json.dumps({"cmd": "curator", "arg": "delete:12; rm -rf /"}))
        self.assertIsNone(cr.read_request(bad, uid))

    def test_root_handler_updates_the_card(self):
        with patch.object(c, "decide", return_value=("Deleted X.", ("🗑️ Deleted X.", [{"type": "section"}]))):
            self.assertIsNone(cr.cmd_curator("delete:12"))
        item = json.loads(next((cr.SPOOL / "outbox").iterdir()).read_text())
        self.assertEqual((item["update_key"], item["agent"]), ("cur-12", "curator"))
        with patch.object(c, "decide", side_effect=c.Refused("Sonarr is not reachable")):
            self.assertIn("Nothing changed", cr.cmd_curator("delete:12"))

    def test_owner_words_reach_kino_without_rerunning(self):
        nid = cr.register_notification(None, title="🎬 Tonight's programme", kind="curator")
        with patch.object(c.subprocess, "run") as run:
            self.assertIsNone(cr.enqueue_message("Hello", None, None, "curator"))  # a chat, not a programme change
            self.assertIsNone(cr.enqueue_message("less neon please", "55", nid))  # a reply to a Kino card, in Marvin's chat
            self.assertIsNone(cr.enqueue_message("curator: no kids films in Ron's picks", None, None))
        units = [call.args[0] for call in run.call_args_list]
        self.assertTrue(all(u[:3] == ["systemctl", "start", "--no-block"] and u[3] == c.CHAT_UNIT for u in units), units)
        rows = [dict(r) for r in c.db().execute("SELECT text, thread, about FROM chat_queue ORDER BY id")]
        self.assertEqual(rows, [{"text": "Hello", "thread": None, "about": None},
                                {"text": "less neon please", "thread": "55", "about": "🎬 Tonight's programme"},
                                {"text": "curator: no kids films in Ron's picks", "thread": None, "about": None}])
        self.assertEqual(c.taste_profile(c.db())["owner_words"], [])  # nothing is "feedback" until Kino decides it is
        with patch.object(cr.devops_events, "enqueue") as enq, patch.object(cr, "run"):
            cr.enqueue_message("is sonarr ok?", None, None)  # everything else still goes to Marvin
            enq.assert_called_once()

    def test_cards_are_well_formed(self):
        built = [cards.curator_clear_out_card(12, {"title": "Containment", "size_gb": 40.0, "ended": True, "idle_days": 300,
                                                    "watchers": 0, "reason": "ended"})[1],
                 cards.curator_request_card(3, {"title": "New Film", "year": "2026", "rating": 7.9, "votes": 900, "pitch": "go"})[1],
                 cards.curator_programme_card("note", ["New shelf: X"], [{"id": 9, "title": "The Matrix", "set_kind": "movieSet",
                                                                         "set_id": 777, "creator": "w", "why": "noir"}], ["Alien"], 2)[1]]
        for blocks in built:
            ids = [e["action_id"] for b in blocks for e in (b.get("elements", []) if b.get("type") == "actions" else [b.get("accessory")] if b.get("accessory") else [])]
            self.assertEqual(len(ids), len(set(ids)), ids)
            for i in ids:
                self.assertTrue(gw.CURATOR_ACTION.fullmatch(i), i)
        delete = built[0][2]["elements"][0]
        self.assertEqual(delete["style"], "danger")
        self.assertIn("permanently", delete["confirm"]["text"]["text"])

    def test_quiet_hours_hold_cards_until_morning(self):
        conn = c.db()
        with patch.object(at, "quiet", return_value=True):
            c.send(conn, "🧹 Clear out X?", [{"type": "section"}], key="cur-1")
        self.assertEqual(list((cr.SPOOL / "outbox").iterdir()), [])
        self.assertEqual(c.post_held(), 1)
        item = json.loads(next((cr.SPOOL / "outbox").iterdir()).read_text())
        self.assertEqual((item["text"], item["key"], item["agent"]), ("🧹 Clear out X?", "cur-1", "curator"))
        self.assertEqual(cr.load_index()[item["notif"]]["kind"], "curator")


SEERR = "http://127.0.0.1:5055/api/v1"


def seerr_req(rid, status=2, media=3, created="2026-12-09T10:00:00Z", kind="movie", tmdb=85, seasons=None):
    return {"id": rid, "status": status, "type": kind, "is4k": False, "createdAt": created,
            "media": {"tmdbId": tmdb, "status": media, "mediaType": kind},
            "requestedBy": {"displayName": "Ron"}, "seasons": [{"seasonNumber": n} for n in (seasons or [])]}


class Requests(unittest.TestCase):
    """Household requests from Seerr: one card each in the curator's chat, edited as they move on."""

    def setUp(self):
        reset()
        seerr = testenv.ROOT / "seerr.json"
        seerr.write_text(json.dumps({"main": {"apiKey": "k"}}))
        c.CONFIG.write_text(json.dumps({**json.loads(c.CONFIG.read_text()), "seerr_settings": str(seerr)}))
        self.net = FakeNet()
        self.patch = patch.object(c, "http", self.net)
        self.patch.start()
        self.rows = []
        self.net.routes[("GET", f"{SEERR}/request?")] = lambda url, body: (200, {}, {"results": self.rows})
        self.net.routes[("GET", f"{SEERR}/movie/")] = (200, {}, {"title": "Raiders of the Lost Ark", "releaseDate": "1981-06-12"})
        self.net.routes[("GET", f"{SEERR}/tv/")] = (200, {}, {"name": "Slow Horses", "firstAirDate": "2022-04-01"})
        self.start = time.mktime(time.strptime("2026-12-09 09:00", "%Y-%m-%d %H:%M"))

    def tearDown(self):
        self.patch.stop()

    def outbox(self):
        items = [json.loads(p.read_text()) for p in sorted((cr.SPOOL / "outbox").iterdir())]
        for p in (cr.SPOOL / "outbox").iterdir():
            p.unlink()
        return items

    def test_first_poll_only_takes_note(self):
        self.rows = [seerr_req(56, created="2026-12-08T19:45:46Z")]
        self.assertEqual(c.watch_requests(self.start)["sent"], 0)
        self.assertEqual(self.outbox(), [])
        self.rows[0]["media"]["status"] = 5
        c.watch_requests(self.start + 120)
        self.assertEqual(self.outbox(), [])  # an old request has no card to edit

    def test_auto_approved_request_is_posted_then_edited(self):
        c.watch_requests(self.start)
        self.rows = [seerr_req(57, kind="tv", tmdb=95396, seasons=[1, 2])]
        self.assertEqual(c.watch_requests(self.start + 120)["sent"], 1)
        item, = self.outbox()
        self.assertEqual((item["agent"], item["key"]), ("curator", "seerr-57"))
        self.assertIn("Ron asked for Slow Horses (2022)", item["text"])
        self.assertIn("Sonarr is fetching", item["text"])
        self.assertFalse(any(b["type"] == "actions" for b in item["blocks"]))
        self.assertIn("seasons 1, 2", json.dumps(item["blocks"]))
        c.watch_requests(self.start + 240)
        self.assertEqual(self.outbox(), [])  # nothing changed, nothing sent
        self.rows[0]["media"]["status"] = 5
        self.assertEqual(c.watch_requests(self.start + 360)["edited"], 1)
        item, = self.outbox()
        self.assertEqual((item["update_key"], item["silent"]), ("seerr-57", True))
        self.assertIn("In Jellyfin now", item["text"])

    def test_pending_request_gets_buttons_and_approve_calls_seerr(self):
        c.watch_requests(self.start)
        self.rows = [seerr_req(58, status=1, media=2)]
        c.watch_requests(self.start + 120)
        item, = self.outbox()
        buttons = next(b for b in item["blocks"] if b["type"] == "actions")["elements"]
        ids = [b["action_id"] for b in buttons]
        pid = int(ids[0].rsplit("_", 1)[1])
        self.assertEqual(ids, [f"cur_approve_{pid}", f"cur_decline_{pid}"])
        for i in ids:
            self.assertTrue(gw.CURATOR_ACTION.fullmatch(i))
        self.assertEqual(item["key"], f"cur-{pid}")
        state = {"status": 1}
        self.net.routes[("GET", f"{SEERR}/request/58")] = lambda url, body: (200, {}, {**seerr_req(58, media=2), **state})

        def approve(url, body):
            state["status"] = 2
            return 200, {}, {}
        self.net.routes[("POST", f"{SEERR}/request/58/approve")] = approve
        note, card = c.decide("approve", pid, self.start + 600)
        self.assertEqual(note, "Approved Raiders of the Lost Ark.")
        self.assertIn("Radarr is fetching", card[0])
        self.assertFalse(any(b["type"] == "actions" for b in card[1]))
        self.assertEqual(len(self.net.called("POST", f"{SEERR}/request/58/approve")), 1)
        self.assertIn("Already done", c.decide("approve", pid, self.start + 700)[0])  # a second tap changes nothing
        self.assertEqual(len(self.net.called("POST", f"{SEERR}/request/58/approve")), 1)

    def test_request_handled_in_seerr_is_not_touched_again(self):
        c.watch_requests(self.start)
        self.rows = [seerr_req(59, status=1, media=2)]
        c.watch_requests(self.start + 120)
        pid = int(self.outbox()[0]["key"].split("-")[1])
        self.net.routes[("GET", f"{SEERR}/request/59")] = (200, {}, seerr_req(59, status=3, media=2))
        note, _ = c.decide("decline", pid, self.start + 600)
        self.assertIn("already handled", note)
        self.assertEqual(self.net.called("POST", f"{SEERR}/request/59"), [])

    def test_approved_in_seerr_closes_the_buttons(self):
        c.watch_requests(self.start)
        self.rows = [seerr_req(60, status=1, media=2)]
        c.watch_requests(self.start + 120)
        pid = int(self.outbox()[0]["key"].split("-")[1])
        self.rows = [seerr_req(60, status=2, media=3)]
        c.watch_requests(self.start + 240)
        item, = self.outbox()
        self.assertEqual(item["update_key"], f"cur-{pid}")
        self.assertIn("Already done", c.decide("approve", pid)[0])

    def test_webhook_setup_points_seerr_at_the_doorbell(self):
        c.SEERR_HOOK_SECRET.write_text("t" * 43 + "\n")
        saved = {"enabled": False, "types": 0, "options": {"webhookUrl": "", "jsonPayload": "e30="}}

        def post(url, body):
            saved.clear()
            saved.update(body)
            return 200, {}, body
        self.net.routes[("GET", f"{SEERR}/settings/notifications/webhook")] = lambda url, body: (200, {}, dict(saved))
        self.net.routes[("POST", f"{SEERR}/settings/notifications/webhook")] = post
        url = "http://172.18.0.1:8791/seerr"
        self.assertEqual(c.seerr_webhook(url)["types"], 222 + 256 + 1024)  # requests, plus issue created and resolved
        self.assertEqual((saved["enabled"], saved["options"]["webhookUrl"], saved["options"]["authHeader"]), (True, url, "Bearer " + "t" * 43))
        for bad in ("http://192.168.10.78:8791/seerr", "https://example.com/seerr", "http://172.18.0.1:8791/other"):
            with self.assertRaises(c.Refused):
                c.seerr_webhook(bad)

    def test_buttons_route_through_the_gateway(self):
        g = fakegram.gateway()
        for data in ("cur_approve_7|7", "cur_decline_7|7"):
            g.on_update("curator", {"callback_query": fakegram.tap(data)}, time.time())
        got = [json.loads(p.read_text())["arg"] for p in sorted((cr.SPOOL / "inbox").iterdir())]
        self.assertEqual(got, ["approve:7", "decline:7"])
        for p in sorted((cr.SPOOL / "inbox").iterdir()):
            self.assertIsNotNone(cr.read_request(p, os.getuid()))


AUTO, PLAIN = 32 | 128 | 4194304, 32 | 4194304  # request + auto-approve + create issues; request + create issues


def seerr_issue(iid, msg="please delete this", kind="movie", perms=AUTO, itype=4, status=1, created="2026-12-09T10:00:00Z",
                media_id=12, tmdb=85, season=0):
    return {"id": iid, "issueType": itype, "status": status, "problemSeason": season, "createdAt": created,
            "media": {"id": media_id, "tmdbId": tmdb, "mediaType": kind},
            "createdBy": {"displayName": "Anna", "permissions": perms},
            "comments": [{"id": 900 + iid, "message": msg}]}


class DeleteRequests(unittest.TestCase):
    """A Seerr issue that says "delete": a card, then Seerr deletes it after the grace period unless the owner keeps it."""

    def setUp(self):
        reset()
        seerr = testenv.ROOT / "seerr.json"
        seerr.write_text(json.dumps({"main": {"apiKey": "k"}}))
        c.CONFIG.write_text(json.dumps({**json.loads(c.CONFIG.read_text()), "seerr_settings": str(seerr)}))
        self.net = FakeNet()
        self.patch = patch.object(c, "http", self.net)
        self.patch.start()
        self.issues = {}
        self.net.routes[("GET", f"{SEERR}/issue?")] = lambda url, body: (
            200, {}, {"results": [i for i in self.issues.values() if i["status"] == 1]})
        self.net.routes[("GET", f"{SEERR}/issue/")] = lambda url, body: (200, {}, self.issues[int(url.rsplit("/", 1)[1])])
        self.net.routes[("POST", f"{SEERR}/issue/")] = (200, {}, {})
        self.net.routes[("DELETE", f"{SEERR}/media/")] = (204, {}, b"")
        self.net.routes[("POST", f"{JF}/Library/Refresh")] = (204, {}, b"")
        self.net.routes[("GET", f"{SEERR}/movie/")] = (200, {}, {"title": "Raiders of the Lost Ark", "releaseDate": "1981-06-12"})
        self.net.routes[("GET", f"{SEERR}/tv/")] = (200, {}, {"name": "Slow Horses", "firstAirDate": "2022-04-01"})
        self.start = time.mktime(time.strptime("2026-12-09 09:00", "%Y-%m-%d %H:%M"))
        c.watch_issues(self.start)  # the first poll only takes note

    def tearDown(self):
        self.patch.stop()

    def outbox(self):
        items = [json.loads(p.read_text()) for p in sorted((cr.SPOOL / "outbox").iterdir())]
        for p in (cr.SPOOL / "outbox").iterdir():
            p.unlink()
        return items

    def card(self):
        item, = self.outbox()
        ids = [b["action_id"] for b in next(b for b in item["blocks"] if b["type"] == "actions")["elements"]]
        return item, int(ids[0].rsplit("_", 1)[1]), ids

    def test_old_and_other_issues_get_no_card(self):
        self.issues = {1: seerr_issue(1, created="2026-12-08T10:00:00Z"), 2: seerr_issue(2, msg="no sound in episode 3"),
                       3: seerr_issue(3, itype=2), 4: seerr_issue(4, msg="the subtitles are deleted")}
        self.assertEqual(c.watch_issues(self.start + 120)["sent"], 0)  # old; no keyword; not type Other; "deleted" is not "delete"
        self.assertEqual(self.outbox(), [])
        self.assertEqual(self.net.called("DELETE", SEERR), [])

    def test_auto_approve_user_deletes_after_grace_through_seerr(self):
        self.issues = {5: seerr_issue(5)}
        self.assertEqual(c.watch_issues(self.start + 120)["sent"], 1)
        item, pid, ids = self.card()
        self.assertIn("Anna asked to delete Raiders of the Lost Ark (1981)", item["text"])
        self.assertIn("unless you tap Keep", item["text"])
        self.assertEqual(ids, [f"cur_keep_{pid}", f"cur_delete_{pid}"])
        for i in ids:
            self.assertTrue(gw.CURATOR_ACTION.fullmatch(i))
        c.watch_issues(self.start + 3600)
        self.assertEqual(self.net.called("DELETE", SEERR), [])  # not yet due
        self.assertEqual(c.watch_issues(self.start + 120 + 24 * 3600)["done"], 1)
        self.assertEqual(self.net.called("DELETE", SEERR), [f"{SEERR}/media/12/file"])
        self.assertEqual(self.net.called("POST", f"{SEERR}/issue/5"), [f"{SEERR}/issue/5/comment", f"{SEERR}/issue/5/resolved"])
        item, = self.outbox()
        self.assertEqual(item["update_key"], f"cur-{pid}")
        self.assertIn("Deleted Raiders of the Lost Ark (1981), as Anna asked", item["text"])
        self.assertIn("Already done", c.decide("delete", pid)[0])
        self.assertEqual(len(self.net.called("DELETE", SEERR)), 1)

    def test_keep_stops_the_timer_and_answers_in_seerr(self):
        self.issues = {6: seerr_issue(6, msg="Remove please")}
        c.watch_issues(self.start + 120)
        _, pid, _ = self.card()
        note, _ = c.decide("keep", pid, self.start + 600)
        self.assertIn("Keeping Raiders", note)
        self.assertEqual(self.net.called("POST", f"{SEERR}/issue/6"), [f"{SEERR}/issue/6/comment", f"{SEERR}/issue/6/resolved"])
        self.issues[6]["status"] = 2
        c.watch_issues(self.start + 2 * c.DAY)
        self.assertEqual(self.net.called("DELETE", SEERR), [])

    def test_user_without_auto_approve_waits_for_the_owner(self):
        self.issues = {7: seerr_issue(7, perms=PLAIN)}
        c.watch_issues(self.start + 120)
        item, pid, ids = self.card()
        self.assertIn("can't delete without your OK", item["text"])
        self.assertEqual(ids, [f"cur_keep_{pid}", f"cur_delete_{pid}"])
        c.watch_issues(self.start + 3 * c.DAY)
        self.assertEqual(self.net.called("DELETE", SEERR), [])
        note, _ = c.decide("delete", pid, self.start + 3 * c.DAY)
        self.assertIn("Deleted Raiders", note)
        self.assertEqual(self.net.called("DELETE", SEERR), [f"{SEERR}/media/12/file"])

    def test_season_request_waits_for_the_owner(self):
        self.issues = {8: seerr_issue(8, kind="tv", tmdb=95396, season=2, msg="delete season 2")}
        c.watch_issues(self.start + 120)
        item, _, _ = self.card()
        self.assertIn("whole series", item["text"])
        c.watch_issues(self.start + 3 * c.DAY)
        self.assertEqual(self.net.called("DELETE", SEERR), [])

    def test_a_report_that_says_more_than_delete_never_runs_on_a_timer(self):
        for i, msg in enumerate(("Please remove the swearing", "remove the scene at 41 min", "please don't delete this", "please don’t remove it",
                                 "moenie dit verwyder nie", "Can you remove the bad language from this show", "remove subtitles"), 30):
            with self.subTest(msg):
                self.issues[i] = seerr_issue(i, msg=msg)
                c.watch_issues(self.start + 120)
                item, _, _ = self.card()
                self.assertIn("read it in Seerr first", item["text"])
                self.assertNotIn("unless you tap Keep", item["text"])
                c.watch_issues(self.start + 3 * c.DAY)
                self.assertEqual(self.net.called("DELETE", SEERR), [])

    def test_a_plain_request_still_runs_on_the_timer(self):
        for msg in ("Delete", "please delete this", "Remove please", "Can you remove this movie, please? Thanks!", "Verwyder asseblief hierdie fliek",
                    c.DELETE_BUTTON_MESSAGE):
            with self.subTest(msg):
                self.assertTrue(c.is_plain_delete(seerr_issue(1, msg=msg)))

    def test_a_timer_set_before_this_rule_does_not_fire(self):
        self.issues = {50: seerr_issue(50)}
        c.watch_issues(self.start + 120)
        self.outbox()
        self.issues[50]["comments"][0]["message"] = "Please remove the swearing"  # as if the old rule had scheduled it
        c.watch_issues(self.start + 2 * c.DAY)
        self.assertEqual(self.net.called("DELETE", SEERR), [])

    def test_the_delete_button_and_the_curator_agree(self):
        js = (Path(__file__).resolve().parent.parent / "jellyfin" / "delete-button.js").read_text()
        self.assertIn(f"const MESSAGE = '{c.DELETE_BUTTON_MESSAGE}';", js)
        words = re.search(r"PLAIN_WORDS = new Set\(\(([^)]*)\)", js)[1]
        self.assertEqual(set(re.findall(r"[a-z]+", words)), set(c.PLAIN_DELETE_WORDS))

    def test_withdrawn_or_changed_issue_deletes_nothing(self):
        self.issues = {9: seerr_issue(9), 10: seerr_issue(10, media_id=13)}
        c.watch_issues(self.start + 120)
        self.outbox()
        self.issues[9]["status"] = 2  # Anna closed it herself
        self.issues[10]["media"]["id"] = 99  # now points somewhere else
        c.watch_issues(self.start + 2 * c.DAY)
        self.assertEqual(self.net.called("DELETE", SEERR), [])
        item, = self.outbox()
        self.assertIn("closed in Seerr", item["text"])
        with self.assertRaises(c.Refused):
            c.seerr_delete(c.db(), c.config(), "X", {"issue_id": 10, "media_id": 13, "tmdb_id": 85})

    def test_daily_cap_sends_the_rest_to_the_owner(self):
        c.CONFIG.write_text(json.dumps({**json.loads(c.CONFIG.read_text()), "issue_deletes_per_day": 1}))
        self.issues = {11: seerr_issue(11, media_id=21), 12: seerr_issue(12, media_id=22)}
        c.watch_issues(self.start + 120)
        texts = sorted(i["text"] for i in self.outbox())
        self.assertTrue(any("unless you tap Keep" in t for t in texts))
        self.assertTrue(any("more than 1 delete requests today" in t for t in texts))


class Eyes(unittest.TestCase):
    """Kino reports what changed, not what it meant to change, and can look at the result."""

    def test_art_slots_tell_a_backdrop_only_set_from_a_cover(self):
        folder = Path("/media/movies/Library/Chamber (2002)")
        backdrop_only = {"files": json.dumps([{"path": None, "restore": ["/b/backdrop.png", str(folder / "backdrop.png")]},
                                              {"path": str(folder / "backdrop.png"), "sha256": "x"}])}
        self.assertEqual(c.art_slots(backdrop_only, folder), ["backdrop"])  # the backup record is not a file placed
        series = {"files": json.dumps([{"path": str(folder / "poster.jpg")}, {"path": str(folder / "Season 01" / "poster.jpg")},
                                       {"path": str(folder / "Season 01" / "S01E01-thumb.jpg")}])}
        self.assertEqual(c.art_slots(series, folder), ["poster", "1 season poster(s)", "1 episode title card(s)"])
        season_only = {"files": json.dumps([{"path": str(folder / "Season 01" / "poster.jpg")}])}
        self.assertNotIn("poster", c.art_slots(season_only, folder))  # a season poster is not the title's cover

    def test_sheets_render(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow not installed")
        import contact_sheets as cs

        def jpg(w, h, colour):
            out = io.BytesIO()
            Image.new("RGB", (w, h), colour).save(out, "JPEG")
            return out.getvalue()
        poster, backdrop = jpg(200, 300, (120, 30, 30)), jpg(640, 360, (30, 60, 90))
        for data in (cs.title_sheet("Film", "Movie · 2002", poster, backdrop, None),
                     cs.title_sheet("Film", "no art", None, None, None),
                     cs.grid_sheet("Shelf", "3 titles", None, [("A", poster), ("B", None), ("C", poster)]),
                     cs.home_sheet("Ron", [("A", "Picked for you", backdrop, None)] * 4, [("Picked for You", [("A", poster)] * 3)])):
            self.assertTrue(data.startswith(b"\xff\xd8\xff"))
            self.assertGreater(Image.open(io.BytesIO(data)).width, 400)

    def test_set_holds(self):
        show = {"show": {"poster": {"id": "x"}, "backdrop": None, "logo": None,
                         "seasons": [{"poster": {"id": "s1"}, "episodes": [{"titlecard": {"id": "t"}}, {"titlecard": None}]}]}}
        self.assertEqual(c.set_holds(show), ["poster", "1 season posters", "1 title cards"])
        self.assertEqual(c.set_holds({"movie": {"backdrop": {"id": "b"}}}), ["backdrop"])  # the Chamber of Secrets case
        self.assertEqual(c.set_holds(None), [])

    def test_lightbox_sheets_render(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow not installed")
        import contact_sheets as cs

        def jpg(w, h):
            out = io.BytesIO()
            Image.new("RGB", (w, h), (90, 60, 30)).save(out, "JPEG")
            return out.getvalue()
        p, b = jpg(200, 300), jpg(640, 360)
        sets = [{"label": "set 1 · a", "sub": "3 downloads", "poster": p, "backdrop": b, "holds": ["poster", "backdrop"]},
                {"label": "set 2 · b", "sub": "", "poster": None, "backdrop": b, "holds": ["backdrop"]}]
        for data in (cs.sets_sheet("Film", p, None, sets),
                     cs.franchise_sheet("Saga", ["One", "Two", "Three"], [("NOW", [p, None, p]), ("creator · set", [p, p, None])]),
                     cs.portfolio_sheet("someone", "score 2", [("OURS \u00b7 Ours", p), ("Theirs", None)])):
            self.assertTrue(data.startswith(b"\xff\xd8\xff"))

    def test_mediux_images_are_fetched_once(self):
        reset()
        net = FakeNet()
        net.routes[("GET", "https://img.mediux.io/assets/jpg/")] = (200, {}, b"\xff\xd8\xffimage")
        with patch.object(c, "http", net):
            img = {"id": "6d5b60e2-ad28-4e03-8dcf-dddbcbdec4fc"}
            self.assertEqual(c.mediux_image(img), b"\xff\xd8\xffimage")
            self.assertEqual(c.mediux_image(img), b"\xff\xd8\xffimage")
            self.assertEqual(len(net.calls), 1)                          # the second came from disk
            self.assertIsNone(c.mediux_image({"id": "../../etc/passwd"}))  # only real MediUX ids
            self.assertEqual(len(net.calls), 1)

    def test_looking_needs_a_desk(self):
        reset()
        c.RUN.unlink(missing_ok=True)
        self.assertIn("only inside a run or a chat", curate("look", "a" * 32)[1])


class StaffPicks(unittest.TestCase):
    """Kino fills three Home rows with a shelf: guarded, one swap a run, synced to Collection Sections."""

    def setUp(self):
        reset()
        c.RUN.unlink(missing_ok=True)
        self.net = FakeNet()
        fake_jellyfin(self.net)
        self.cs = {"Sections": [{"UniqueId": "KinoPickedForYou", "DisplayText": "Picked for You",
                                 "CollectionName": "Picked for You", "SectionType": "Playlist"}]}
        self.net.routes[("GET", f"{JF}/Plugins")] = (200, {}, [{"Id": "cs", "Name": "Collection Sections"}])
        self.net.routes[("GET", f"{JF}/Plugins/cs/Configuration")] = lambda url, body: (200, {}, json.loads(json.dumps(self.cs)))

        def save(url, body):
            self.cs = json.loads(body) if isinstance(body, (str, bytes)) else body
            return 204, {}, b""
        self.net.routes[("POST", f"{JF}/Plugins/cs/Configuration")] = save
        self.patch = patch.object(c, "http", self.net)
        self.patch.start()
        self.fallback = patch.object(c, "STAFF_FALLBACK", ("Middle-earth",))
        self.fallback.start()

    def tearDown(self):
        self.patch.stop()
        self.fallback.stop()
        c.RUN.unlink(missing_ok=True)

    def slots(self):
        return {x["UniqueId"]: x for x in self.cs["Sections"] if x["UniqueId"].startswith("KinoStaffPick")}

    def test_sync_falls_back_to_the_owners_collections_and_keeps_other_rows(self):
        changed = c.sync_staff_picks(c.db(), c.Jellyfin(JF, "t"))
        self.assertEqual(changed, ["Staff pick 1: Middle-earth (fallback)"])
        self.assertEqual(self.slots()["KinoStaffPick1"]["CollectionName"], "Middle-earth")
        self.assertIn("KinoPickedForYou", [x["UniqueId"] for x in self.cs["Sections"]])  # other rows untouched

    def test_tool_guards_and_one_swap_a_run(self):
        db = c.db()
        for slug, jf_id, name in (("class-of-1999", "c" * 32, "Class of 1999"), ("heists", "d" * 32, "Heists With Heart")):
            db.execute("INSERT INTO shelves(slug, jf_id, name, kind, updated, created) VALUES(?, ?, ?, 'theme', 0, 0)", (slug, jf_id, name))
        db.commit()
        self.assertIn("no curator run", curate("staff-pick", "1", "class-of-1999")[1])
        start_run(staff_picks=1)
        self.assertIn("slot is 1 to 3", curate("staff-pick", "4", "class-of-1999")[1])
        self.assertIn("no such shelf", curate("staff-pick", "1", "nope")[1])
        rc, out = curate("staff-pick", "2", "class-of-1999")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.slots()["KinoStaffPick2"]["DisplayText"], "Class of 1999")
        self.assertIn("Staff pick 2: Class of 1999", c.active_run()["changes"][-1])
        self.assertIn("already staff pick 2", curate("staff-pick", "3", "class-of-1999")[1])
        self.assertIn("limit for this run is used up", curate("staff-pick", "3", "heists")[1])
        # the shelf is retired: the next sync puts a fallback in its slot
        db.execute("DELETE FROM shelves WHERE slug='class-of-1999'")
        db.commit()
        changed = c.sync_staff_picks(db, c.Jellyfin(JF, "t"))
        self.assertEqual(changed, ["Staff pick 2: empty (its shelf is gone and no fallback is free)"])  # Middle-earth is in slot 1
        self.assertNotIn("KinoStaffPick2", self.slots())

    def test_staff_title_drops_the_prefix(self):
        self.assertEqual(c.staff_title("Staff Picks: Sunday Comfort"), "Sunday Comfort")
        self.assertEqual(c.staff_title("Heists With Heart"), "Heists With Heart")


class TopTen(unittest.TestCase):
    """The "Top Ten" collection: a fixed rule, rebuilt in rank order, never a shelf."""
    NOW = 1_800_000_000.0

    @staticmethod
    def iso(ts):
        return time.strftime("%Y-%m-%dT%H:%M:%S.0000000Z", time.gmtime(ts))

    def lib(self):
        movies = [{"Id": f"m{i}", "Name": f"Film {i}", "ProviderIds": {"Tmdb": str(100 + i)}, "CommunityRating": i,
                   "DateCreated": self.iso(self.NOW - (400 if i < 5 else 10) * c.DAY)} for i in range(15)]
        series = [{"Id": f"s{i}", "Name": f"Show {i}", "ProviderIds": {"Tmdb": str(900 + i)}, "CommunityRating": 5,
                   "DateCreated": self.iso(self.NOW - 30 * c.DAY)} for i in range(3)]
        return movies, series

    def test_ranking_rule(self):
        movies, series = self.lib()
        recent, old = self.iso(self.NOW - 2 * c.DAY), self.iso(self.NOW - 60 * c.DAY)
        histories = {
            "u1": {"played": [{"Id": "m1", "UserData": {"LastPlayedDate": recent}},
                              {"Id": "e1", "SeriesId": "s2", "UserData": {"LastPlayedDate": recent}},
                              {"Id": "m2", "UserData": {"LastPlayedDate": old}}], "resumable": []},
            "u2": {"played": [], "resumable": [{"Id": "m1", "UserData": {"LastPlayedDate": recent}}]},
        }
        trending = [{"id": 103}, {"id": 999999}, {"id": 101}]  # 999999 is not on disk: ignored
        r = c.top_ten_ranking(movies, series, histories, trending, [], self.NOW)
        self.assertEqual(r["movies"][:2], ["m1", "m3"])  # 2 viewers + trending beats trending alone
        self.assertNotIn("m2", r["movies"][:3])          # watched 60 days ago: no house credit
        self.assertEqual(len(r["movies"]), 10)          # filled to ten
        self.assertEqual(r["movies"][2], "m14")         # then the best-rated fresh film
        self.assertEqual(r["series"][0], "s2")          # episodes count for their series
        self.assertIn("2 viewers this month", r["why"]["m1"])

    def test_rebuilds_collections_in_order_and_stays_out_of_shelves(self):
        movies, series = self.lib()
        calls = []
        colls = {"top-films": {"Name": "Top 10 Films", "items": ["m9", "m1"], "DisplayOrder": "PremiereDate"}}

        class FakeJf:
            def items(self, **p):
                if p.get("ParentId"):
                    return [{"Id": i} for i in colls[p["ParentId"]]["items"]]
                if p.get("IncludeItemTypes") == "BoxSet":
                    return [{"Id": k, "Name": v["Name"]} for k, v in colls.items()]
                if p.get("userId"):
                    return []
                return movies if p.get("IncludeItemTypes") == "Movie" else series

            def call(self, method, path, params=None, body=None):
                calls.append((method, path, params, body))
                if path == "/Users":
                    return [{"Id": "u1", "Policy": {}}]
                if path == "/Collections":
                    colls["new-series"] = {"Name": params["Name"], "items": []}
                    return {"Id": "new-series"}
                cid = path.split("/")[2]
                if method == "DELETE":
                    colls[cid]["items"] = [i for i in colls[cid]["items"] if i not in params["Ids"].split(",")]
                elif path.startswith("/Collections"):
                    colls[cid]["items"] += params["Ids"].split(",")
                elif path.startswith("/Items/"):
                    colls[cid].update({k: body[k] for k in ("Name", "DisplayOrder", "Overview")})
                return {}

            def dto(self, item_id):
                return {k: v for k, v in colls[item_id].items() if k != "items"}

        conn = c.db()
        stub = patch.object(c, "house_cover", lambda *a, **k: True)  # covers have their own path; not this test's subject
        stub.start()
        self.addCleanup(stub.stop)
        out = c.update_top_ten(conn, FakeJf(), None, self.NOW)
        self.assertEqual(out["movies"]["jf_id"], "top-films")                   # found by name, reused
        self.assertEqual(colls["top-films"]["items"][:3], ["m14", "m13", "m12"])  # no plays or trending: best-rated fresh first
        self.assertEqual(colls["new-series"]["Name"], "Top 10 Series")
        self.assertEqual(colls["new-series"]["items"], ["s2", "s1", "s0"])
        self.assertEqual({v["DisplayOrder"] for v in colls.values()}, {"Default"})  # keep our order, not release date
        self.assertIsNone(conn.execute("SELECT 1 FROM shelves WHERE name LIKE 'Top 10%'").fetchone())
        n = len(calls)
        c.update_top_ten(conn, FakeJf(), None, self.NOW)                       # same ranking: nothing rewritten
        self.assertFalse([x for x in calls[n:] if x[0] == "DELETE" or (x[0] == "POST" and x[1] != "/Users")])


if __name__ == "__main__":
    unittest.main()
