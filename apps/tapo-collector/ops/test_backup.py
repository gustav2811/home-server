from contextlib import closing
import importlib.util
import sqlite3
import tempfile
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location('backup', Path(__file__).with_name('backup.py'))
backup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backup)


class BackupTest(unittest.TestCase):
    def test_backup_preserves_identity_pending_and_wal(self):
        with tempfile.TemporaryDirectory() as directory:
            source, target = [Path(directory) / name for name in ('source.sqlite3', 'copy.sqlite3')]
            with closing(sqlite3.connect(source)) as db:
                db.execute('pragma journal_mode=WAL')
                db.execute('create table collector_state(key text primary key,value text)')
                db.execute("insert into collector_state values('collector_id','fixture-id')")
                db.execute('create table batches(batch_id text, status text, body blob)')
                db.execute("insert into batches values('same-id','pending',X'000102')")
                db.commit()
                backup.backup(source, target)
                self.assertEqual(backup.check(target), 'fixture-id')
                with closing(sqlite3.connect(target)) as restored:
                    self.assertEqual(restored.execute('select * from batches').fetchall(), [('same-id', 'pending', b'\x00\x01\x02')])
                with self.assertRaises(ValueError):
                    backup.backup(source, target)

    def test_invalid_restore_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            invalid = Path(directory) / 'invalid.sqlite3'
            invalid.write_text('invalid')
            with self.assertRaises(sqlite3.DatabaseError):
                backup.check(invalid)


if __name__ == '__main__':
    unittest.main()
