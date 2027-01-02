#!/usr/bin/env python3
"""One title at a time, by hand, for M0 and M1. The nightly job comes in M3. TITLE is the path inside the library.

  run.py --config FILE add TITLE --audio CLEAN.m4a --srt CLEAN.srt [--code qaa] [--apply]
                                            M0: put in a clean track you made, and mark the title as ready
  run.py --config FILE title TITLE [--apply]            M1: find, judge, remove, check, put in
  run.py --config FILE recover [--apply]    after a crash: finish or undo what was interrupted
  run.py --config FILE finish  [--apply]    a day later: read the new files again, then let the originals go

Titles start with movies/ or series/. Without --apply, `title` listens, asks Claude and builds the whole new file, then throws it away. A title that can't
be judged yet is only remembered with --apply, so the 24 hours before the fallback don't count in a dry run.
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

from contract.config import load_config
from contract.interfaces import Addition, Busy, DriveTrouble, Judge
from contract.job import finish_conversions, run_title
from contract.record import EPISODE, FAILED, FILM, HELD, READY, Fingerprint, Store, TitleRecord
from files.downloads import DownloadsError, QBittorrent
from files.mux import Unsuitable
from files.replacer import Refused, SafeReplacer
from files.tools import ToolFailed
from jellyfin.api import JellyfinError
from jellyfin.releaser import Releaser
from pipeline.audio import probe


def judge_as(config: dict, user: str | None, auth_folder: str) -> Judge:
    """Claude, as an unprivileged user with the server's existing credential (devops-agent/claude_auth.py)."""
    from pipeline.judge import ClaudeJudge
    if not user:
        return ClaudeJudge(config)
    sys.path.insert(0, auth_folder)
    import claude_auth
    env, prefix = claude_auth.runuser_prefix(user)
    return ClaudeJudge(config, prefix, env, user=user)


def add_by_hand(title: str, kind: str, args: argparse.Namespace, config: dict, store: Store, replacer: SafeReplacer,
                releaser: Releaser) -> str:
    """A track somebody made and listened to. Its record has no words, so it can't be replayed or scored."""
    root, code = Path(config["library_root"]), args.code or config["levels"]["launch"]["code"]
    source = root / title
    expected, duration = Fingerprint.of(source), probe(source).duration
    if args.apply and releaser.playing(title):
        raise Busy(f"{title} is playing")
    additions = [Addition(args.audio, "audio", code, "Clean")]
    if args.srt:
        additions.append(Addition(args.srt, "subtitle", code, "Clean"))

    def ready(path: Path, output: Fingerprint) -> None:
        name = str(path.relative_to(root))
        renamed = name != title
        store.save(TitleRecord(title=name, kind=kind, status=READY, version="by-hand", source=expected, output=output,
                               clean_codes=[code], duration=duration, previous_title=title if renamed else None,
                               history_pending=renamed, updated=datetime.now(timezone.utc).isoformat(timespec="seconds")))

    done = replacer.replace(source, additions, expected, ready, dry_run=not args.apply)
    if done.differences:
        raise ValueError("the new file would differ: " + "; ".join(done.differences))
    without = f", without {len(done.left_out)} subtitles in other languages" if done.left_out else ""
    return f"{done.path.relative_to(root)}{without}: " + ("ready; run the reconciler to show it" if args.apply
                                                          else "would become ready. Dry run: nothing was changed")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", required=True)
    sub = parser.add_subparsers(dest="command", required=True)
    one = sub.add_parser("title")
    one.add_argument("title", help="path inside the library")
    one.add_argument("--judge-user", help="run Claude as this user, with the credential in /etc/home-server-devops")
    one.add_argument("--auth-folder", default="/opt/home-server-devops/bin", help="where claude_auth.py is")
    hand = sub.add_parser("add")
    hand.add_argument("title")
    hand.add_argument("--audio", type=Path, required=True)
    hand.add_argument("--srt", type=Path)
    hand.add_argument("--code", help="default from the config (mis); qaa to test the fallback")
    for p in (hand, one, sub.add_parser("recover"), sub.add_parser("finish")):
        p.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)

    config = load_config(args.config)
    store, releaser = Store(config["state_dir"]), Releaser(config)
    replacer = SafeReplacer(config, QBittorrent.from_config(config))
    dry_run = not args.apply
    try:
        if args.command in ("recover", "finish"):
            lines = replacer.recover(dry_run=dry_run)
            if args.command == "finish":
                lines += replacer.finish_held(dry_run=dry_run)
            if args.apply:
                lines += finish_conversions(config, store, releaser)
            print("\n".join(lines) or "Nothing to do.")
            return 0
        kind = {"movies": FILM, "series": EPISODE}.get(Path(args.title).parts[0])
        if kind is None or not (Path(config["library_root"]) / args.title).is_file():
            raise ValueError(f"no such title: {args.title}")
        if args.command == "add":
            print(add_by_hand(args.title, kind, args, config, store, replacer, releaser))
            return 0
        from pipeline.build import make_pipeline
        pipeline = make_pipeline(config, judge=judge_as(config, args.judge_user, args.auth_folder), store=store)
        record = run_title(args.title, kind, config, store, pipeline, replacer, releaser, dry_run=dry_run)
    except Busy as exc:
        print(f"Not now: {exc}")
        return 3
    except DriveTrouble as exc:
        print(f"STOPPED, check the drive: {exc}", file=sys.stderr)
        return 4
    except (Refused, Unsuitable, ToolFailed, DownloadsError, JellyfinError, ValueError, RuntimeError, OSError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    print(f"{record.title}: {record.status}, {len(record.removed)} removed"
          + (f" ({record.hold_reason or record.error})" if record.status in (HELD, FAILED) else "")
          + ("" if args.apply else ". Dry run: nothing was changed"))
    return 1 if record.status == FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
