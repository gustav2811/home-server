"""Marvin as a senior engineer: read-only docker views, any stack but the collector, root for a task, his notebook,
and chat replies without a "working on it" card when no tools were needed."""
import io
import json
import os
import sys
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(__file__))
import testenv  # noqa: E402,F401
import cards  # noqa: E402
import chat_gateway as gw  # noqa: E402
import chat_root as cr  # noqa: E402
import devops_events as ev  # noqa: E402
import devops_run as d  # noqa: E402
import elevation as el  # noqa: E402
import elevation_hook as hook  # noqa: E402
import ops  # noqa: E402
from test_elevation import SID, deferred, reset as reset_elevation  # noqa: E402
from test_progress import OPS, messages, reset as reset_progress, tool_result, tool_use  # noqa: E402

TASK = "Free space on the media disk. Plan: delete finished downloads already imported; check df after."
ELEVATE = f"sudo -n /opt/home-server-devops/bin/ops elevate '{TASK}'"


class FakeDocker:
    """Answers ops.run() for docker commands."""

    def __init__(self, projects=None, labels=None, inspect=None):
        self.calls = []
        self.projects = projects or [{"Name": "immich", "ConfigFiles": "/opt/immich/docker-compose.yml"},
                                     {"Name": "home-collector", "ConfigFiles": "/opt/home-collector/compose.yaml"}]
        self.labels = labels or {"immich_server": "immich", "home-collector-collector-1": "home-collector"}
        self.inspect = inspect

    def __call__(self, *cmd, cwd=None, input=None, timeout=300):
        self.calls.append(cmd)
        out = ""
        if cmd[:3] == ("docker", "compose", "ls"):
            out = json.dumps(self.projects)
        elif cmd[:2] == ("docker", "ps") and "{{.Names}}" in cmd:
            out = "\n".join(self.labels)
        elif cmd[:3] == ("docker", "inspect", "-f"):
            out = self.labels.get(cmd[-1], "")
        elif cmd[:2] == ("docker", "inspect"):
            out = json.dumps(self.inspect or [])
        return SimpleNamespace(stdout=out, stderr="", returncode=0)


def run_ops(*argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err), patch.object(ops.os, "geteuid", return_value=0):
        rc = ops.main(list(argv))
    return rc, out.getvalue(), err.getvalue()


class Docker(unittest.TestCase):
    def setUp(self):
        Path(os.environ["OPS_VAR"], "state.json").unlink(missing_ok=True)
        ev.clear_current_run()

    def test_inspect_hides_environment_and_secret_labels(self):
        rows = [{"Name": "/immich_server", "Config": {"Env": ["DB_PASSWORD=hunter2", "TZ=Africa/Johannesburg"],
                                                       "Labels": {"com.docker.compose.project": "immich", "traefik.auth.token": "abc"}}}]
        fake = FakeDocker(inspect=rows)
        with patch.object(ops, "run", fake):
            rc, out, _ = run_ops("docker", "inspect", "immich_server")
        self.assertEqual(rc, 0)
        self.assertNotIn("hunter2", out)
        self.assertNotIn("abc", out)
        self.assertIn("DB_PASSWORD=<redacted>", out)
        self.assertIn("TZ=<redacted>", out)
        self.assertIn('"com.docker.compose.project": "immich"', out)

    def test_views_are_allowlisted(self):
        with patch.object(ops, "run", FakeDocker()):
            self.assertEqual(run_ops("docker", "exec", "immich_server")[0], 1)
            self.assertEqual(run_ops("docker", "inspect", "unknown; rm -rf /")[0], 1)
            self.assertEqual(run_ops("docker", "ps")[0], 0)

    def test_any_stack_but_the_collector(self):
        fake = FakeDocker()
        with patch.object(ops, "run", fake):
            rc, out, _ = run_ops("stack", "immich", "recreate")
            self.assertEqual(rc, 0)
            up = next(c for c in fake.calls if "up" in c)
            self.assertEqual(up, ("docker", "compose", "-p", "immich", "-f", "/opt/immich/docker-compose.yml", "up", "-d", "--force-recreate"))
            rc, _, err = run_ops("stack", "home-collector", "restart")
            self.assertEqual(rc, 1)
            self.assertIn("not allowlisted", err)
            self.assertEqual(run_ops("stack", "immich", "down")[0], 1)

    def test_restart_any_container_but_the_collectors(self):
        fake = FakeDocker()
        with patch.object(ops, "run", fake):
            self.assertEqual(run_ops("restart", "immich_server")[0], 0)
            rc, _, err = run_ops("restart", "home-collector-collector-1")
        self.assertEqual(rc, 1)
        self.assertIn("collector", err)

    def test_weekly_runs_stay_read_only(self):
        ev.set_current_run(SID, "weekly")
        with patch.object(ops, "run", FakeDocker()):
            rc, _, err = run_ops("stack", "immich", "restart")
            self.assertEqual(run_ops("docker", "ps")[0], 0)  # looking is fine
        ev.clear_current_run()
        self.assertEqual(rc, 1)
        self.assertIn("read-only", err)


