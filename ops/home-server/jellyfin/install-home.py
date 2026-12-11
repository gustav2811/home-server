#!/usr/bin/python3
"""Klingbiel TV home: editorial theme, billboard and Netflix-style rows. Run as root on the server.

    install-home.py --rollout <userId>[,<userId>...]   theme + billboard for these users only (testing)
    install-home.py --rollout <ids> --rows-everyone     same, but the new rows for everyone
    install-home.py --rollout all                       everyone
    install-home.py ... --event-early <userId>[,...]    these users get the whole Harry Potter event now (review)
    install-home.py --remove                            take the script out, rows back to Jellyfin's home

What it sets (idempotent, prints a diff-like summary):
1. JavaScript Injector: one script, "Klingbiel: Home" (home/klingbiel-home.js), signed-in users only.
   The rollout list is baked into the script, so the theme and billboard only appear for those users.
2. Collection Sections: "Picked for You" (each viewer's curator playlist) and the curator's Top 10 Films / Series.
3. Home Screen Sections: the row order below. Core rows are admin-locked so saved per-user settings
   can't hide them. The rows are on for everyone whenever the plugin is enabled globally, which this
   does for `--rollout all` or with `--rows-everyone`. A per-user test is not possible on Jellyfin 12:
   HSS 3.0.4 reads the per-user switch through `userSettings.getData()`, which jellyfin-web 12 no
   longer has, so only the global switch counts (the per-user preference is still set, for when
   that is fixed upstream).

A new Collection Sections row only registers when Jellyfin starts: the script says when to restart.
Uses the curator's Jellyfin API key through curator.py, like install-delete-button.py.
See docs/family-tv-client-plan.md, Part 3.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, "/opt/home-server-devops/bin")
import curator  # noqa: E402

JSI = "f5a34f7b-2e8a-4e6a-a722-3a216a81b374"            # JavaScript Injector
NAME = "Klingbiel: Home"
SCRIPT = Path(__file__).with_name("home") / "klingbiel-home.js"
# Served to everyone, signed in or not: on tv.klingbiel.org it hides the password form the edge refuses anyway.
SIGNIN_NAME = "Klingbiel: Sign-in page"
SIGNIN = Path(__file__).with_name("home") / "klingbiel-signin.js"
PICKS_ID = "KinoPickedForYou"
# Collection Sections rows we own: the viewer's curator playlist, and the curator's ranked Top 10 lists
# (curator.py top-ten; Home Screen Sections' own Top Ten row is not registered in 3.0.4).
CS_ROWS = [
    {"UniqueId": PICKS_ID, "DisplayText": "Picked for You", "CollectionName": "Picked for You", "SectionType": "Playlist"},
    {"UniqueId": "KinoTop10Films", "DisplayText": "Top 10 Films in the House", "CollectionName": "Top 10 Films", "SectionType": "Collection"},
    {"UniqueId": "KinoTop10Series", "DisplayText": "Top 10 Series in the House", "CollectionName": "Top 10 Series", "SectionType": "Collection"},
]

# (SectionId, view, admin-locked, instances). Order is the list order. Anything else stays off.
# "instances" only matters for sections HSS can repeat (Because You Watched, Genre, ...): HSS shows
# Random(LowerLimit, UpperLimit) copies, so (1, 3) means one or two rows. Item counts are fixed by HSS.
ROWS = [
    ("ContinueWatchingNextUp", "Landscape", True, (0, 1)),
    (PICKS_ID, "Portrait", True, (0, 1)),
    ("KinoTop10Series", "Portrait", True, (0, 1)),
    ("KinoTop10Films", "Portrait", True, (0, 1)),
    ("BecauseYouWatched", "Portrait", True, (1, 3)),
    ("RecentlyAddedMovies", "Portrait", True, (0, 1)),
    ("RecentlyAddedShows", "Portrait", True, (0, 1)),
    # Staff picks: three rows Kino fills with a shelf each (curator.py staff-pick / sync_staff_picks writes them).
    ("KinoStaffPick1", "Portrait", True, (0, 1)),
    ("KinoStaffPick2", "Portrait", True, (0, 1)),
    ("KinoStaffPick3", "Portrait", True, (0, 1)),
    ("GustavHarryPotter", "Portrait", False, (0, 1)),
    ("HiddenGems", "Portrait", True, (0, 1)),
    ("CollectionsSection", "Portrait", False, (0, 1)),
    ("MyMedia", "Landscape", False, (0, 1)),
]


def plugin_id(jf, name):
    for p in jf.call("GET", "/Plugins"):
        if p["Name"] == name:
            if p.get("Status") != "Active":
                raise SystemExit(f"{name} is {p.get('Status')}; restart Jellyfin and run this again")
            return p["Id"]
    raise SystemExit(f"{name} is not installed")


def set_script(jf, rollout, early=()):
    cfg = jf.call("GET", f"/Plugins/{JSI}/Configuration")
    scripts = [s for s in cfg.get("CustomJavaScripts") or [] if s.get("Name") not in (NAME, SIGNIN_NAME)]
    body = None
    if rollout is not None:
        scripts.append({"Name": SIGNIN_NAME, "Script": SIGNIN.read_text(), "Src": "", "Enabled": True, "RequiresAuthentication": False})
        body = SCRIPT.read_text().replace("'__ROLLOUT__'", json.dumps(rollout if rollout == "all" else json.dumps(rollout)))
        body = body.replace("'__EARLY__'", json.dumps(json.dumps(list(early))))
        scripts.append({"Name": NAME, "Script": body, "Src": "", "Enabled": True, "RequiresAuthentication": True})
    cfg["CustomJavaScripts"] = scripts
    jf.call("POST", f"/Plugins/{JSI}/Configuration", body=cfg)
    mine = [s for s in jf.call("GET", f"/Plugins/{JSI}/Configuration").get("CustomJavaScripts") or [] if s.get("Name") == NAME]
    if rollout is None:
        print(f"script: {'removed' if not mine else 'STILL THERE'}")
        return not mine
    signin = [s for s in jf.call("GET", f"/Plugins/{JSI}/Configuration").get("CustomJavaScripts") or [] if s.get("Name") == SIGNIN_NAME]
    ok = (len(mine) == 1 and mine[0].get("Script") == body and mine[0].get("RequiresAuthentication")
          and len(signin) == 1 and signin[0].get("Script") == SIGNIN.read_text() and not signin[0].get("RequiresAuthentication"))
    print(f"script: {'in place' if ok else 'NOT saved as sent'} (rollout {rollout if rollout == 'all' else len(rollout)} users)")
    return ok


def set_cs_rows(jf):
    cs = plugin_id(jf, "Collection Sections")
    cfg = jf.call("GET", f"/Plugins/{cs}/Configuration")
    sections = cfg.get("Sections") or []
    have = {x.get("UniqueId"): x for x in sections}
    missing = [r for r in CS_ROWS if have.get(r["UniqueId"]) != r]
    if not missing:
        print("collection sections: our rows already defined")
        return False
    cfg["Sections"] = [x for x in sections if x.get("UniqueId") not in {r["UniqueId"] for r in CS_ROWS}] + CS_ROWS
    jf.call("POST", f"/Plugins/{cs}/Configuration", body=cfg)
    print(f"collection sections: set {', '.join(r['DisplayText'] for r in missing)} (needs a Jellyfin restart to appear)")
    return True


def set_rows(jf, enabled_globally, restore=False):
    hss = plugin_id(jf, "Home Screen Sections")
    cfg = jf.call("GET", f"/Plugins/{hss}/Configuration")
    existing = {s["SectionId"]: s for s in cfg.get("SectionSettings") or []}
    out = []
    if not restore:
        for i, (sid, view, locked, (lower, upper)) in enumerate(ROWS, start=1):
            s = dict(existing.get(sid) or {"SectionId": sid, "LowerLimit": 0, "HideWatchedItems": False, "PluginConfigurations": []})
            s.update({"Enabled": True, "OrderIndex": i, "ViewMode": view, "LowerLimit": lower, "UpperLimit": upper, "AllowUserOverride": not locked})
            out.append(s)
        for sid, s in existing.items():
            if sid not in {r[0] for r in ROWS}:
                # locked off too: a viewer's saved settings would otherwise keep an old row on their Home
                out.append(dict(s, Enabled=False, AllowUserOverride=False, OrderIndex=len(out) + 1))
        cfg["SectionSettings"] = out
    cfg["Enabled"] = enabled_globally
    cfg["AllowUserOverride"] = True
    jf.call("POST", f"/Plugins/{hss}/Configuration", body=cfg)
    after = jf.call("GET", f"/Plugins/{hss}/Configuration")
    order = [s["SectionId"] for s in sorted(after.get("SectionSettings") or [], key=lambda s: s["OrderIndex"]) if s.get("Enabled")]
    print(f"home screen sections: globally {'ON' if after.get('Enabled') else 'off'}; rows: {', '.join(order)}")


def set_modular_home(jf, user_ids, on):
    for uid in user_ids:
        path = f"/DisplayPreferences/usersettings?userId={uid}&client=emby"
        prefs = jf.call("GET", path)
        prefs.setdefault("CustomPrefs", {})["useModularHome"] = "true" if on else "false"
        jf.call("POST", path, body=prefs)
        print(f"user {uid[:8]}: modular home {'on' if on else 'off'}")


def main(argv):
    jf = curator.services(curator.config()).get("jf")
    if not jf:
        print("no Jellyfin API key", file=sys.stderr)
        return 2
    if "--remove" in argv:
        ok = set_script(jf, None)
        set_rows(jf, enabled_globally=False, restore=True)
        return 0 if ok else 1
    if "--rollout" not in argv:
        print(__doc__)
        return 2
    arg = argv[argv.index("--rollout") + 1]
    users = {u["Id"].replace("-", "").lower(): u["Name"] for u in jf.call("GET", "/Users")}
    if arg == "all":
        rollout = "all"
    else:
        rollout = [x.replace("-", "").lower() for x in arg.split(",") if x]
        unknown = [x for x in rollout if x not in users]
        if unknown:
            print(f"unknown user ids: {unknown}", file=sys.stderr)
            return 2
    early = []
    if "--event-early" in argv:
        early = [x.replace("-", "").lower() for x in argv[argv.index("--event-early") + 1].split(",") if x]
        if [x for x in early if x not in users]:
            print(f"unknown user ids in --event-early: {early}", file=sys.stderr)
            return 2
    ok = set_script(jf, rollout, early)
    if early:
        print(f"event early access: {len(early)} user(s)")
    restart = set_cs_rows(jf)
    set_rows(jf, enabled_globally=(rollout == "all" or "--rows-everyone" in argv))
    if rollout != "all":
        set_modular_home(jf, rollout, True)
    if restart:
        print("RESTART NEEDED: systemctl restart jellyfin.service (new Collection Sections rows register at startup)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
