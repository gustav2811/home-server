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
        self.assertFalse(any("collector" in c for c in ops.CONTAINERS | ops.UNITS))
        self.assertIn("home-collector-collector-1", ops.LOG_CONTAINERS)  # read-only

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


class CloudRead(unittest.TestCase):
    def setUp(self):
        Path(f"{TMP}/etc/cloud").mkdir(parents=True, exist_ok=True)
        Path(f"{TMP}/var").mkdir(exist_ok=True)
        Path(f"{TMP}/var/state.json").unlink(missing_ok=True)
        Path(f"{TMP}/etc/cloud.json").write_text(json.dumps({
            "sentry": {"org": "gustav2811", "projects": ["personal-finance-cloudflare"]},
            "cloudflare": {"account_id": "a" * 32}}))
        for name in ("sentry", "cloudflare"):
            t = Path(f"{TMP}/etc/cloud/{name}.token")
            t.write_text("tok-123\n")
            t.chmod(0o600)

    def test_unconfigured_provider_refuses(self):
        Path(f"{TMP}/etc/cloud.json").write_text("{}")
        with self.assertRaises(ops.Refusal):
            ops.cmd_sentry_issues("personal-finance-cloudflare")

    def test_token_file_must_be_private(self):
        Path(f"{TMP}/etc/cloud/sentry.token").chmod(0o644)
        with self.assertRaises(ops.Refusal):
            ops.cloud_token("sentry")
        Path(f"{TMP}/etc/cloud/sentry.token").chmod(0o600)
        self.assertEqual(ops.cloud_token("sentry"), "tok-123")

    def test_sentry_project_allowlisted_and_trimmed(self):
        with self.assertRaises(ops.Refusal):
            ops.cmd_sentry_issues("other-project")
        issue = {"shortId": "X-1", "title": "upload_http_503", "count": "41", "metadata": {"secret": "s"}, "permalink": "u"}
        with patch.object(ops, "http_json", return_value=[issue]) as h, patch("sys.stdout", new=io.StringIO()) as out:
            self.assertEqual(ops.cmd_sentry_issues("personal-finance-cloudflare"), 0)
        url, token = h.call_args[0][:2]
        self.assertTrue(url.startswith("https://sentry.io/api/0/projects/gustav2811/personal-finance-cloudflare/issues/"))
        self.assertEqual(token, "tok-123")
        text = out.getvalue()
        self.assertIn("UNTRUSTED SENTRY", text)
        self.assertIn("upload_http_503", text)
        self.assertNotIn("tok-123", text)
        self.assertNotIn("metadata", text)

    def test_cloud_reads_are_rate_limited(self):
        for i in range(ops.CLOUD_LIMIT):
            ops.cloud_rate_limit(i)
        with self.assertRaises(ops.Refusal):
            ops.cloud_rate_limit(ops.CLOUD_LIMIT)
        ops.cloud_rate_limit(ops.CLOUD_WINDOW + ops.CLOUD_LIMIT)

    def test_cloudflare_summaries(self):
        rows = [{"dimensions": {"scriptName": "w", "status": "success"}, "sum": {"requests": 5, "errors": 0, "subrequests": 2}},
                {"dimensions": {"scriptName": "w", "status": "scriptThrewException"}, "sum": {"requests": 3, "errors": 3, "subrequests": 0}}]
        self.assertEqual(ops.summarise_workers(rows)[0], {"script": "w", "requests": 8, "errors": 3, "subrequests": 2,
                                                          "by_status": {"success": 5, "scriptThrewException": 3}})
        q = ops.summarise_queues([{"dimensions": {"queueId": "q1", "actionType": "WriteMessage"}, "sum": {"billableOperations": 7}}],
                                 [{"dimensions": {"queueId": "q1"}, "avg": {"messages": 2.5}}], {"q1": "jobs"})
        self.assertEqual(q, [{"queue": "jobs", "billable_operations": 7, "by_action": {"WriteMessage": 7}, "avg_backlog": 2.5}])
        with self.assertRaises(ops.Refusal):
            ops.cloudflare_account({"errors": [{"message": "not authorized"}]})

    def test_cloudflare_query_uses_configured_account(self):
        acct = {"workersInvocationsAdaptive": []}
        with patch.object(ops, "http_json", return_value={"data": {"viewer": {"accounts": [acct]}}}) as h, \
                patch("sys.stdout", new=io.StringIO()):
            self.assertEqual(ops.cmd_cloudflare_workers("999"), 0)
        url, token, body = h.call_args[0]
        self.assertEqual((url, token, body["variables"]["a"]), (ops.CF_GRAPHQL, "tok-123", "a" * 32))

    def test_bad_account_id_refused(self):
        Path(f"{TMP}/etc/cloud.json").write_text(json.dumps({"cloudflare": {"account_id": "x\"}"}}))
        with self.assertRaises(ops.Refusal):
            ops.cmd_cloudflare_queues()


if __name__ == "__main__":
    unittest.main()
