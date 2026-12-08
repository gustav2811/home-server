"""Emergency root elevation (phase 3): hook, approvals, grants, TOTP, passkeys, ops exec, worker resume."""
import base64
import hashlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(__file__))
import testenv  # noqa: E402,F401  (must come before the modules under test)
sys.path.insert(0, os.path.dirname(__file__))
import chat_gateway as gw  # noqa: E402
import chat_root as cr  # noqa: E402
import devops_events as ev  # noqa: E402
import devops_run as d  # noqa: E402
import elevation as el  # noqa: E402
import elevation_hook as hook  # noqa: E402
import ops  # noqa: E402

for path in (el.ETC, el.GRANTS, el.SPOOL / "pending", el.SPOOL / "decisions", cr.SPOOL / "outbox", cr.SPOOL / "tmp",
             cr.SPOOL / "inbox", ev.VAR, d.INCIDENTS, cr.GATEWAY_STATE, Path(os.environ["OPS_LOG"])):
    path.mkdir(parents=True, exist_ok=True)
d.LOCK = ev.VAR / "session.lock"
CFG = {"rp_id": "home-server.example.ts.net", "origin": "https://home-server.example.ts.net:8460",
       "base_url": "https://home-server.example.ts.net:8460", "tailscale_login": "owner@example.com"}
SID = "11111111-2222-3333-4444-555555555555"
EXEC_CMD = "sudo -n /opt/home-server-devops/bin/ops exec 'systemctl restart docker'"


def reset():
    for p in (ev.DB, Path(f"{ev.DB}-wal"), Path(f"{ev.DB}-shm"), ev.CURRENT_RUN, ev.NOTES, cr.VAR / "notifications.json", cr.VAR / "main_session.json",
              ev.VAR / "totp-state.json", el.PASSKEYS, el.TOTP_SECRET, ev.VAR / "passkey-enrol.json"):
        p.unlink(missing_ok=True)
    for folder in (el.GRANTS, el.SPOOL / "pending", el.SPOOL / "decisions", cr.SPOOL / "outbox"):
        for p in folder.iterdir():
            p.unlink()
    el.CONFIG.write_text(json.dumps(CFG))
    cr.CONFIG.parent.mkdir(parents=True, exist_ok=True)
    cr.CONFIG.write_text("{}")
    (cr.GATEWAY_STATE / "heartbeat").touch()


def deferred(cmd=EXEC_CMD):
    return {"id": "toolu_1", "name": "Bash", "input": {"command": cmd, "description": "Restart docker; containers are wedged"}}


def outbox(include_progress: bool = False):
    items = [json.loads(p.read_text()) for p in sorted((cr.SPOOL / "outbox").iterdir())]
    return [i for i in items if i.get("type", "message") == "message" and (include_progress or not is_progress(i))]

def is_progress(item: dict) -> bool:
    """A live progress card (first post or an interim update), not a result."""
    return str(item.get("key") or "").startswith("progress-") or (
        str(item.get("update_key") or "").startswith("progress-") and not item.get("notif"))



class Hook(unittest.TestCase):
    def setUp(self):
        reset()

    def ev(self, cmd=EXEC_CMD, session=SID, tool="Bash"):
        return {"tool_name": tool, "session_id": session, "tool_input": {"command": cmd}}

    def test_only_exec_is_gated(self):
        self.assertIsNone(hook.decision(self.ev("sudo -n /opt/home-server-devops/bin/ops status"), time.time(), el.GRANTS))
        self.assertIsNone(hook.decision(self.ev(tool="Write"), time.time(), el.GRANTS))

    def test_defer_allow_deny(self):
        now = time.time()
        self.assertEqual(hook.decision(self.ev(), now, el.GRANTS), "defer")
        self.assertEqual(hook.decision(self.ev("  sudo  -n /opt/home-server-devops/bin/ops   exec 'x'"), now, el.GRANTS), "defer")
        (el.GRANTS / f"{SID}.json").write_text(json.dumps({"session": SID, "expires": now + 60}))
        self.assertEqual(hook.decision(self.ev(), now, el.GRANTS), "allow")
        self.assertEqual(hook.decision(self.ev(), now + 61, el.GRANTS), "defer")  # expired grant
        other = "99999999-2222-3333-4444-555555555555"
        self.assertEqual(hook.decision(self.ev(session=other), now, el.GRANTS), "defer")  # grant is per session
        (el.GRANTS / f"{SID}.denied").write_text("{}")
        self.assertEqual(hook.decision(self.ev(), now, el.GRANTS), "deny")
        self.assertEqual(hook.decision(self.ev(session="../../etc"), now, el.GRANTS), "deny")


