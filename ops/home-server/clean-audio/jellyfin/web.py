"""The two settings outside Jellyfin itself that the tags need, both in plugins of the web client.

- JavaScript Injector gets web_page.js, which keeps our tags off the pages.
- Jellyfin Enhanced refuses everything from Seerr to someone who may only see titles with a certain tag: searches,
  requests, "Report issue" and the Delete button. It has a setting to leave a tag out of that check, and ours goes in
  there. Blocked tags, ratings and Jellyfin's own rules still count, and it changes nothing for anyone without our tag.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from .api import Jellyfin, JellyfinError, key

INJECTOR = "f5a34f7b-2e8a-4e6a-a722-3a216a81b374"
ENHANCED = "f69e946a-4b3c-4e9a-8f0a-8d7c1b2c4d9b"
NAME = "Klingbiel: Clean audio"
PATTERNS = "JellyseerrAllowedTagExclusionPatterns"   # one regular expression per line
SCRIPT = Path(__file__).with_name("web_page.js")


def install(jf: Jellyfin, ready_tag: str, blocking_tag: str, dry_run: bool = True) -> list[str]:
    script = SCRIPT.read_text(encoding="utf-8").replace("'__TAGS__'", json.dumps([ready_tag, blocking_tag]))
    return _set(jf, script, ready_tag, dry_run)


def remove(jf: Jellyfin, ready_tag: str, dry_run: bool = True) -> list[str]:
    return _set(jf, None, ready_tag, dry_run)


def _set(jf: Jellyfin, script: str | None, ready_tag: str, dry_run: bool) -> list[str]:
    active = {key(p["Id"]) for p in jf.get("Plugins") if p.get("Status") == "Active"}

    def scripts(config: dict) -> dict:
        now = config.get("CustomJavaScripts") or []
        want = [{"Name": NAME, "Script": script, "Src": "", "Enabled": True, "RequiresAuthentication": True}] if script else []
        have = [s for s in now if s.get("Name") == NAME]
        if len(have) == len(want) and all(w.items() <= h.items() for w, h in zip(want, have)):
            return {"CustomJavaScripts": now}
        return {"CustomJavaScripts": [s for s in now if s.get("Name") != NAME] + want}

    def patterns(config: dict) -> dict:
        ours = f"^{re.escape(ready_tag)}$"
        now = config.get(PATTERNS) or ""
        lines = [x for x in now.splitlines() if x.strip()]
        if (ours in lines) == bool(script):
            return {PATTERNS: now}
        return {PATTERNS: "\n".join([*lines, ours] if script else [x for x in lines if x != ours])}

    done = []
    for plugin, change, what in ((INJECTOR, scripts, "JavaScript Injector: the script that hides our tags"),
                                 (ENHANCED, patterns, f"Jellyfin Enhanced: {PATTERNS}")):
        if key(plugin) not in active:
            done.append(f"note: {what.split(':')[0]} isn't active, so nothing to do there")
            continue
        path = f"Plugins/{plugin}/Configuration"
        config = jf.get(path)
        want = {**config, **change(config)}
        if want == config:
            continue
        done.append(what + (" goes in" if script else " goes out"))
        if dry_run:
            continue
        jf.call("POST", path, body=want)
        now = jf.get(path)
        others = sorted(k for k in {*now, *config} - change(config).keys() if now.get(k) != config.get(k))
        if others or {**now, **change(now)} != now:
            raise JellyfinError(f"{what}: not saved as sent" + (f"; also changed: {', '.join(others)}" if others else ""))
    return done
