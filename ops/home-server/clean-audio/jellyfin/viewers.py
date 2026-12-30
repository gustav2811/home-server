"""Who has clean audio on, and the Jellyfin settings that make it work for them.

A person's level comes from the config, overlaid by what the `set` and `remove` commands stored in the state
folder. What a person had before is saved the first time, so `remove` can put it back.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from contract.record import write_json

from .api import Jellyfin, JellyfinError, key

LISTS = ("AllowedTags", "BlockedTags")


class Viewers:
    def __init__(self, config: dict, jf: Jellyfin):
        self.config, self.jf = config, jf
        self._folder = Path(config["state_dir"]) / "jellyfin" / "viewers"

    # ---------- who ----------

    def _saved(self, user_id: str) -> dict:
        try:
            return json.loads((self._folder / f"{key(user_id)}.json").read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}

    def levels(self) -> dict[str, str]:
        """User id -> level, for everyone who has it on."""
        out = {key(u): level for u, level in self.config["jellyfin"]["viewers"].items()}
        for path in self._folder.glob("*.json"):
            saved = json.loads(path.read_text(encoding="utf-8"))
            if "level" in saved:
                out[path.stem] = saved["level"]
        return {u: level for u, level in out.items() if level}

    def codes(self) -> set[str]:
        """The clean track codes that a title needs before it may be shown. One tag serves every viewer, so with
        several levels in use a title waits until all of them are inside."""
        levels = set(self.levels().values()) or {next(iter(self.config["levels"]))}
        return {self.config["levels"][level]["code"] for level in levels}

    def find(self, name: str) -> dict:
        users = [u for u in self.jf.users() if u["Name"].casefold() == name.casefold() or key(u["Id"]) == key(name)]
        if len(users) != 1:
            raise JellyfinError(f"no Jellyfin user {name!r}")
        return users[0]

    # ---------- what ----------

    def _wanted(self, level: str) -> dict[str, Any]:
        return self._settings(self.config["levels"][level]["code"])

    @staticmethod
    def _settings(code: str) -> dict[str, Any]:
        return {"AudioLanguagePreference": code, "SubtitleLanguagePreference": code,
                "SubtitleMode": "Always",          # the only mode that picks the clean subtitles by language
                "PlayDefaultAudioTrack": False,    # otherwise the file's default track wins
                "RememberAudioSelections": False, "RememberSubtitleSelections": False}

    def _tags(self) -> dict[str, str]:
        jf = self.config["jellyfin"]
        return {"AllowedTags": jf["ready_tag"], "BlockedTags": jf["blocking_tag"]}

    def _write(self, user: dict, policy: dict, settings: dict, dry_run: bool) -> list[str]:
        """Send only what differs. The tag limits go first: a half-done change must hide too much, not too little."""
        done = []
        for part, new, path, params in (("Policy", policy, f"Users/{user['Id']}/Policy", None),
                                        ("Configuration", settings, "Users/Configuration", {"userId": user["Id"]})):
            differ = {k: v for k, v in new.items() if user[part].get(k) != v}
            if differ:
                done.append(f"{user['Name']}: " + ", ".join(f"{k} -> {json.dumps(v)}" for k, v in differ.items()))
                if not dry_run:
                    self.jf.call("POST", path, params, {**user[part], **differ})
        return done

    def _clean(self, tags: list | None) -> list:
        """The list without our own two tags."""
        return [t for t in tags or [] if t not in self._tags().values()]

    def apply(self, user: dict, level: str, dry_run: bool = True, closed: bool = False) -> list[str]:
        """Give this person the settings for a level, or put back any that changed. `closed` hides every title."""
        return self._write(user, self._policy(user, closed), self._wanted(level), dry_run)

    def _policy(self, user: dict, closed: bool) -> dict:
        """An empty AllowedTags means no limit at all in Jellyfin, so it's always set along with the block."""
        tags = self._tags()
        return {"AllowedTags": [tags["AllowedTags"]],
                "BlockedTags": [*self._clean(user["Policy"].get("BlockedTags")), tags["BlockedTags"],
                                *([tags["AllowedTags"]] if closed else [])]}

    def _before(self, user: dict) -> dict:
        """What this person had. Our own tags are never part of that: putting one back would lock them out."""
        first = self.config["levels"][next(iter(self.config["levels"]))]
        saved = self._saved(user["Id"]).get("before") or {
            **{k: user["Policy"].get(k) for k in LISTS},
            **{k: user["Configuration"].get(k) for k in self._settings(first["code"])}}
        return {**saved, **{k: self._clean(saved[k]) for k in LISTS}}

    def _remember(self, user: dict, **level: str) -> None:
        """Without a level, the config keeps deciding it."""
        write_json(self._folder / f"{key(user['Id'])}.json", {"name": user["Name"], **level, "before": self._before(user)})

    def set(self, name: str, level: str, dry_run: bool = True) -> list[str]:
        """A new level needs a track that the titles on show may not have. So everything is hidden from this person
        until a pass has gone through them."""
        if level not in self.config["levels"]:
            raise ValueError(f"no level {level!r}; the config has {', '.join(self.config['levels'])}")
        user = self.find(name)
        ready = self._tags()["AllowedTags"]
        same = self.levels().get(key(user["Id"])) == level and user["Policy"].get("AllowedTags") == [ready] \
            and ready not in (user["Policy"].get("BlockedTags") or [])
        if not dry_run:  # saved first: a crash after this is repaired by the reconciler
            self._remember(user, level=level)
        done = self.apply(user, level, dry_run, closed=not same)
        return done + ([] if same else [f"{user['Name']}: sees nothing until the next good reconcile"]) \
            or [f"{user['Name']}: already set"]

    def remove(self, name: str, dry_run: bool = True) -> list[str]:
        """Everything back to what it was. Only our own tags are taken off a list the owner changed since."""
        user = self.find(name)
        if self._saved(user["Id"]).get("before") is None:  # never switched on here: Jellyfin's own defaults
            before = {**{k: [] for k in LISTS}, "AudioLanguagePreference": "", "SubtitleLanguagePreference": "",
                      "SubtitleMode": "Default", "PlayDefaultAudioTrack": True, "RememberAudioSelections": True,
                      "RememberSubtitleSelections": True}
        else:
            before = self._before(user)
        policy = {"AllowedTags": before["AllowedTags"],
                  "BlockedTags": list(dict.fromkeys([*before["BlockedTags"], *self._clean(user["Policy"].get("BlockedTags"))]))}
        settings = {k: v for k, v in before.items() if k not in LISTS}
        done = self._write(user, policy, settings, dry_run)
        if not dry_run:
            write_json(self._folder / f"{key(user['Id'])}.json", {"name": user["Name"], "level": None, "before": None})
        return done or [f"{user['Name']}: nothing to undo"]

    # ---------- used by the reconciler ----------

    def reapply(self, dry_run: bool = True) -> tuple[list[str], list[str]]:
        """(changes, problems). Saving the playback page in the web app can wipe these settings. This is also what
        opens access again after `hide_everything`, `hide` or `set`, so only a pass that hid all it should calls it."""
        done, problems = [], []
        users = {key(u["Id"]): u for u in self.jf.users()}
        until = self._closed_until()
        closed = time.time() < until
        if closed:
            done.append(f"note: everything stays hidden until {time.strftime('%H:%M:%S', time.localtime(until))}, for a planned stop")
        for user_id, level in self.levels().items():
            user = users.get(user_id)
            if user is None:
                problems.append(f"viewer {user_id} isn't a Jellyfin user any more")
                continue
            if level not in self.config["levels"]:
                problems.append(f"{user['Name']} has an unknown level {level!r}")
                continue
            if not self._saved(user_id):  # from the config: remember what was there
                done.append(f"{user['Name']}: switched on from the config")
                if not dry_run:
                    self._remember(user)
            done += self.apply(user, level, dry_run, closed)
        return done, problems

    def hide_everything(self, dry_run: bool = False) -> tuple[list[str], list[str]]:
        """(changes, problems). Block the ready tag itself for every viewer: the last resort when something couldn't be
        hidden, and the way to stop safely. The next good pass undoes it. One person's failure doesn't spare the rest."""
        done, problems = [], []
        users = {key(u["Id"]): u for u in self.jf.users()}
        for user_id in self.levels():
            if (user := users.get(user_id)) is None:
                continue
            if not dry_run and not self._saved(user_id):
                try:
                    self._remember(user)
                except OSError as exc:  # hiding matters more
                    problems.append(f"{user['Name']}: earlier settings not saved: {exc}")
            try:
                done += self._write(user, self._policy(user, closed=True), {}, dry_run)
            except JellyfinError as exc:
                problems.append(f"couldn't hide everything from {user['Name']}: {exc}")
        return done, problems

    # ---------- a planned stop ----------

    def hide(self, minutes: float, dry_run: bool = True) -> tuple[list[str], list[str]]:
        """Close access before Jellyfin is stopped. The timer's passes leave it closed for this many minutes, so
        that one of them doesn't open it again before the stop. After that, the first good pass opens it."""
        if not dry_run:
            write_json(self._folder.parent / "closed.json", {"until": time.time() + minutes * 60})
        return self.hide_everything(dry_run)

    def _closed_until(self) -> float:
        try:
            return float(json.loads((self._folder.parent / "closed.json").read_text(encoding="utf-8"))["until"])
        except (OSError, ValueError, KeyError, TypeError):
            return 0
