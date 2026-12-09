"""Face ID in Telegram: the Mini App relays, root verifies Telegram's signature, the owner, freshness and the enrolled secret."""
import hashlib
import hmac
import json
import os
import sys
import time
import unittest
from urllib.parse import urlencode

sys.path.insert(0, os.path.dirname(__file__))
import testenv  # noqa: E402,F401
import approve_web  # noqa: E402
import cards  # noqa: E402
import chat_gateway as gw  # noqa: E402
import chat_root as cr  # noqa: E402
import elevation as el  # noqa: E402
from test_elevation import SID, deferred, reset  # noqa: E402

BOT = "123456789:AA" + "x" * 33
OWNER = 424242
SECRET = "A" * 43  # base64url of 32 bytes, as the Mini App makes it


def init_data(user_id=OWNER, age=5, bot=BOT, tamper=False):
    fields = {"auth_date": str(int(time.time() - age)), "query_id": "AAH", "user": json.dumps({"id": user_id, "first_name": "G"})}
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    key = hmac.new(b"WebAppData", bot.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(key, check.encode(), hashlib.sha256).hexdigest()
    if tamper:
        fields["user"] = json.dumps({"id": user_id, "first_name": "Mallory"})
    return urlencode(fields)


class FaceId(unittest.TestCase):
    def setUp(self):
        reset()
        el.TG_BOT_TOKEN.write_text(BOT + "\n")
        el.CHAT_CONFIG.write_text(json.dumps({"owner_user_id": OWNER}))
        el.TG_FACEID.unlink(missing_ok=True)
        el.TG_ENROL.unlink(missing_ok=True)

    def tearDown(self):
        el.CHAT_CONFIG.write_text("{}")

    def enrol(self):
        url = el.telegram_enrol()
        token = url.rsplit("/", 1)[1]
        self.assertTrue(url.endswith(f"/tg/enrol/{token}"))
        digest = hashlib.sha256(SECRET.encode()).hexdigest()
        return el.apply_decision({"kind": "tg-enrol", "token": token, "tailscale_login": "owner@example.com",
                                  "response": {"init_data": init_data(), "secret_hash": digest}})

    def test_signature_owner_and_freshness(self):
        self.assertEqual(el.verify_init_data(init_data())["id"], OWNER)
        for bad, why in ((init_data(tamper=True), "signature"), (init_data(bot="999:AA" + "y" * 33), "signature"),
                         (init_data(age=600), "too old"), (init_data(user_id=7), "not the owner"), ("", "no Telegram data")):
            with self.assertRaises(el.Refused) as ctx:
                el.verify_init_data(bad)
            self.assertIn(why, str(ctx.exception))

    def test_enrol_then_approve_once(self):
        self.assertFalse(el.telegram_enrolled())
        self.assertEqual(self.enrol(), "registered Face ID in Telegram")
        self.assertTrue(el.telegram_enrolled())
        stored = json.loads(el.TG_FACEID.read_text())
        self.assertNotIn(SECRET, json.dumps(stored))  # only the hash is kept
        a = el.create_approval(SID, deferred(), {"kind": "owner"})
        d = {"kind": "tg-approve", "token": a["token"], "tailscale_login": "owner@example.com",
             "response": {"init_data": init_data(), "secret": SECRET}}
        self.assertEqual(el.apply_decision(d), "approved")
        self.assertIsNotNone(el.grant_for(SID))
        with self.assertRaises(el.Refused):
            el.apply_decision(d)  # single use

    def test_wrong_secret_or_no_enrolment_is_refused(self):
        a = el.create_approval(SID, deferred(), {"kind": "owner"})
        d = {"kind": "tg-approve", "token": a["token"], "tailscale_login": "owner@example.com",
             "response": {"init_data": init_data(), "secret": SECRET}}
        with self.assertRaises(el.Refused) as ctx:
            el.apply_decision(d)
        self.assertIn("not enrolled", str(ctx.exception))
        self.enrol()
        d["response"]["secret"] = "B" * 43
        with self.assertRaises(el.Refused):
            el.apply_decision(d)
        d["response"] = {"init_data": init_data(user_id=7), "secret": SECRET}
        with self.assertRaises(el.Refused):
            el.apply_decision(d)
        self.assertIsNone(el.grant_for(SID))

    def test_enrolment_window(self):
        url = el.telegram_enrol()
        token = url.rsplit("/", 1)[1]
        el.TG_ENROL.unlink()
        with self.assertRaises(el.Refused):
            el.apply_decision({"kind": "tg-enrol", "token": token, "tailscale_login": "owner@example.com",
                               "response": {"init_data": init_data(), "secret_hash": "0" * 64}})


class Buttons(unittest.TestCase):
    def test_root_card_opens_the_mini_app_when_enrolled(self):
        url = "https://home-server.example.ts.net:8460/approve/" + "t" * 32
        _, blocks = cards.root_request_card("TASK: free space", "", url, time.time() + 600, "ab12", telegram=True)
        r = gw.render(blocks, "x", None)
        flat = [b for row in r.rows for b in row]
        self.assertEqual(flat[0], {"text": "Approve with Face ID", "web_app": {"url": "https://home-server.example.ts.net:8460/tg/approve/" + "t" * 32}})
        self.assertEqual(flat[-1]["url"], url)  # the passkey page stays available
        _, blocks = cards.root_request_card("TASK: free space", "", url, time.time() + 600, "ab12")
        self.assertNotIn("web_app", json.dumps(gw.render(blocks, "x", None).rows))

    def test_enrol_command_and_card(self):
        self.assertEqual(gw.interpret("/enrolfaceid", None), ("inbox", "enrolfaceid", ""))
        _, blocks = cards.faceid_enrol_card("https://h.example/tg/enrol/" + "e" * 32)
        self.assertEqual(gw.render(blocks, "x", None).rows[0][0]["web_app"]["url"], "https://h.example/tg/enrol/" + "e" * 32)
        self.assertIsNone(gw.button({"text": {"text": "x"}, "web_app": "http://insecure"}, gw.Rendered()))
        self.assertIn("enrolfaceid", cr.COMMANDS)

    def test_every_simple_command_is_in_the_menu(self):
        menu = {c for c, _ in gw.COMMANDS["marvin"]}
        self.assertEqual(gw.SIMPLE - menu - {"dashboard"}, set())

    def test_mini_app_page_uses_no_outside_script(self):
        html = approve_web.TG_PAGE.format(title="t", body="", nonce="n", data="{}")
        self.assertNotIn("telegram.org", html)
        self.assertNotIn("<script src", html)
        for event in ("web_app_biometry_request_auth", "web_app_biometry_update_token", "tgWebAppData", "web_app_ready"):
            self.assertIn(event, html)
        enrol = html[html.index("async function enrol"):html.index("async function approve")]
        self.assertLess(enrol.index("web_app_biometry_request_auth"), enrol.index("web_app_biometry_update_token"))  # scan before saving


if __name__ == "__main__":
    unittest.main()