class Approvals(unittest.TestCase):
    def setUp(self):
        reset()

    def test_lifecycle_single_use(self):
        a = el.create_approval(SID, deferred(), {"kind": "alert", "codes": ["x"], "event_ids": [7]})
        self.assertTrue(a["url"].startswith(CFG["base_url"] + "/approve/"))
        pub = json.loads((el.SPOOL / "pending" / f"{a['token']}.json").read_text())
        self.assertEqual((pub["kind"], pub["command"]), ("approve", EXEC_CMD))
        self.assertIsNone(el.grant_for(SID))
        el.decide(a["token"], True, "test")
        self.assertIsNotNone(el.grant_for(SID))
        self.assertFalse((el.SPOOL / "pending" / f"{a['token']}.json").exists())
        with self.assertRaises(el.Refused):
            el.decide(a["token"], True, "replay")
        batch = ev.claim_next()
        self.assertEqual((batch[0]["kind"], json.loads(batch[0]["payload"])["approved"]), ("resume", True))

    def test_grant_needs_matching_approved_record(self):
        (el.GRANTS / f"{SID}.json").write_text(json.dumps({"session": SID, "approval": "forged", "expires": time.time() + 600}))
        self.assertIsNone(el.grant_for(SID))  # a grant file alone (no approved record) is not enough for ops exec

    def test_expiry_becomes_denial(self):
        a = el.create_approval(SID, deferred(), {"kind": "alert"}, now=time.time() - el.REQUEST_TTL - 1)
        out = el.expire_due()
        self.assertEqual(out[0]["approved"], False)
        self.assertTrue((el.GRANTS / f"{SID}.denied").exists())
        self.assertEqual(el.get_approval(a["token"])["status"], "expired")

    def test_new_request_supersedes_old(self):
        a1 = el.create_approval(SID, deferred(), {"kind": "alert"})
        a2 = el.create_approval(SID, deferred(), {"kind": "alert"})
        self.assertEqual(el.get_approval(a1["token"])["status"], "superseded")
        self.assertEqual(el.latest_pending()["id"], a2["token"])

    def test_revoke_all(self):
        a = el.create_approval(SID, deferred(), {"kind": "alert"})
        el.decide(a["token"], True, "test")
        el.create_approval("22222222-2222-3333-4444-555555555555", deferred(), {"kind": "owner"})
        grants, _ = el.revoke_all()
        self.assertEqual(grants, 1)
        self.assertIsNone(el.grant_for(SID))
        self.assertIsNone(el.latest_pending())


