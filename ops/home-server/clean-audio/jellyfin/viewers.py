"""Who has clean audio on, and the Jellyfin settings that make it work for them.

A person's level comes from the config, overlaid by what the `set` and `remove` commands stored in the state
folder. What a person had before is saved the first time, so `remove` can put it back.
"""
from __future__ import annotations

import json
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
            out[path.stem] = json.loads(path.read_text(encoding="utf-8"))["level"]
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
        code = self.config["levels"][level]["code"]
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

    def apply(self, user: dict, level: str, dry_run: bool = True) -> list[str]:
        """Give this person the settings for a level, or put back any that changed."""
        tags = self._tags()
        policy = {"AllowedTags": [tags["AllowedTags"]],
                  "BlockedTags": self._with(user["Policy"].get("BlockedTags"), tags["BlockedTags"],
                                            without=tags["AllowedTags"])}
        return self._write(user, policy, self._wanted(level), dry_run)

    @staticmethod
    def _with(tags: list | None, tag: str, without: str | None = None) -> list:
        return [t for t in tags or [] if t not in (tag, without)] + [tag]

    def set(self, name: str, level: str, dry_run: bool = True) -> list[str]:
        if level not in self.config["levels"]:
            raise ValueError(f"no level {level!r}; the config has {', '.join(self.config['levels'])}")
        user = self.find(name)
        saved = self._saved(user["Id"])
        before = saved.get("before") or {
            **{k: user["Policy"].get(k) or [] for k in LISTS},
            **{k: user["Configuration"].get(k) for k in self._wanted(level)}}
        if not dry_run:  # saved first: a crash after this is repaired by the reconciler
            write_json(self._folder / f"{key(user['Id'])}.json", {"name": user["Name"], "level": level, "before": before})
        return self.apply(user, level, dry_run) or [f"{user['Name']}: already set"]

    def remove(self, name: str, dry_run: bool = True) -> list[str]:
        """Everything back to what it was. Only our own tags are taken off a list the owner changed since."""
        user = self.find(name)
        saved = self._saved(user["Id"])
        before = saved.get("before")
        if before is None:  # switched on by the config alone, before this command ever ran
            before = {**{k: [] for k in LISTS}, "AudioLanguagePreference": "", "SubtitleLanguagePreference": "",
                      "SubtitleMode": "Default", "PlayDefaultAudioTrack": True, "RememberAudioSelections": True,
                      "RememberSubtitleSelections": True}
        ours = set(self._tags().values())
        policy = {k: list(dict.fromkeys([*before[k], *(t for t in user["Policy"].get(k) or []
                                                       if t not in ours and k == "BlockedTags")])) for k in LISTS}
        settings = {k: v for k, v in before.items() if k not in LISTS}
        done = self._write(user, policy, settings, dry_run)
        if not dry_run:
            write_json(self._folder / f"{key(user['Id'])}.json", {"name": user["Name"], "level": None, "before": None})
        return done or [f"{user['Name']}: nothing to undo"]

    # ---------- used by the reconciler ----------

    def reapply(self, dry_run: bool = True) -> tuple[list[str], list[str]]:
        """(changes, problems). Saving the playback page in the web app can wipe these settings."""
        done, problems = [], []
        users = {key(u["Id"]): u for u in self.jf.users()}
        for user_id, level in self.levels().items():
            user = users.get(user_id)
            if user is None:
                problems.append(f"viewer {user_id} isn't a Jellyfin user any more")
                continue
            if level not in self.config["levels"]:
                problems.append(f"{user['Name']} has an unknown level {level!r}")
                continue
            if not dry_run and not self._saved(user_id):  # from the config: remember what was there
                self.set(user_id, level, dry_run=False)
                done.append(f"{user['Name']}: switched on from the config")
            else:
                done += self.apply(user, level, dry_run)
        return done, problems

    def hide_everything(self) -> None:
        """The last resort when something couldn't be hidden: block the ready tag itself for every viewer.
        The next clean pass undoes it, because `apply` takes the tag off the blocked list again."""
        users = {key(u["Id"]): u for u in self.jf.users()}
        for user_id in self.levels():
            if user := users.get(user_id):
                tag = self.config["jellyfin"]["ready_tag"]
                self._write(user, {"BlockedTags": self._with(user["Policy"].get("BlockedTags"), tag)}, {}, False)
