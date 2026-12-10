#!/usr/bin/python3
"""Put the Delete button (delete-button.js) into Jellyfin's web client. Run as root on the server. Idempotent.

1. Installs the JavaScript Injector plugin (pinned version, from the n00bcodr repository Jellyfin
   Enhanced already comes from) when it is missing, then stops: restart Jellyfin
   (`systemctl restart jellyfin.service`) and run this again.
2. Adds or updates one injected script, "Klingbiel: Delete button", served only to signed-in users.
   Other injected scripts are left as they are.

Uses the curator's Jellyfin API key (/etc/home-server-devops/curator/jellyfin.token) through curator.py.
`--remove` takes the script out again (the plugin stays; uninstall it in the Dashboard if wanted).
"""
import sys
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, "/opt/home-server-devops/bin")
import curator  # noqa: E402

PLUGIN = "JavaScript Injector"
GUID = "f5a34f7b-2e8a-4e6a-a722-3a216a81b374"
VERSION = "4.2.0.0"
REPO = "https://raw.githubusercontent.com/n00bcodr/jellyfin-plugins/main/manifest.json"
NAME = "Klingbiel: Delete button"
SCRIPT = Path(__file__).with_name("delete-button.js")


def main(argv: list[str]) -> int:
    jf = curator.services(curator.config()).get("jf")
    if not jf:
        print("no Jellyfin API key", file=sys.stderr)
        return 2
    plugins = {p["Id"].replace("-", ""): p for p in jf.call("GET", "/Plugins")}
    plugin = plugins.get(GUID.replace("-", ""))
    if not plugin:
        if "--remove" in argv:
            print("plugin not installed; nothing to remove")
            return 0
        if REPO not in [r["Url"] for r in jf.call("GET", "/Repositories")]:
            print(f"add the plugin repository {REPO} first", file=sys.stderr)
            return 2
        jf.call("POST", f"/Packages/Installed/{quote(PLUGIN)}", {"assemblyGuid": GUID, "version": VERSION, "repositoryUrl": REPO})
        print(f"installing {PLUGIN} {VERSION}; restart Jellyfin (systemctl restart jellyfin.service), then run this again")
        return 3
    if plugin.get("Status") != "Active":
        print(f"{PLUGIN} is {plugin.get('Status')}; restart Jellyfin and run this again", file=sys.stderr)
        return 3
    cfg = jf.call("GET", f"/Plugins/{GUID}/Configuration")
    scripts = [s for s in cfg.get("CustomJavaScripts") or [] if s.get("Name") != NAME]
    if "--remove" not in argv:
        scripts.append({"Name": NAME, "Script": SCRIPT.read_text(), "Src": "", "Enabled": True, "RequiresAuthentication": True})
    cfg["CustomJavaScripts"] = scripts
    jf.call("POST", f"/Plugins/{GUID}/Configuration", body=cfg)
    after = jf.call("GET", f"/Plugins/{GUID}/Configuration")
    mine = [s for s in after.get("CustomJavaScripts") or [] if s.get("Name") == NAME]
    if "--remove" in argv:
        print("removed" if not mine else "still there?")
        return 0 if not mine else 1
    ok = len(mine) == 1 and mine[0].get("Enabled") and mine[0].get("RequiresAuthentication") and mine[0].get("Script") == SCRIPT.read_text()
    print(f"{NAME}: {'in place' if ok else 'NOT saved as sent'} ({PLUGIN} {plugin.get('Version')})")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
