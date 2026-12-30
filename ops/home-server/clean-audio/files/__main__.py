"""python3 -m files [--config FILE] COMMAND ...

  add FILE --audio CLEAN.m4a [--srt CLEAN.srt]   put clean tracks into one file, by the safe path (for M0)
  strip FILE                                     take our clean tracks out again
  verify ORIGINAL NEW [--trimmed]                compare two files; changes nothing. --trimmed: the subtitles that
                                                 files.keep_subtitles doesn't name were left out on purpose
  finish                                         after hold_hours: check once more, then let originals go
  restore ID / discard ID                        decide about an original that finish reports, or about a journal
                                                 entry that can't be read (discard only)
  recover                                        after a crash: finish or undo what was interrupted
  drive                                          is the drive fine?
  clear                                          after a stop: the drive has been checked, carry on

Everything that changes a file is a dry run unless --apply is given.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from contract.config import load_config
from contract.interfaces import Addition, Busy, DriveTrouble
from contract.record import Fingerprint

from .compare import compare, extra_subtitles, label, probe
from .downloads import DownloadsError, QBittorrent
from .drive import Drive
from .mux import Unsuitable
from .replacer import Refused, SafeReplacer
from .tools import ToolFailed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m files", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", type=Path)
    sub = parser.add_subparsers(dest="command", required=True)

    def command(name: str, *, changes: bool = True) -> argparse.ArgumentParser:
        p = sub.add_parser(name)
        if changes:
            p.add_argument("--apply", action="store_true", help="really do it")
        return p

    p = command("add")
    p.add_argument("file", type=Path)
    p.add_argument("--audio", type=Path, required=True)
    p.add_argument("--srt", type=Path)
    p.add_argument("--title", default="Clean")
    p.add_argument("--code", help="mis (the default) or qaa to qae")
    p = command("strip")
    p.add_argument("file", type=Path)
    p.add_argument("--code", action="append", help="only these codes")
    p = command("verify", changes=False)
    p.add_argument("original", type=Path)
    p.add_argument("new", type=Path)
    p.add_argument("--trimmed", action="store_true")
    for name in ("restore", "discard"):
        command(name).add_argument("id")
    for name in ("finish", "recover", "clear"):
        command(name)
    command("drive", changes=False)
    args = parser.parse_args(argv)
    try:
        return _run(args)
    except (Refused, Unsuitable, Busy, DownloadsError, ToolFailed, ValueError, OSError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    except DriveTrouble as exc:
        print(f"DRIVE TROUBLE, everything has stopped: {exc}", file=sys.stderr)
        return 3


def _run(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    if args.command == "verify":
        extra = extra_subtitles(probe(args.original), config["files"]["keep_subtitles"] or []) if args.trimmed else []
        result = compare(args.original, args.new, extra)
        for n in extra:
            print(f"left out: {label(result.old.streams[n], n)}")
        for n in result.added:
            print(f"added: {label(result.new.streams[n], n)}")
        print("\n".join(result.differences) or f"everything {'else ' if extra else ''}in the original is in the new "
              "file, unchanged")
        return 1 if result.differences else 0

    drive = Drive(config)
    if args.command == "drive":
        lines = drive.report()
        print("\n".join(lines))
        return 0 if lines[0] == "the drive is fine" else 3
    dry = not args.apply
    if args.command == "clear":
        lines = drive.clear(dry)
        print("\n".join(lines))
        return 1 if lines[0].startswith("not") else 0
    replacer = SafeReplacer(config, QBittorrent.from_config(config), drive=drive)
    if args.command in ("add", "strip"):
        if args.command == "add":
            code = args.code or config["levels"]["launch"]["code"]
            additions = [Addition(args.audio, "audio", code, args.title)]
            if args.srt:
                additions.append(Addition(args.srt, "subtitle", code, "Clean"))
            result = replacer.replace(args.file, additions, Fingerprint.of(args.file), lambda path, mark: None, dry)
        else:
            result = replacer.strip(args.file, args.code, dry)
        if result.differences:
            print("refused, the new file would differ:\n" + "\n".join(result.differences))
            return 1
        print(f"{'checked, and would become' if dry else 'done:'} {result.path} ({result.output.size:,} bytes)")
        if result.left_out:
            print(f"without {len(result.left_out)} subtitles in other languages: {', '.join(result.left_out)}")
        if result.held:
            print(f"the original is held at {result.held}")
    elif args.command in ("restore", "discard"):
        print(replacer.decide(args.id, args.command == "restore", dry))
    else:
        lines = replacer.finish_held(dry_run=dry) if args.command == "finish" else replacer.recover(dry_run=dry)
        print("\n".join(lines) or "nothing to do")
    if dry:
        print("dry run: nothing in the library changed. Use --apply to do it.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
