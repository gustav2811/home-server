import datetime as dt
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import auto_update as u

OLD, NEW = ("2026.10.4", "img@old"), ("2026.12.4", "img@new")


class Decide(unittest.TestCase):
    def test_rules(self):
        self.assertIsNone(u.decide("2026.10.4", "2026.12.4", []))
        self.assertIsNone(u.decide("2026.12.4", "2027.1.1", []))
        self.assertIn("up to date", u.decide("2026.12.4", "2026.12.4", []))
        self.assertIn("up to date", u.decide("2026.12.4", "2026.9.9", []))
        self.assertIn("first patch", u.decide("2026.12.4", "2027.1.0", []))
        self.assertIn("failed before", u.decide("2026.12.4", "2027.1.1", ["2027.1.1"]))
        with self.assertRaises(u.UpdateError):
            u.decide("2026.12.4", "2027.1.1b0", [])


class Pull(unittest.TestCase):
    def test_only_pinned_images(self):
        good = u.IMAGE + "@sha256:" + "a" * 64
        labels = '[{"Config": {"Labels": {"io.hass.version": "2026.12.4"}}}]'
        with mock.patch.object(u, "run", return_value=labels) as run:
            self.assertEqual(u.pull(good), ("2026.12.4", good))
            run.reset_mock()
            for bad in (u.IMAGE + ":stable", "other/image@sha256:" + "a" * 64, "sha256:" + "a" * 64):
                with self.assertRaises(u.UpdateError):
                    u.pull(bad)
            run.assert_not_called()


class Backup(unittest.TestCase):
    def test_age(self):
        now = dt.datetime(2026, 12, 30, 5, tzinfo=dt.timezone.utc)
        with tempfile.TemporaryDirectory() as d, mock.patch.object(u, "VERIFIED", Path(d) / "v"):
            with self.assertRaises(u.UpdateError):
                u.check_backup(now)
            for text, ok in (("2026-12-30T04:16:54Z", True), ("2026-12-28T04:16:54Z", False), ("x", False)):
                u.VERIFIED.write_text(text)
                if ok:
                    u.check_backup(now)
                else:
                    with self.assertRaises(u.UpdateError):
                        u.check_backup(now)


class Install(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "config").mkdir()
        self.db = self.root / "config/db"
        self.db.write_text("old")
        self.calls = []
        for name, value in (("ROOT", self.root), ("compose", self.compose)):
            patch = mock.patch.object(u, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def compose(self, *args):
        self.calls.append(args[0])
        if args[0] == "up" and "img@new" in (self.root / ".env").read_text():
            self.db.write_text("migrated")

    def test_success(self):
        with mock.patch.object(u, "wait_healthy"):
            u.install(OLD, NEW)
        self.assertEqual(self.db.read_text(), "migrated")
        self.assertIn("img@new", (self.root / ".env").read_text())
        self.assertEqual((self.root / "rollback/config/db").read_text(), "old")

    def test_failure_restores_config_and_image(self):
        with mock.patch.object(u, "wait_healthy", side_effect=[u.UpdateError("sick"), None]):
            with self.assertRaisesRegex(u.UpdateError, "2026.10.4 is running again"):
                u.install(OLD, NEW)
        self.assertEqual(self.db.read_text(), "old")
        self.assertIn("img@old", (self.root / ".env").read_text())
        self.assertEqual((self.root / "rollback/failed-config/db").read_text(), "migrated")
        self.assertEqual(self.calls, ["stop", "up", "stop", "up"])

    def test_failed_copy_leaves_config_alone(self):
        with mock.patch.object(u, "copy_tree", side_effect=u.UpdateError("disk")), \
                mock.patch.object(u, "wait_healthy"):
            with self.assertRaisesRegex(u.UpdateError, "running again"):
                u.install(OLD, NEW)
        self.assertEqual(self.db.read_text(), "old")

    def test_double_failure_says_so(self):
        with mock.patch.object(u, "wait_healthy", side_effect=u.UpdateError("sick")):
            with self.assertRaisesRegex(u.UpdateError, "may be down"):
                u.install(OLD, NEW)


if __name__ == "__main__":
    unittest.main()
