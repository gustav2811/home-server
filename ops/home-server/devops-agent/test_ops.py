import importlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

TMP = tempfile.mkdtemp()
for k, v in {"OPS_ETC": "etc", "OPS_VAR": "var", "OPS_LOG": "log", "OPS_BACKUPS": "bk", "OPS_LOCK": "lock", "OPS_OPT": "opt", "OPS_PROPOSALS": "prop"}.items():
    os.environ[k] = f"{TMP}/{v}"
sys.path.insert(0, os.path.dirname(__file__))
ops = importlib.import_module("ops")


class Validation(unittest.TestCase):
    def test_allowlist_rejects_injection_and_unknown(self):
        for bad in ["tailscaled", "docker", "home-collector-collector-1", "immich; reboot", "../immich", "", "IMMICH", "immich\n"]:
            with self.assertRaises(ops.Refusal):
                ops.check_name(bad, ops.UNITS | ops.CONTAINERS, "t")
        self.assertEqual(ops.check_name("immich", ops.UNITS, "t"), "immich")

    def test_critical_units_never_restartable(self):
        for forbidden in ("docker", "tailscaled", "ssh", "home-server-network-firewall", "homeassistant-firewall"):
            self.assertNotIn(forbidden, ops.UNITS)
        self.assertFalse(any("collector" in c for c in ops.CONTAINERS | ops.LOG_CONTAINERS))

    def test_violations(self):
        cfg = {"services": {"a": {"privileged": True, "cap_add": ["NET_ADMIN"], "pid": "host", "network_mode": "host",
                                    "devices": ["/dev/x"], "volumes": [{"source": "/var/run/docker.sock"}, {"source": "/etc/ssh"},
                                                                         {"source": "/srv/home-storage/x"}, "/:/host"]}}}
        v = ops.violations(cfg)
        for needle in ("a:privileged", "a:cap_add", "a:host-namespace", "a:host-network", "a:devices",
                       "a:mount:/var/run/docker.sock", "a:mount:/etc/ssh", "a:mount:/"):
            self.assertIn(needle, v)
        self.assertNotIn("a:mount:/srv/home-storage/x", v)
        self.assertEqual(ops.violations({"services": {"b": {"volumes": [{"source": "/srv/home-storage/x"}]}}}), set())

    def test_rate_limit(self):
        s = {}
        ops.rate_limit(s, "immich", 0)
        ops.rate_limit(s, "immich", 10)
        with self.assertRaises(ops.Refusal):
            ops.rate_limit(s, "immich", 20)
        ops.rate_limit(s, "immich", ops.RESTART_WINDOW + 100)  # window elapsed
        ops.rate_limit(s, "jellyfin", 20)  # other targets independent


