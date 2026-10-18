import importlib.util
from pathlib import Path
import tempfile
import unittest
from datetime import datetime, timedelta
spec=importlib.util.spec_from_file_location('retention',Path(__file__).with_name('retention.py'))
retention=importlib.util.module_from_spec(spec)
spec.loader.exec_module(retention)


class RetentionTest(unittest.TestCase):
    def test_seven_daily_four_weekly_leaves_foreign_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            now=datetime(2026,10,18,6)
            for day in range(60):
                (root/('home-collector-'+(now-timedelta(days=day)).strftime('%Y%m%dT%H%M%SZ')+'.tar.age')).touch()
            foreign=root/'personal-backup.tar.age';foreign.touch()
            result=retention.expired(root)
            self.assertNotIn(foreign,result)
            retained=set(root.iterdir())-set(result)-{foreign}
            self.assertEqual(len(retained),10)  # latest week overlaps daily window
            self.assertIn(root/('home-collector-'+now.strftime('%Y%m%dT%H%M%SZ')+'.tar.age'),retained)
