"""Test helper: a fake Telegram bot and a gateway wired to fakes (import testenv first)."""
import json
import time

import chat_gateway as gw

OWNER = 424242
STRANGER = 999


class FakeBot:
    """Records calls; serves queued updates; numbers sent messages from 101."""

    def __init__(self, updates=(), fail: dict | None = None):
        self.calls, self.updates, self.n, self.fail = [], list(updates), 100, dict(fail or {})

    def call(self, method, http_timeout=20, **params):
        self.calls.append((method, params))
        if method in self.fail:
            err = self.fail[method]
            if isinstance(err, list):
                if err:
                    raise gw.TelegramError(method, err.pop(0))
            else:
                raise gw.TelegramError(method, err)
        if method == "getUpdates":
            out, self.updates = self.updates, []
            return out
        if method == "sendMessage":
            self.n += 1
            return {"message_id": self.n}
        return True

    def sent(self):
        return [p for m, p in self.calls if m == "sendMessage"]

    def methods(self):
        return [m for m, _ in self.calls]


def gateway(marvin=None, curator=None, host=None):
    for name in ("msg_map.json", "key_map.json", "confirms.json", "offsets.json"):
        (gw.STATE / name).unlink(missing_ok=True)
    bots = {"marvin": marvin or FakeBot()}
    if curator is not False:
        bots["curator"] = curator or FakeBot()
    return gw.Gateway(bots, OWNER, host)


def message(text="status", uid=OWNER, chat=OWNER, age=0, mid=7, reply_to=None, ctype="private", is_bot=False):
    m = {"message_id": mid, "date": int(time.time() - age), "text": text,
         "from": {"id": uid, "is_bot": is_bot}, "chat": {"id": chat, "type": ctype}}
    if reply_to is not None:
        m["reply_to_message"] = {"message_id": reply_to}
    return m


def tap(data, mid=101, uid=OWNER, chat=OWNER, qid="q1"):
    return {"id": qid, "from": {"id": uid}, "data": data, "message": {"message_id": mid, "chat": {"id": chat}}}


def drain(path):
    out = [json.loads(p.read_text()) for p in sorted(path.iterdir())]
    for p in path.iterdir():
        p.unlink()
    return out