class RootForATask(unittest.TestCase):
    def setUp(self):
        reset_elevation()

    def test_hook_pauses_elevate_like_exec(self):
        event = {"tool_name": "Bash", "session_id": SID, "tool_input": {"command": ELEVATE}}
        self.assertEqual(hook.decision(event, time.time(), el.GRANTS), "defer")
        self.assertTrue(el.is_exec_request(deferred(ELEVATE)))

    def test_owner_sees_the_task_not_a_command(self):
        a = el.create_approval(SID, deferred(ELEVATE), {"kind": "owner"})
        self.assertEqual(a["command"], "TASK: " + TASK)
        text, blocks = cards.root_request_card(a["command"], a["description"], a["url"], a["expires"], "ab12")
        self.assertIn("Root for a task", text)
        body = json.dumps(blocks, ensure_ascii=False)
        self.assertIn(TASK, body)
        self.assertNotIn("```", body)  # no command block for a task
        self.assertIn("you see every command", body)
        self.assertIsNone(el.task_of("sudo -n /opt/home-server-devops/bin/ops exec 'df -h'"))
        self.assertIsNone(el.task_of("sudo -n /opt/home-server-devops/bin/ops elevate"))

    def test_elevate_confirms_only_with_a_grant(self):
        ev.set_current_run(SID, "owner")
        rc, _, err = run_ops("elevate", TASK)
        self.assertIn("not approved", err)
        a = el.create_approval(SID, deferred(ELEVATE), {"kind": "owner"})
        el.decide(a["token"], True, "test")
        rc, out, _ = run_ops("elevate", TASK)
        ev.clear_current_run()
        self.assertEqual(rc, 0)
        self.assertIn("ops exec", out)


class Notebook(unittest.TestCase):
    def setUp(self):
        d.NOTEBOOK.mkdir(parents=True, exist_ok=True)
        for p in d.NOTEBOOK.iterdir():
            p.unlink()

    def test_index_and_pages_reach_every_run(self):
        self.assertIn("empty", d.notebook_block())
        (d.NOTEBOOK / "INDEX.md").write_text("# Server\nimmich lives in /opt/immich\n")
        (d.NOTEBOOK / "stack-immich.md").write_text("details")
        block = d.context_block()
        self.assertIn("immich lives in /opt/immich", block)
        self.assertIn("stack-immich.md", block)
        (d.NOTEBOOK / "INDEX.md").write_text("x" * (d.NOTEBOOK_INDEX_MAX + 50))
        self.assertIn("over the limit", d.notebook_block())

    def test_owner_reads_it_with_a_command(self):
        self.assertIn("empty", cr.cmd_notebook(""))
        (d.NOTEBOOK / "INDEX.md").write_text("# Notes\ntoken=abc123 should never show\n")
        text, blocks = cr.cmd_notebook("")
        self.assertEqual(text, "📓 My notebook")
        self.assertNotIn("abc123", blocks[0]["text"])
        self.assertEqual(gw.interpret("/notebook", None), ("inbox", "notebook", ""))
        self.assertIn("notebook", cr.COMMANDS)


