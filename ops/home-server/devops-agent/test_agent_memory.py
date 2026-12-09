"""agent_memory: the shared memory feature (Kino now, Marvin next), each agent with its own store."""
import os
import sqlite3
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(__file__))
import agent_memory as am  # noqa: E402

KINO = am.Memory(("viewer", "title", "creator", "house"), review="after")
MARVIN = am.Memory(("service", "host", "house"), review="before", table="house_memory")


def store() -> sqlite3.Connection:
    conn = sqlite3.connect(os.path.join(tempfile.mkdtemp(prefix="mem-"), "m.db"))
    conn.row_factory = sqlite3.Row
    return conn


class Shared(unittest.TestCase):
    def setUp(self):
        self.kino, self.marvin = store(), store()
        KINO.ensure(self.kino)
        MARVIN.ensure(self.marvin)

    def test_each_agent_has_its_own_store(self):
        KINO.add(self.kino, "house", "", "the house", "no horror before 8pm", "owner")
        self.assertEqual(MARVIN.rows(self.marvin), [])
        self.assertEqual(len(KINO.rows(self.kino)), 1)
        with self.assertRaises(am.Refused):
            MARVIN.add(self.marvin, "viewer", "x", "Ron", "likes musicals", "owner")  # kinds are per agent

    def test_review_after_keeps_at_once_review_before_waits_for_keep(self):
        nid, new = KINO.add(self.kino, "viewer", "u1", "Ron", "watches late", "agent", "habits: 9 of 10 plays after 22:00")
        self.assertTrue(new)
        self.assertEqual([r["id"] for r in KINO.rows(self.kino)], [nid])
        pid, _ = MARVIN.add(self.marvin, "service", "sabnzbd", "sabnzbd", "needs 90s after a restart", "agent", "logs: ready 88s after start")
        self.assertEqual(MARVIN.rows(self.marvin), [])  # proposed, not yet trusted
        MARVIN.keep(self.marvin, pid)
        self.assertEqual([r["id"] for r in MARVIN.rows(self.marvin)], [pid])

    def test_observations_need_evidence_dedupe_and_fade(self):
        with self.assertRaises(am.Refused):
            KINO.add(self.kino, "title", "t1", "Film", "no subtitles", "agent", "media")
        nid, _ = KINO.add(self.kino, "title", "t1", "Film", "No English subtitles.", "agent", "media: subtitles [] for t1")
        again, new = KINO.add(self.kino, "title", "t1", "Film", "no english subtitles", "agent", "media checked again tonight")
        self.assertEqual((again, new), (nid, False))
        self.assertEqual(KINO.rows(self.kino)[0]["confirmations"], 1)
        later = time.time() + 31 * am.DAY
        self.assertEqual(KINO.rows(self.kino, now=later), [])
        self.assertEqual(KINO._row(self.kino, nid)["status"], "faded")

    def test_owner_notes_are_permanent_and_the_owners(self):
        own, _ = KINO.add(self.kino, "viewer", "u1", "Ron", "no horror", "owner")
        self.assertEqual(len(KINO.rows(self.kino, now=time.time() + 400 * am.DAY)), 1)  # never fades
        with self.assertRaises(am.Refused):
            KINO.unlearn(self.kino, own, "seems old")
        KINO.forget(self.kino, own)
        self.assertEqual(KINO.rows(self.kino), [])

    def test_owner_saying_it_makes_an_observation_theirs(self):
        nid, _ = KINO.add(self.kino, "viewer", "u1", "Cara", "loves romcoms", "agent", "history: 7 romcoms finished")
        same, new = KINO.add(self.kino, "viewer", "u1", "Cara", "Loves romcoms!", "owner")
        self.assertEqual((same, new), (nid, False))
        self.assertEqual(KINO._row(self.kino, nid)["source"], "owner")

    def test_caps_and_index(self):
        for k in range(KINO.per_subject):
            KINO.add(self.kino, "title", "t1", "Film", f"fact {k}", "agent", "evidence for this fact")
        with self.assertRaises(am.Refused):
            KINO.add(self.kino, "title", "t1", "Film", "one more", "agent", "evidence for this fact")
        KINO.add(self.kino, "title", "t1", "Film", "the family's Christmas film", "owner")
        self.assertEqual(KINO.index(self.kino), [{"kind": "title", "id": "t1", "name": "Film", "owner": 1, "agent": KINO.per_subject}])


if __name__ == "__main__":
    unittest.main()
