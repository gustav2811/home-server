"""Marvin in Telegram: rendering cards to HTML, buttons, the confirm step, edits in place, the pinned dashboard."""
import json
import os
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(__file__))
import testenv  # noqa: E402,F401  (must come before the modules under test)
import cards  # noqa: E402
import chat_gateway as gw  # noqa: E402
import chat_root as cr  # noqa: E402
from fakegram import OWNER, STRANGER, FakeBot, gateway, tap, drain  # noqa: E402


def inbox():
    return drain(cr.SPOOL / "inbox")


class Rendering(unittest.TestCase):
    def test_everything_escaped_formatting_kept(self):
        r = gw.render([{"type": "header", "text": {"type": "plain_text", "text": "<b>hi</b>"}},
                       {"type": "section", "text": {"type": "mrkdwn", "text": "*Why:* <script> & jellyfin_unavailable _quiet_"},
                        "fields": [{"type": "mrkdwn", "text": "`docker ps`"}]},
                       {"type": "section", "text": {"type": "mrkdwn", "text": cards.code("rm -rf <x> ``` *not bold*")}},
                       {"type": "context", "elements": [{"type": "mrkdwn", "text": "#a7f3 · 10:00"}]}], "fb", None)
        text, mode = gw.body(r)
        self.assertEqual(mode, "HTML")
        self.assertIn("<b>&lt;b&gt;hi&lt;/b&gt;</b>", text)
        self.assertIn("<b>Why:</b> &lt;script&gt; &amp; jellyfin_unavailable <i>quiet</i>", text)  # snake_case stays as is
        self.assertIn("<code>docker ps</code>", text)
        self.assertIn("<pre>rm -rf &lt;x&gt; ˋˋˋ *not bold*</pre>", text)  # nothing is formatted inside code
        self.assertIn("<i>#a7f3 · 10:00</i>", text)

    def test_model_links_defanged_except_own_host(self):
        text = ("see [your bank](https://evil.example/login) or [approve](https://home.ts.net:8460/approve/x?a=1&b=2)\n"
                "## Plan\n- **restart** sabnzbd\n<a href='https://evil.example'>x</a>")
        out = gw.markdown(text, "home.ts.net:8460")
        self.assertIn("your bank (https://evil.example/login)", out)
        self.assertIn('<a href="https://home.ts.net:8460/approve/x?a=1&amp;b=2">approve</a>', out)
        self.assertIn("<b>Plan</b>", out)
        self.assertIn("• <b>restart</b> sabnzbd", out)
        self.assertIn("&lt;a href=", out)  # raw HTML from the model is text
        self.assertNotIn("<a href='https://evil", out)
        lookalike = gw.markdown("[x](https://home.ts.net:8460.evil.example/x)", "home.ts.net:8460")
        self.assertNotIn("<a ", lookalike)  # only our host followed by "/" counts

    def test_buttons_become_a_keyboard(self):
        _, blocks = cards.root_request_card("systemctl restart docker", "wedged", "https://h.ts.net/approve/t", time.time() + 900, "a7f3")
        r = gw.render(blocks, "", None)
        self.assertEqual(r.rows, [[{"text": "Approve with Face ID", "url": "https://h.ts.net/approve/t"},
                                   {"text": "Deny", "callback_data": "deny|a7f3"}]])
        _, blocks = cards.report_card("RESOLVED", "x", "ok", "none", "a7f3", "alert", running=True)
        rows = gw.render(blocks, "", None).rows
        self.assertEqual([[b["callback_data"] for b in row] for row in rows],
                         [["details|a7f3", "stop", "snooze|1h"], ["feedback_up|up:a7f3", "feedback_down|down:a7f3"]])
        data = [b["callback_data"] for row in rows for b in row]
        self.assertTrue(all(len(x.encode()) <= 64 for x in data))

    def test_too_long_goes_plain_and_trimmed(self):
        r = gw.render([{"type": "markdown", "text": "**x** " * 2000}], "", None)
        text, mode = gw.body(r)
        self.assertIsNone(mode)
        self.assertLessEqual(len(text), gw.MAX_TEXT)
        self.assertNotIn("<b>", text)


