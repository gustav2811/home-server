"""When Marvin may interrupt the owner (root only). Phase C of the Marvin plan.

Message classes:
  decision  root requests                                    always sent
  problem   outcomes that need the owner (UNRESOLVED, FAILED) always sent
  owner     answers to the owner's own messages and commands always sent
  progress  "fixed it", "all good", follow-up results          held during quiet hours or a snooze
Held items are summarised in the 07:30 digest (or when a daytime snooze ends). The digest is
skipped when there is nothing to say.
"""
import json
import os
import re
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import devops_events

TZ = ZoneInfo("Africa/Johannesburg")
# Local hours, "22-7" by default; MARVIN_QUIET_HOURS="off" disables them (the test environment does).
_QH = os.environ.get("MARVIN_QUIET_HOURS", "22-7")
QUIET_OFF = _QH == "off"
QUIET_START, QUIET_END = (22, 7) if QUIET_OFF else tuple(int(x) for x in _QH.split("-"))
DIGEST_HOUR, DIGEST_MINUTE = 7, 30
STATE = devops_events.VAR / "attention.json"
SNOOZE = re.compile(r"^(?:([1-9]|1[0-2])h|morning)$")
MAX_HELD = 200


def load() -> dict:
    try:
        return json.loads(STATE.read_text())
    except (OSError, ValueError):
        return {}


def save(state: dict) -> None:
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state))
    tmp.replace(STATE)


def local(now: float) -> datetime:
    return datetime.fromtimestamp(now, TZ)


def quiet(now: float | None = None) -> bool:
    if QUIET_OFF:
        return False
    h = local(now or time.time()).hour
    return h >= QUIET_START or h < QUIET_END


def snoozed_until(now: float | None = None) -> float | None:
    until = load().get("snooze_until")
    return until if isinstance(until, (int, float)) and until > (now or time.time()) else None


def holding(now: float | None = None) -> bool:
    now = now or time.time()
    return quiet(now) or snoozed_until(now) is not None


def next_morning(now: float) -> float:
    t = local(now).replace(hour=QUIET_END, minute=0, second=0, microsecond=0)
    if t.timestamp() <= now:
        t += timedelta(days=1)
    return t.timestamp()


def snooze(arg: str, now: float | None = None) -> float:
    now = now or time.time()
    arg = (arg or "1h").lower()
    m = SNOOZE.fullmatch(arg)
    if not m:
        raise ValueError("snooze takes 1h to 12h, or morning")
    until = next_morning(now) if arg == "morning" else now + int(m.group(1)) * 3600
    state = load()
    state["snooze_until"] = until
    save(state)
    return until


def unsnooze(now: float | None = None) -> bool:
    """End the snooze now. It is marked as just expired, so the next dispatch tick sends what was held."""
    now = now or time.time()
    if snoozed_until(now) is None:
        return False
    state = load()
    state["snooze_until"] = now - 1
    save(state)
    return True


def hold(title: str, nid: str | None, now: float | None = None) -> None:
    state = load()
    state["held"] = (state.get("held", []) + [{"ts": now or time.time(), "title": title[:120], "nid": nid}])[-MAX_HELD:]
    save(state)


def take_held(now: float | None = None) -> tuple[list[dict], float]:
    """Return held items and when the last digest went out; clear them and record this digest."""
    now = now or time.time()
    state = load()
    held, since = state.pop("held", []), float(state.get("last_digest", now - 86400))
    state["last_digest"] = now
    save(state)
    return held, since


def snooze_just_ended(now: float | None = None) -> bool:
    """True once, on the first check after a snooze expired, if something was held meanwhile."""
    now = now or time.time()
    state = load()
    until = state.get("snooze_until")
    if not isinstance(until, (int, float)) or until > now:
        return False
    state.pop("snooze_until", None)
    save(state)
    return bool(state.get("held")) and not quiet(now)


def describe(now: float | None = None) -> str:
    now = now or time.time()
    until = snoozed_until(now)
    if until:
        return f"Snoozed until {local(until):%H:%M}: only problems and root requests come through."
    if quiet(now):
        return f"Quiet hours until {QUIET_END:02d}:00: only problems and root requests come through."
    return f"Awake. Quiet hours are {QUIET_START:02d}:00 to {QUIET_END:02d}:00; morning digest at {DIGEST_HOUR:02d}:{DIGEST_MINUTE:02d}."
