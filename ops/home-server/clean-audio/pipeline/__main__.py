"""python3 -m pipeline process|cut|compare. Reads a video, writes to an output folder, never to the library."""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

from contract.config import WordList, load_config
from contract.record import EPISODE, FILM, FAILED, HELD, to_dict, write_json

from . import build, manual
from .audio import ModelMissing, SoundError, choose_audio, probe
from .remove import METHODS, has_centre


def _out(given: str, config: dict, source: Path) -> Path:
    out, library = Path(given).resolve(), Path(config["library_root"]).resolve()
    if out == library or library in out.parents:
        raise SystemExit("refusing to write inside the library; choose another --out")
    if out == source.resolve().parent:
        raise SystemExit("refusing to write next to the source; choose another --out")
    return out


def main(argv: list[str] | None = None) -> int:
    top = argparse.ArgumentParser(prog="python3 -m pipeline", description=__doc__)
    commands = top.add_subparsers(dest="command", required=True)
    for name, text in (("process", "find, judge, remove and check a whole title"),
                       ("cut", "make a clean track from hand-made cuts (M0)"),
                       ("compare", "render the same scenes with every method (M1)")):
        sub = commands.add_parser(name, help=text)
        sub.add_argument("file", type=Path)
        sub.add_argument("--out", required=True, help="output folder, outside the library")
        sub.add_argument("--config", help="clean-audio.json; defaults apply without it")
        sub.add_argument("--models", help="folder with the models; default $CLEAN_AUDIO_MODELS, then the config")
        if name == "process":
            sub.add_argument("--kind", choices=(FILM, EPISODE), required=True)
            sub.add_argument("--words", help="word list; default from the config")
            sub.add_argument("--burned-in", action="store_true", help="the picture has subtitles in it")
        else:
            sub.add_argument("--cuts", required=True, type=Path,
                             help='text file with lines "START END [WORDS]"; - reads standard input')
        if name == "cut":
            sub.add_argument("--method", choices=(*METHODS, "silence"),
                             help="default from the config; silence and centre-mute need no model")
    args = top.parse_args(argv)
    if not args.file.is_file():
        raise SystemExit(f"no such file: {args.file}")
    try:
        config = load_config(args.config)
        out = _out(args.out, config, args.file)
        if args.command == "process":
            return _process(args, config, out)
        cuts = manual.parse_cuts(sys.stdin.read() if str(args.cuts) == "-" else args.cuts.read_text("utf-8"))
        if args.command == "compare":
            report = manual.compare(args.file, cuts, out, config, build.make_separator(config, args.models))
            print(json.dumps({"scenes": len(report["scenes"]), "methods": report["methods"], "out": str(out)}))
            return 0
        method = args.method or _default_method(args.file, config)
        needs_model = method in ("centre-separate", "mix-separate")
        report = manual.make_cuts(args.file, cuts, method, out, config,
                                  build.make_separator(config, args.models) if needs_model else None)
        for warning in report["warnings"]:
            print(f"warning: {warning}", file=sys.stderr)
        print(json.dumps(report, indent=1, ensure_ascii=False))
        return 0
    except (SoundError, ModelMissing, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


def _default_method(source: Path, config: dict) -> str:
    stream = choose_audio(probe(source).audio)
    name = config["audio"]["remover"]
    return name if has_centre(stream.layout, stream.channels) or not name.startswith("centre-") else \
        config["audio"]["stereo_remover"]


def _process(args: argparse.Namespace, config: dict, out: Path) -> int:
    words = WordList.load(args.words or config["words_file"])
    pipeline = build.make_pipeline(config, words, args.models)
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".work-", dir=out) as work:
        result = pipeline.process(args.file, args.file.name, args.kind, Path(work), burned_in=args.burned_in)
        files = {}
        for path in (result.clean_audio, result.clean_subtitles):
            if path:
                files[path.name] = str(path.replace(out / path.name))
    write_json(out / "record.json", to_dict(result.record))
    write_json(out / "transcript.json", to_dict(result.transcript))
    write_json(out / "details.json", result.details)
    if result.heard:
        write_json(out / "heard.json", to_dict(result.heard))
    record = result.record
    if deaf := result.details.get("checker_cannot_hear"):
        print(f"warning: the checker's vocabulary lacks {len(deaf)} listed words; see details.json", file=sys.stderr)
    print(json.dumps({"status": record.status, "why": record.error or record.hold_reason, "title": result.audio_title,
                      "removed": len(record.removed), "kept": len(record.words) - len(record.removed),
                      "files": files}, indent=1, ensure_ascii=False))
    return 1 if record.status in (FAILED, HELD) else 0


if __name__ == "__main__":
    raise SystemExit(main())