class QuietReplies(unittest.TestCase):
    def setUp(self):
        reset_progress()

    def test_no_card_until_a_tool_runs(self):
        p = d.Progress("💭 On it…", lazy=True)
        p.flush(force=True)
        self.assertEqual(messages(), [])
        p.event(tool_use(1, f"{OPS} status"))
        self.assertEqual(len(messages()), 1)  # now he is actually working: show it


class Beszel(unittest.TestCase):
    def setUp(self):
        import sqlite3
        ops.BESZEL_DB = Path(os.environ["OPS_VAR"]) / "beszel.db"
        ops.BESZEL_DB.unlink(missing_ok=True)
        c = sqlite3.connect(ops.BESZEL_DB)
        c.execute("CREATE TABLE system_stats (created TEXT, id TEXT, stats TEXT, system TEXT, type TEXT, updated TEXT)")
        c.execute("CREATE TABLE container_stats (created TEXT, id TEXT, stats TEXT, system TEXT, type TEXT, updated TEXT)")
        now = time.time()
        for i in range(6):
            ts = time.strftime("%Y-%m-%d %H:%M:%S.000Z", time.gmtime(now - (5 - i) * 1200))
            st = {"cpu": 3.5 + i, "cpum": 9, "mp": 45.8, "mu": 3.2, "m": 6.98, "dp": 9.7, "du": 43, "d": 467,
                  "efs": {"WD": {"d": 3666.4, "du": 1690.3}}, "b": [51200, 10240], "la": [0.8, 0.8, 0.9], "dio": [2048, 4096],
                  "t": {"coretemp_core_0": 50 + i, "nvme_composite": 33.85}}
            c.execute("INSERT INTO system_stats VALUES (?,?,?,?,?,?)", (ts, str(i), json.dumps(st), "s", "20m", ts))
            c.execute("INSERT INTO container_stats VALUES (?,?,?,?,?,?)", (ts, str(i), json.dumps([{"n": "immich_server", "c": 1.2, "m": 512}]), "s", "20m", ts))
        c.execute("INSERT INTO system_stats VALUES (?,?,?,?,?,?)", ("2026-01-01 00:00:00.000Z", "old", "{}", "s", "20m", ""))
        c.commit()
        c.close()

    def series(self, *argv):
        rc, out, err = run_ops("beszel", *argv)
        self.assertEqual(rc, 0, err)
        return json.loads(out)

    def test_temps_and_disk_over_a_day(self):
        temps = self.series("temps", "24")
        self.assertEqual((temps["resolution"], len(temps["points"])), ("20m", 6))  # the old row is outside the window
        self.assertEqual(temps["points"][-1]["coretemp_core_0"], 55)
        disk = self.series("disk")["points"][0]
        self.assertEqual((disk["WD_used_gb"], disk["WD_pct"], disk["root_pct"]), (1690.3, 46.1, 9.7))
        net = self.series("network")["points"][0]
        self.assertEqual((net["sent_kb_s"], net["received_kb_s"]), (50.0, 10.0))
        self.assertEqual(self.series("containers")["points"][0]["containers"]["immich_server"], {"cpu_pct": 1.2, "mem_mb": 512})

    def test_resolution_follows_the_span_and_input_is_checked(self):
        self.assertEqual([ops.beszel_resolution(h) for h in (1, 6, 24, 72, 500)], ["1m", "10m", "20m", "120m", "480m"])
        for bad in (("passwords",), ("temps", "0"), ("temps", "1e9"), ("temps", "24; rm")):
            self.assertEqual(run_ops("beszel", *bad)[0], 1, bad)

    def test_charts_render_from_it(self):
        import subprocess
        data = Path(os.environ["OPS_VAR"]) / "temps.json"
        data.write_text(json.dumps(self.series("temps", "24")))
        out = Path(os.environ["OPS_VAR"]) / "temps.png"
        res = subprocess.run([sys.executable, str(Path(__file__).with_name("chart.py")), "beszel", str(data), str(out), "--title", "Temps",
                              "--unit", "°C"], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue(out.read_bytes().startswith(b"\x89PNG"))


class Media(unittest.TestCase):
    def setUp(self):
        reset_elevation()
        ops.AGENT_HOME = Path(os.environ["OPS_VAR"]) / "agent-home"
        ops.AGENT_HOME.mkdir(exist_ok=True)
        # The test root itself may sit under /tmp (it does on Linux), so give the scratch area its own folder
        # or every "outside" file in the test root would count as allowed.
        ops.SCRATCH = Path(os.environ["OPS_VAR"]) / "agent-scratch"
        ops.SCRATCH.mkdir(exist_ok=True)
        Path(os.environ["OPS_VAR"], "state.json").unlink(missing_ok=True)
        for f in (cr.SPOOL / "media").glob("*") if (cr.SPOOL / "media").exists() else []:
            f.unlink()
        ev.set_current_run(SID, "owner")

    def tearDown(self):
        ev.clear_current_run()

    def send(self, *argv):
        me = SimpleNamespace(pw_uid=os.getuid(), pw_gid=os.getgid())
        with patch.object(cr.pwd, "getpwnam", return_value=me):
            return run_ops(*argv)

    def test_a_png_reaches_the_chat_as_a_photo(self):
        png = ops.AGENT_HOME / "chart.png"
        png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"x" * 100)
        rc, out, err = self.send("send-image", str(png), "Core temps, last 24 h")
        self.assertEqual(rc, 0, err)
        item = [i for i in (json.loads(p.read_text()) for p in sorted((cr.SPOOL / "outbox").iterdir())) if i["type"] == "photo"][-1]
        self.assertEqual((item["text"], item["agent"]), ("Core temps, last 24 h", "marvin"))
        self.assertTrue((cr.SPOOL / "media" / item["media"]).read_bytes().startswith(b"\x89PNG"))

    def test_refuses_what_it_should(self):
        outside = Path(os.environ["OPS_VAR"]) / "elsewhere.png"
        outside.write_bytes(b"\x89PNG\r\n\x1a\n")
        self.assertIn("must be in", self.send("send-image", str(outside))[2])
        link = ops.AGENT_HOME / "link.png"
        link.unlink(missing_ok=True)
        link.symlink_to(outside)
        self.assertIn("must be in", self.send("send-image", str(link))[2])
        fake = ops.AGENT_HOME / "fake.png"
        fake.write_bytes(b"<html>not an image")
        self.assertIn("PNG or JPEG", self.send("send-image", str(fake))[2])
        report = ops.AGENT_HOME / "report.csv"
        report.write_text("day,gb\nmon,1\n")
        self.assertEqual(self.send("send-file", str(report), "disk")[0], 0)
        ev.clear_current_run()
        self.assertIn("no agent run", self.send("send-file", str(report))[2])

    def test_gateway_uploads_and_deletes(self):
        import fakegram
        (cr.SPOOL / "media").mkdir(exist_ok=True)
        name = cr.store_media(b"\x89PNG\r\n\x1a\nabc", "png")
        bot = fakegram.FakeBot()
        uploads = []
        bot.upload = lambda method, field, filename, content, **params: uploads.append((method, field, content, params)) or {}
        g = fakegram.gateway(marvin=bot)
        g.send_media("marvin", {"type": "photo", "media": name, "text": "Temps"})
        self.assertEqual(uploads[0][:3], ("sendPhoto", "photo", b"\x89PNG\r\n\x1a\nabc"))
        self.assertEqual(uploads[0][3]["caption"], "Temps")
        self.assertFalse((cr.SPOOL / "media" / name).exists())
        g.send_media("marvin", {"type": "photo", "media": "../../etc/passwd"})
        self.assertEqual(len(uploads), 1)


class ApprovalPage(unittest.TestCase):
    def test_offers_safari_inside_telegram(self):
        import approve_web
        html = approve_web.PAGE.format(title="t", body="", nonce="n", data="{}")
        self.assertIn("x-safari-'+location.href", html)
        self.assertIn("Telegram", html)
        self.assertIn("Open in Safari", html)


if __name__ == "__main__":
    unittest.main()
