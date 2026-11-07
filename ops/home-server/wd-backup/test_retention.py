import importlib.util
import hashlib
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location("retention", Path(__file__).with_name("retention.py"))
retention = importlib.util.module_from_spec(spec)
spec.loader.exec_module(retention)


class RetentionTests(unittest.TestCase):
    def test_keeps_newest_and_only_selects_matching_regular_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for day in range(1, 17):
                backup = root / f"home-collector-202611{day:02}T060000Z.tar.age"
                backup.touch()
                backup.with_name(backup.name + ".sha256").write_text(
                    f"{hashlib.sha256(b'').hexdigest()}  {backup.name}\n")
            oldest = root / "home-collector-20261101T060000Z.tar.age"
            sidecar = root / (oldest.name + ".sha256")
            (root / "important-other-data").touch()
            (root / "home-collector-20261001T060000Z.tar.age").symlink_to(oldest)
            result = retention.plan(root, "collector")
            second = root / "home-collector-20261102T060000Z.tar.age"
            self.assertEqual(set(result), {oldest, sidecar, second, second.with_name(second.name + ".sha256")})
            self.assertTrue(all(p.exists() for p in result))

    def test_rejects_invalid_options_and_symlink_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaises(ValueError):
                retention.plan(root, "unknown")
            with self.assertRaises(ValueError):
                retention.plan(root, "collector", 0)
            link = root / "link"
            link.symlink_to(root, target_is_directory=True)
            with self.assertRaises(ValueError):
                retention.plan(link, "collector")

    def test_collector_archives_without_valid_checksums_do_not_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for day in (1, 2):
                backup = root / f"home-collector-202611{day:02}T060000Z.tar.age"
                backup.write_bytes(b"valid")
                backup.with_name(backup.name + ".sha256").write_text(
                    f"{hashlib.sha256(b'valid').hexdigest()}  {backup.name}\n")
            invalid = root / "home-collector-20261103T060000Z.tar.age"
            invalid.write_bytes(b"truncated")
            invalid.with_name(invalid.name + ".sha256").write_text("invalid\n")
            result = retention.plan(root, "collector", 1)
            self.assertEqual([p.name for p in result], [
                "home-collector-20261101T060000Z.tar.age",
                "home-collector-20261101T060000Z.tar.age.sha256",
            ])


if __name__ == "__main__":
    unittest.main()
