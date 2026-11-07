import os
from pathlib import Path
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).with_name("backup.sh").read_text()
GUARD = SCRIPT.split("guard() {", 1)[1].split("\n}\n", 1)[0]


class MountGuardTest(unittest.TestCase):
    def check(self, targets="/wd", uuid="expected", options="rw,noatime", mode="0:700"):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "backups").mkdir()
            findmnt = root / "findmnt"
            findmnt.write_text("#!/bin/sh\ncase \"$*\" in\n" +
                               '*"-o TARGET"*) [ -z "$TEST_TARGETS" ] || printf "%s\\n" "$TEST_TARGETS";;\n' +
                               '*"-o UUID"*) printf "%s\\n" "$TEST_UUID";;\n' +
                               '*"-o OPTIONS"*) printf "%s\\n" "$TEST_OPTIONS";;\n' +
                               '*) exit 2;;\nesac\n')
            findmnt.chmod(0o755)
            stat = root / "stat"
            stat.write_text('#!/bin/sh\nprintf "%s\\n" "$TEST_MODE"\n')
            stat.chmod(0o755)
            env = dict(os.environ, PATH=f"{root}:{os.environ['PATH']}",
                       TEST_TARGETS=targets, TEST_UUID=uuid,
                       TEST_OPTIONS=options, TEST_MODE=mode)
            code = f'mount=/wd; uuid=expected; dest="{root}/backups"\nguard() {{{GUARD}\n}}\nguard\n'
            return subprocess.run(["bash", "-c", code], env=env, capture_output=True).returncode

    def test_correct_drive(self):
        self.assertEqual(self.check(), 0)

    def test_missing_and_shadowed_mount(self):
        self.assertNotEqual(self.check(targets=""), 0)
        self.assertNotEqual(self.check(targets="/wd\n/wd"), 0)

    def test_wrong_uuid(self):
        self.assertNotEqual(self.check(uuid="other"), 0)

    def test_read_only_and_unsafe_destination(self):
        self.assertNotEqual(self.check(options="ro,noatime"), 0)
        self.assertNotEqual(self.check(mode="0:777"), 0)


if __name__ == "__main__":
    unittest.main()