class Buttons(unittest.TestCase):
    def setUp(self):
        inbox()

    def test_taps_become_validated_commands(self):
        g = gateway()
        g.msg_map["marvin:107"] = "cafe"
        for data in ("details|cafe", "details|../x", "deny|cafe", "rm_rf|x", "snooze_morning|morning", "feedback_down|evil", "home"):
            g.on_update("marvin", {"callback_query": tap(data, mid=107)}, time.time())
        g.on_update("marvin", {"callback_query": tap("revoke", uid=STRANGER)}, time.time())
        g.on_update("marvin", {"callback_query": tap("revoke", chat=STRANGER)}, time.time())  # a message not in the owner's chat
        got = [(r["cmd"], r["arg"], r["thread"], r["notif"]) for r in inbox()]
        self.assertEqual(got, [("details", "cafe", "107", "cafe"), ("deny", "", "107", "cafe"), ("snooze", "morning", "107", "cafe"),
                               ("home", "", "107", "cafe")])
        answered = [m for m in g.bots["marvin"].methods() if m == "answerCallbackQuery"]
        self.assertEqual(len(answered), 8)  # every owner tap is answered, so the button stops spinning; the stranger's is not
        toasts = [p["text"] for m, p in g.bots["marvin"].calls if m == "answerCallbackQuery"]
        self.assertEqual(toasts.count("That button no longer works."), 4)  # ../x, rm_rf, evil feedback, wrong chat

    def test_feedback_thanked_on_the_button(self):
        g = gateway()
        g.on_update("marvin", {"callback_query": tap("feedback_up|up:beef")}, time.time())
        self.assertEqual([(r["cmd"], r["arg"]) for r in inbox()], [("feedback", "up:beef")])
        toast = [p for m, p in g.bots["marvin"].calls if m == "answerCallbackQuery"][0]
        self.assertIn("Thanks", toast["text"])

    def test_destructive_button_asks_first(self):
        """Delete files carries a confirm: the first tap only asks; the answer's own button does it."""
        bot = FakeBot()
        g = gateway(curator=bot)
        _, blocks = cards.curator_clear_out_card(12, {"title": "Containment", "size_gb": 40.0, "ended": True, "idle_days": 300,
                                                      "watchers": 0, "reason": "ended"})
        g.send("curator", "🧹 Clear out Containment?", blocks=blocks, key="cur-12")
        first = bot.sent()[0]["reply_markup"]["inline_keyboard"][0][0]
        self.assertEqual(first["callback_data"], "?cur_delete_12|12")
        g.on_update("curator", {"callback_query": tap(first["callback_data"], mid=101)}, time.time())
        self.assertEqual(inbox(), [])  # nothing deleted yet
        question = bot.sent()[1]
        self.assertIn("permanently deletes Containment", question["text"])
        self.assertEqual(question["reply_parameters"]["message_id"], 101)
        yes, cancel = question["reply_markup"]["inline_keyboard"][0]
        self.assertEqual((yes["text"], yes["callback_data"], cancel["callback_data"]), ("Delete", "cur_delete_12|12", "cancel"))
        g.on_update("curator", {"callback_query": tap(cancel["callback_data"], mid=102)}, time.time())
        self.assertEqual(inbox(), [])
        g.on_update("curator", {"callback_query": tap(yes["callback_data"], mid=102)}, time.time())
        r = inbox()
        self.assertEqual([(x["cmd"], x["arg"], x["agent"]) for x in r], [("curator", "delete:12", "curator")])
        self.assertIn("editMessageReplyMarkup", bot.methods())  # the question's buttons are gone afterwards