class Totp(unittest.TestCase):
    def setUp(self):
        reset()
        el.TOTP_SECRET.write_text(base64.b32encode(b"12345678901234567890").decode())

    def test_rfc_vectors(self):
        self.assertEqual(el.totp_at(b"12345678901234567890", 0), "755224")  # RFC 4226 appendix D
        self.assertEqual(el.totp_at(b"12345678901234567890", 1), "287082")

    def test_replay_and_lockout(self):
        now = 1_800_000_000
        code = el.totp_at(b"12345678901234567890", now // 30)
        self.assertTrue(el.verify_totp(code, now))
        self.assertFalse(el.verify_totp(code, now))  # same code twice
        for _ in range(el.TOTP_MAX_FAILS - 1):
            self.assertFalse(el.verify_totp("000000", now + 60))
        with self.assertRaises(el.Refused):
            el.verify_totp(el.totp_at(b"12345678901234567890", (now + 60) // 30), now + 60)


def cbor(v) -> bytes:
    """Tiny CBOR encoder for building WebAuthn test vectors."""
    def head(major, n):
        if n < 24:
            return bytes([major << 5 | n])
        for info, size in ((24, 1), (25, 2), (26, 4), (27, 8)):
            if n < 1 << (8 * size):
                return bytes([major << 5 | info]) + n.to_bytes(size, "big")
    if isinstance(v, bool):
        return bytes([0xF5 if v else 0xF4])
    if isinstance(v, int):
        return head(0, v) if v >= 0 else head(1, -1 - v)
    if isinstance(v, bytes):
        return head(2, len(v)) + v
    if isinstance(v, str):
        return head(3, len(v.encode())) + v.encode()
    if isinstance(v, dict):
        return head(5, len(v)) + b"".join(cbor(k) + cbor(x) for k, x in v.items())
    raise TypeError(v)


class Passkeys(unittest.TestCase):
    def setUp(self):
        reset()
        from cryptography.hazmat.primitives.asymmetric import ec
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.cred_id = b"credential-0001"

    def client(self, typ, challenge, origin=None):
        return json.dumps({"type": typ, "challenge": challenge, "origin": origin or CFG["origin"]}).encode()

    def register(self, flags=0x45):
        el.write_public(ev.VAR / "passkey-enrol.json", {"token": "E" * 32, "challenge": "chal-enrol", "expires": time.time() + 60})
        nums = self.key.public_key().public_numbers()
        cose = cbor({1: 2, 3: -7, -1: 1, -2: nums.x.to_bytes(32, "big"), -3: nums.y.to_bytes(32, "big")})
        auth = (hashlib.sha256(CFG["rp_id"].encode()).digest() + bytes([flags]) + (0).to_bytes(4, "big") + bytes(16)
                + len(self.cred_id).to_bytes(2, "big") + self.cred_id + cose)
        att = cbor({"fmt": "none", "attStmt": {}, "authData": auth})
        return el.apply_decision({"kind": "enrol", "token": "E" * 32, "tailscale_login": CFG["tailscale_login"], "label": "iPhone",
                                  "response": {"clientDataJSON": el.b64u(self.client("webauthn.create", "chal-enrol")),
                                               "attestationObject": el.b64u(att)}})

    def assertion(self, challenge, flags=0x05, count=1, origin=None, key=None):
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ec
        client = self.client("webauthn.get", challenge, origin)
        auth = hashlib.sha256(CFG["rp_id"].encode()).digest() + bytes([flags]) + count.to_bytes(4, "big")
        sig = (key or self.key).sign(auth + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256()))
        return {"id": el.b64u(self.cred_id), "clientDataJSON": el.b64u(client), "authenticatorData": el.b64u(auth), "signature": el.b64u(sig)}

    def approve(self, resp, token, login=None):
        return el.apply_decision({"kind": "approve", "token": token, "tailscale_login": login or CFG["tailscale_login"], "response": resp})

    def test_register_then_approve(self):
        self.assertIn("registered passkey", self.register())
        a = el.create_approval(SID, deferred(), {"kind": "alert"})
        row = el.get_approval(a["token"])
        self.assertEqual(self.approve(self.assertion(row["challenge"]), a["token"]), "approved")
        self.assertIsNotNone(el.grant_for(SID))

    def test_rejections(self):
        from cryptography.hazmat.primitives.asymmetric import ec
        self.register()
        a = el.create_approval(SID, deferred(), {"kind": "alert"})
        ch = el.get_approval(a["token"])["challenge"]
        bad = {
            "wrong challenge": self.assertion("other-challenge"),
            "wrong origin": self.assertion(ch, origin="https://evil.example"),
            "no Face ID (UV flag)": self.assertion(ch, flags=0x01),
            "other key": self.assertion(ch, key=ec.generate_private_key(ec.SECP256R1())),
        }
        for why, resp in bad.items():
            with self.assertRaises(el.Refused, msg=why):
                self.approve(resp, a["token"])
        with self.assertRaises(el.Refused, msg="wrong tailnet login"):
            self.approve(self.assertion(ch), a["token"], login="someone@else")
        self.assertIsNone(el.grant_for(SID))
        self.assertEqual(self.approve(self.assertion(ch, count=5), a["token"]), "approved")
        b = el.create_approval(SID, deferred(), {"kind": "alert"})
        with self.assertRaises(el.Refused, msg="counter went backwards"):
            self.approve(self.assertion(el.get_approval(b["token"])["challenge"], count=3), b["token"])

    def test_enrolment_window_is_single_use(self):
        self.register()
        with self.assertRaises(el.Refused):  # the window was consumed by the first registration
            el.apply_decision({"kind": "enrol", "token": "E" * 32, "tailscale_login": CFG["tailscale_login"], "response": {}})


class OpsExec(unittest.TestCase):
    def setUp(self):
        reset()

    def run_ops(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        me = type("PW", (), {"pw_uid": os.getuid(), "pw_gid": os.getgid()})()
        with redirect_stdout(out), redirect_stderr(err), patch.object(os, "geteuid", return_value=0), \
                patch.object(cr.pwd, "getpwnam", return_value=me):
            rc = ops.main(list(argv))
        return rc, out.getvalue(), err.getvalue()

    def test_refused_without_run_or_grant(self):
        rc, _, err = self.run_ops("exec", "id")
        self.assertEqual(rc, 1)
        self.assertIn("no agent run in progress", err)
        ev.set_current_run(SID, "alert")
        rc, _, err = self.run_ops("exec", "id")
        self.assertIn("no valid owner approval", err)

    def test_runs_with_grant_and_echoes(self):
        ev.set_current_run(SID, "alert")
        a = el.create_approval(SID, deferred(), {"kind": "alert"})
        el.decide(a["token"], True, "test")
        rc, out, _ = self.run_ops("exec", "echo hello-root; exit 3")
        self.assertEqual(rc, 3)
        self.assertIn("hello-root", out)
        self.assertIn("UNTRUSTED", out)
        first, second = outbox()[-2:]
        self.assertTrue(first["text"].startswith("🔐 root running…: echo hello-root"))
        self.assertTrue(second["text"].startswith("🔐 root exit 3"))
        self.assertEqual(second["update_key"], first["key"])  # the same Slack message, updated in place

    def test_grant_for_other_session_does_not_count(self):
        a = el.create_approval(SID, deferred(), {"kind": "alert"})
        el.decide(a["token"], True, "test")
        ev.set_current_run("99999999-2222-3333-4444-555555555555", "alert")
        rc, _, err = self.run_ops("exec", "id")
        self.assertIn("no valid owner approval", err)


class WorkerPause(unittest.TestCase):
    def setUp(self):
        reset()

    def test_deferred_exec_requests_approval_then_resumes(self):
        ev.enqueue("alert", {"codes": ["docker_wedged"]})
        calls = []

        def fake(prompt, session, resume):
            calls.append((prompt, session, resume))
            if len(calls) == 1:
                return ("", False, 1, deferred())
            return ("OUTCOME: RESOLVED\nINCIDENT: docker_wedged\nSUMMARY: restarted docker with approval", False, 4, None)
        with patch.object(d, "run_claude", fake), patch.object(d, "ntfy"):
            d.work()
            req = outbox()[0]
            self.assertTrue(req["text"].startswith("🔐 May I use root?"))
            flat = json.dumps(req["blocks"])
            self.assertIn("systemctl restart docker", flat)
            self.assertIn(CFG["base_url"] + "/approve/", flat)
            pend = el.latest_pending()
            self.assertEqual(pend["session"], calls[0][1])
            el.decide(pend["id"], True, "test")
            d.work()
        self.assertEqual((calls[1][0], calls[1][1], calls[1][2]), (None, calls[0][1], True))  # resumed with no prompt
        self.assertFalse((el.GRANTS / f"{calls[0][1]}.json").exists())  # grant ended with the run
        self.assertTrue(outbox()[-1]["text"].startswith("✅ Fixed: docker_wedged"))
        with ev.opened() as c:
            self.assertEqual({r["status"] for r in c.execute("SELECT status FROM events")}, {"done"})

    def test_unexpected_deferred_tool_is_an_error(self):
        ev.enqueue("alert", {"codes": ["x"]})
        with patch.object(d, "run_claude", lambda p, s, r: ("", False, 1, deferred("rm -rf /"))), patch.object(d, "ntfy"):
            d.work()
        self.assertIsNone(el.latest_pending())
        self.assertTrue(outbox()[-1]["text"].startswith("⚠️ Needs you"))


class ChatCommands(unittest.TestCase):
    def setUp(self):
        reset()
        el.TOTP_SECRET.write_text(base64.b32encode(b"12345678901234567890").decode())

    def test_gateway_words(self):
        self.assertEqual(gw.interpret("approve 123456", None), ("inbox", "approve", "123456"))
        self.assertEqual(gw.interpret("Approve", None)[0], "reply")
        self.assertEqual(gw.interpret("approve 12345", None)[0], "reply")
        self.assertEqual(gw.interpret("deny", None), ("inbox", "deny", ""))
        self.assertEqual(gw.interpret("revoke", None), ("inbox", "revoke", ""))
        self.assertEqual(gw.interpret("please approve it", None)[0], "inbox")  # free text, goes to the agent
        self.assertEqual(gw.interpret("please approve it", None)[1], "message")

    def test_approve_with_code_and_deny(self):
        self.assertEqual(cr.cmd_approve("123456"), "No root request is pending.")
        el.create_approval(SID, deferred(), {"kind": "alert"})
        self.assertIn("Wrong", cr.cmd_approve("000000"))
        code = el.totp_at(b"12345678901234567890", int(time.time() // 30))
        self.assertIn("Approved for 30 minutes", cr.cmd_approve(code))
        self.assertIsNotNone(el.grant_for(SID))
        el.create_approval(SID, deferred(), {"kind": "alert"})
        self.assertIn("Denied", cr.cmd_deny(""))
        self.assertTrue((el.GRANTS / f"{SID}.denied").exists())

    def test_inbox_validates_code(self):
        for p in (cr.SPOOL / "inbox").iterdir():
            p.unlink()
        for arg in ("12345", "abcdef", "1234567"):
            (cr.SPOOL / "inbox" / f"{int(time.time() * 1000)}-{os.urandom(4).hex()}.json").write_text(json.dumps({"cmd": "approve", "arg": arg}))
        self.assertEqual(cr.drain_inbox(os.getuid()), 0)


if __name__ == "__main__":
    unittest.main()
