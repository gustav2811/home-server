"""Command line. Everything that changes Jellyfin or a record is a dry run unless --apply is given.

  python3 -m jellyfin --config FILE reconcile [--wait SECONDS] [--apply]
  python3 -m jellyfin --config FILE hide [--minutes N] [--apply]
  python3 -m jellyfin --config FILE viewers
  python3 -m jellyfin --config FILE set USER LEVEL [--apply]
  python3 -m jellyfin --config FILE remove USER [--apply]
  python3 -m jellyfin --config FILE uninstall [--apply]
  python3 -m jellyfin --config FILE web [--remove] [--apply]
  python3 -m jellyfin --config FILE subtitles [--apply]
  python3 -m jellyfin --config FILE release TITLE [--apply]
  python3 -m jellyfin --config FILE copy-history OLD NEW [--apply]
  python3 -m jellyfin --config FILE ready TITLE
  python3 -m jellyfin --config FILE last-watched USER [--minutes N]
"""
from __future__ import annotations

import argparse
import sys

from contract.config import load_config
from contract.record import ContractError

from . import web
from .api import JellyfinError
from .history import last_watched
from .releaser import Releaser


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m jellyfin", description=__doc__.splitlines()[0])
    parser.add_argument("--config", default="/etc/clean-audio/clean-audio.json")
    sub = parser.add_subparsers(dest="command", required=True)

    def command(name: str, text: str, *args: str, changes: bool = True) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=text, description=text)
        for arg in args:
            p.add_argument(arg)
        if changes:
            p.add_argument("--apply", action="store_true", help="do it; without this, only say what would happen")
        return p

    command("reconcile", "Make every tag and viewer setting match the files.").add_argument(
        "--wait", type=float, default=0, metavar="SECONDS", help="first wait up to this long for Jellyfin to come up")
    command("hide", "Run this just before stopping Jellyfin: hides everything from the viewers. The first good "
            "reconcile after --minutes shows it again.").add_argument(
        "--minutes", type=float, default=5, help="how long the passes of the timer leave it closed (default 5)")
    command("viewers", "Who has clean audio on.", changes=False)
    command("set", "Switch clean audio on for someone, or change their level.", "user", "level")
    command("remove", "Switch it off and put their old settings back.", "user")
    command("uninstall", "Take both tags, our locks and the warning line off every title. First stop whatever runs "
            "reconcile, empty the import script setting in Sonarr and Radarr, and use remove for everyone.")
    command("web", "Keep our tags off the web pages, and let these viewers search and request in Seerr.").add_argument(
        "--remove", action="store_true", help="take both out again")
    command("subtitles", "Let Jellyfin take the subtitles out of every ready file now. Otherwise it does that at the "
            "first play, and they appear minutes late. Reads each new file once, one at a time.")
    command("release", "Show a held title as it is.", "title")
    command("copy-history", "Copy everyone's watch history to a title's new file.", "old", "new")
    command("ready", "Is this title ready? Exit status 0 or 1.", "title", changes=False)
    command("last-watched", "What someone played lately, and where they were.", "user", changes=False) \
        .add_argument("--minutes", type=float, default=30)
    args = parser.parse_args(argv)
    dry_run = not getattr(args, "apply", False)
    problems: list[str] = []
    try:
        config = load_config(args.config)
        releaser = Releaser(config)
        if args.command == "ready":
            ready = releaser.is_ready(args.title)
            print("ready" if ready else "not ready")
            return 0 if ready else 1
        if args.command == "viewers":
            users = {u["Id"].replace("-", ""): u["Name"] for u in releaser.jf.users()}
            for user_id, level in releaser.viewers.levels().items():
                print(f"{users.get(user_id, user_id)}: {level}")
            return 0
        if args.command == "last-watched":
            rows = last_watched(releaser.jf, releaser.viewers.find(args.user), args.minutes, releaser.paths.title)
            for row in rows:
                at = "finished, or barely started" if row["position"] is None else _clock(row["position"])
                print(f"{row['at']}  {'playing' if row['playing'] else 'stopped'} at {at}  {row['title']}"
                      + (f"  on {row['device']}" if row["device"] else ""))
            if not rows:
                print(f"nothing in the last {args.minutes:g} minutes")
            return 0
        if args.command == "reconcile":
            releaser.jf.await_up(args.wait)
            lines = releaser.reconcile(dry_run)
            problems = releaser.last_problems
        elif args.command == "uninstall":
            lines = releaser.uninstall(dry_run)
            problems = releaser.last_problems
            lines = lines + web.remove(releaser.jf, releaser.ready_tag, dry_run) or ["nothing to undo"]
        elif args.command == "web":
            tags = (releaser.ready_tag,) if args.remove else (releaser.ready_tag, releaser.blocking_tag)
            lines = (web.remove if args.remove else web.install)(releaser.jf, *tags, dry_run) or ["nothing to change"]
        elif args.command == "subtitles":
            lines, problems = releaser.prepare_subtitles(dry_run)
        elif args.command in ("hide", "set", "remove"):
            with releaser.alone():
                if args.command == "hide":
                    lines, problems = releaser.viewers.hide(args.minutes, dry_run)
                elif args.command == "set":
                    lines = releaser.viewers.set(args.user, args.level, dry_run)
                else:
                    lines = releaser.viewers.remove(args.user, dry_run)
        elif args.command == "release":
            releaser.release(args.title, dry_run)
            lines = [f"{args.title}: released as it is; it shows after the next reconcile"]
        else:
            with releaser.alone():
                lines = releaser.history.copy(args.old, args.new, dry_run)
    except (JellyfinError, ContractError, OSError, ValueError) as exc:
        print(f"failed: {exc}", file=sys.stderr)
        return 1
    for line in lines:
        print(line)
    if dry_run:
        print("Dry run. Nothing was changed; add --apply to do it.")
    for line in problems:
        print(f"problem: {line}", file=sys.stderr)
    return 1 if problems else 0


def _clock(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 3600}:{s // 60 % 60:02}:{s % 60:02}"


if __name__ == "__main__":
    raise SystemExit(main())