class Sending(unittest.TestCase):
    def setUp(self):
        for p in (cr.SPOOL / "outbox").iterdir():
            p.unlink()

    def test_update_in_place_and_progress_becomes_notification(self):
        g = gateway()
        text, blocks = cards.exec_card("echo <hi>")
        g.send("marvin", text, blocks=blocks, key="k1")
        text, blocks = cards.exec_card("echo <hi>", 0)
        g.send("marvin", text, blocks=blocks, update_key="k1", notif="beef")
        (m1, p1), (m2, p2) = g.bots["marvin"].calls
        self.assertEqual((m1, m2), ("sendMessage", "editMessageText"))
        self.assertEqual(p2["message_id"], 101)
        self.assertNotIn("<hi>", p1["text"])
        self.assertEqual(p2["reply_markup"], {"inline_keyboard": []})  # Revoke root goes once the command is done
        self.assertEqual(g.msg_map["marvin:101"], "beef")

    def test_failed_edit_sends_a_new_message(self):
        g = gateway(FakeBot(fail={"editMessageText": "Bad Request: message to edit not found"}))
        g.key_map["k1"] = "marvin:55"
        g.send("marvin", "done", update_key="k1")
        self.assertEqual(g.bots["marvin"].methods(), ["editMessageText", "sendMessage"])

    def test_dashboard_posted_pinned_then_edited(self):
        g = gateway()
        view = cards.home_view(["stage 2"], None, [], [], False)
        cr.queue_message("Home updated", item_type="home", view=view)
        g.flush_outbox()
        cr.queue_message("Home updated", item_type="home", view=view)
        g.flush_outbox()
        self.assertEqual(g.bots["marvin"].methods(), ["sendMessage", "pinChatMessage", "editMessageText"])
        first = g.bots["marvin"].sent()[0]
        self.assertTrue(first["disable_notification"])
        self.assertIn("House steward", first["text"].replace("house steward", "House steward"))

    def test_home_command_posts_fresh_dashboard_and_deletes_old(self):
        g = gateway()
        view = cards.home_view(["stage 2"], None, [], [], False)
        cr.queue_message("Home updated", item_type="home", view=view)
        g.flush_outbox()
        cr.queue_message("Home updated", item_type="home", view=view, fresh=True)
        g.flush_outbox()
        bot = g.bots["marvin"]
        self.assertEqual(bot.methods(), ["sendMessage", "pinChatMessage", "sendMessage", "pinChatMessage", "deleteMessage"])
        self.assertEqual(bot.calls[-1][1]["message_id"], 101)
        self.assertEqual(g.key_map["home"], "marvin:102")

    def test_old_dashboard_too_old_to_delete_is_unpinned(self):
        g = gateway(FakeBot(fail={"deleteMessage": "Bad Request: message can't be deleted"}))
        g.key_map["home"] = "marvin:5"
        g.publish_home(cards.home_view(["stage 2"], None, [], [], False), fresh=True)
        self.assertEqual(g.bots["marvin"].methods()[-2:], ["deleteMessage", "unpinChatMessage"])

    def test_old_dashboard_kept_when_the_new_one_cannot_be_pinned(self):
        g = gateway(FakeBot(fail={"pinChatMessage": "URLError"}))
        g.key_map["home"] = "marvin:5"
        g.publish_home(cards.home_view(["stage 2"], None, [], [], False), fresh=True)
        self.assertEqual(g.bots["marvin"].methods(), ["sendMessage", "pinChatMessage"])

    def test_profiles_and_menus_set_for_each_bot(self):
        g = gateway()
        g.set_commands()
        for agent in ("marvin", "curator"):
            calls = dict(g.bots[agent].calls)
            self.assertEqual(set(calls), {"setMyCommands", "setMyDescription", "setMyShortDescription"})
            self.assertLessEqual(len(calls["setMyDescription"]["description"]), 512)
            self.assertLessEqual(len(calls["setMyShortDescription"]["short_description"]), 120)
        self.assertIn("Kino", dict(g.bots["curator"].calls)["setMyDescription"]["description"])

    def test_slack_era_state_is_dropped(self):
        (gw.STATE / "key_map.json").write_text(json.dumps({"cur-1": "1796743806.687369", "home": "marvin:5"}))
        (gw.STATE / "msg_map.json").write_text(json.dumps({"1795860037.352189": "cafe", "marvin:4": "beef"}))
        g = gw.Gateway({"marvin": FakeBot()}, OWNER)
        self.assertEqual(g.key_map, {"home": "marvin:5"})
        self.assertEqual(g.msg_map, {"marvin:4": "beef"})
        self.assertEqual(json.loads((gw.STATE / "key_map.json").read_text()), {"home": "marvin:5"})

    def test_failed_dashboard_never_blocks_messages(self):
        g = gateway(FakeBot(fail={"sendMessage": ["Bad Request: something"]}))
        cr.queue_message("Home updated", item_type="home", view={"type": "home", "blocks": []})
        cr.queue_message("after the dashboard")
        g.flush_outbox()
        self.assertEqual(g.bots["marvin"].methods(), ["sendMessage", "sendMessage"])
        self.assertEqual(list((cr.SPOOL / "outbox").iterdir()), [])


class Cards(unittest.TestCase):
    def test_report_card(self):
        text, blocks = cards.report_card("UNRESOLVED", "jellyfin_unavailable", "WD disk missing.", "Check the USB cable.", "a7f3", "alert", running=True)
        self.assertTrue(text.startswith("⚠️ Needs you: jellyfin_unavailable"))
        flat = json.dumps(blocks)
        self.assertIn("What I need from you", flat)
        self.assertIn('"action_id": "stop"', flat)
        _, quiet = cards.report_card("RESOLVED", "x", "ok", "none", "a7f3", "alert")
        self.assertNotIn("What I need from you", json.dumps(quiet))

    def test_root_card_has_link_and_deny(self):
        _, blocks = cards.root_request_card("systemctl restart docker", "wedged", "https://h/approve/t", time.time() + 900, "a7f3")
        elems = next(b for b in blocks if b["type"] == "actions")["elements"]
        self.assertEqual((elems[0]["url"], elems[0]["action_id"], elems[1]["action_id"]), ("https://h/approve/t", "approve_link", "deny"))
        self.assertNotIn("```x```y", cards.code("x```y"))  # a command cannot break out of its code block

    def test_home_view_bounds(self):
        v = cards.home_view([f"line {i}" for i in range(20)], {"command": "id", "url": "https://h/a"}, [("Mon", "t")] * 50, ["n"] * 30, True)
        self.assertLessEqual(len(v["blocks"]), 100)
        self.assertIn("Resume alerts", json.dumps(v))


class RootSide(unittest.TestCase):
    def test_status_and_home_commands(self):
        for p in (cr.SPOOL / "outbox").iterdir():
            p.unlink()
        cr.CONFIG.parent.mkdir(parents=True, exist_ok=True)
        cr.CONFIG.write_text("{}")
        with patch.object(cr, "status_lines", return_value=["stage 2 · disk / 40%", "containers: 3/3 ok"]), \
                patch.object(cr, "run", return_value=type("R", (), {"returncode": 0, "stdout": ""})()):
            text, blocks = cr.cmd_status("")
            self.assertTrue(text.startswith("🏠 stage 2"))
            self.assertIsNone(cr.cmd_home(""))
        items = [json.loads(p.read_text()) for p in sorted((cr.SPOOL / "outbox").iterdir())]
        self.assertEqual(items[-1]["type"], "home")


if __name__ == "__main__":
    unittest.main()