class Commands(unittest.TestCase):
    def setUp(self):
        for d in ("etc", "var", "log", "bk", "opt"):
            Path(f"{TMP}/{d}").mkdir(exist_ok=True)
        Path(f"{TMP}/var/state.json").unlink(missing_ok=True)
        Path(f"{TMP}/etc/stage").write_text("1")

    def test_stage_gate(self):
        with self.assertRaises(ops.Refusal):
            ops.cmd_edit_compose("sabnzbd", "x.yaml")
        with self.assertRaises(ops.Refusal):
            ops.cmd_rollback_config("sabnzbd")

    def test_stage2_still_validates_stack_name(self):
        Path(f"{TMP}/etc/stage").write_text("2")
        with self.assertRaises(ops.Refusal):
            ops.cmd_edit_compose("homeassistant", "x.yaml")
        with self.assertRaises(ops.Refusal):
            ops.cmd_edit_compose("sabnzbd", "missing.yaml")

    def test_proposal_reading_is_safe(self):
        prop = Path(f"{TMP}/prop")
        prop.mkdir(exist_ok=True)
        (prop / "ok.yaml").write_text("services: {}\n")
        self.assertEqual(ops.read_proposal("ok.yaml"), "services: {}\n")
        (prop / "empty.yaml").write_text("")
        (prop / "big.yaml").write_text("x" * 20000)
        (prop / "link.yaml").symlink_to("/etc/passwd")
        for bad in ["empty.yaml", "big.yaml", "link.yaml", "../etc/passwd", "a/b", "nope.yaml", ".hidden"]:
            with self.assertRaises(ops.Refusal):
                ops.read_proposal(bad)

    def test_show_compose_only_known_stacks(self):
        with self.assertRaises(ops.Refusal):
            ops.cmd_show_compose("homeassistant")
        self.assertEqual(ops.cmd_show_compose("sabnzbd"), 0)

    def test_collector_release_selection(self):
        A = "ghcr.io/gustav2811/tapo-collector@sha256:" + "a" * 64
        B = "ghcr.io/gustav2811/tapo-collector@sha256:" + "b" * 64
        LOCAL = "home-collector-local:0.2.1"
        self.assertEqual(ops.release_image("X=1\nCOLLECTOR_IMAGE=" + A + "\nY=2"), A)
        self.assertIsNone(ops.release_image("nothing here"))
        c = [("release-20261101.env", LOCAL), ("release-20261110.env", A), ("release-20261120.env", B)]
        self.assertEqual(ops.pick_previous(c, B), A)          # newest earlier GHCR digest
        self.assertIsNone(ops.pick_previous([("r1", LOCAL)], B))  # local/non-GHCR is never a target
        self.assertIsNone(ops.pick_previous([("r1", B)], B))      # same as current
        self.assertIsNone(ops.pick_previous([("r1", "ghcr.io/evil/x@sha256:" + "a" * 64)], B))

    def test_collector_rollback_needs_stage_3(self):
        Path(f"{TMP}/etc/stage").write_text("2")
        with self.assertRaises(ops.Refusal):
            ops.cmd_rollback_collector()

    def test_collector_rollback_refuses_when_healthy_or_old(self):
        Path(f"{TMP}/etc/stage").write_text("3")
        d = Path(f"{TMP}/opt/home-collector")
        d.mkdir(parents=True, exist_ok=True)
        img = "ghcr.io/gustav2811/tapo-collector@sha256:" + "b" * 64
        (d / "release.env").write_text(f"COLLECTOR_IMAGE={img}\nSECRET=x\n")
        with patch.object(ops, "COLLECTOR_DIR", d), patch.object(ops, "collector_unhealthy", return_value=False):
            with self.assertRaises(ops.Refusal):
                ops.cmd_rollback_collector()
        os.utime(d / "release.env", (0, 0))
        with patch.object(ops, "COLLECTOR_DIR", d), patch.object(ops, "collector_unhealthy", return_value=True):
            with self.assertRaises(ops.Refusal):
                ops.cmd_rollback_collector()

    def test_rollback_requires_recorded_change(self):
        Path(f"{TMP}/etc/stage").write_text("2")
        with self.assertRaises(ops.Refusal):
            ops.cmd_rollback_config("sabnzbd")

    def test_restart_rejects_then_runs(self):
        with self.assertRaises(ops.Refusal):
            ops.cmd_restart("home-collector-collector-1")
        with patch.object(ops, "run") as r:
            r.return_value.returncode = 0
            self.assertEqual(ops.cmd_restart("immich"), 0)
            r.assert_called_with("systemctl", "restart", "immich.service")
            self.assertEqual(ops.cmd_restart("immich"), 0)
            with self.assertRaises(ops.Refusal):
                ops.cmd_restart("immich")

    def test_main_requires_root_and_valid_command(self):
        with patch("os.geteuid", return_value=1000):
            self.assertEqual(ops.main(["status"]), 2)
        with patch("os.geteuid", return_value=0):
            self.assertEqual(ops.main(["bash"]), 2)
            self.assertEqual(ops.main(["restart"]), 2)
            self.assertEqual(ops.main(["restart", "x", "y"]), 2)
            self.assertEqual(ops.main(["restart", "sshd"]), 1)

    def test_refusals_are_logged(self):
        with patch("os.geteuid", return_value=0):
            ops.main(["restart", "sshd"])
        self.assertIn("refused", Path(f"{TMP}/log/ops.log").read_text())


if __name__ == "__main__":
    unittest.main()
