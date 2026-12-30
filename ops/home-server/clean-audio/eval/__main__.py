"""python3 -m eval [--config FILE] COMMAND. See README.md."""
from __future__ import annotations

import argparse
import importlib
import json
import sys
from pathlib import Path

from contract.config import WordList, load_config
from contract.record import ContractError, Fingerprint, Store, relative_title

from . import dialogue, mark, replay, scoring
from .compare import compare, held_back_problems
from .replay import ReplayError, Run
from .testset import DESIGN, HELD_BACK, PEOPLE, TestSet, TestSetError
from .widesearch import search_title

ROUGH_SUBTITLES = 2.5  # word times spread over a cue can be this far off


def attribute(spec: str):
    """module:name, so the pipeline's parts can be handed in without this area importing them."""
    module, _, name = spec.partition(":")
    if not module or not name:
        raise SystemExit(f"{spec!r} should look like module:name")
    return getattr(importlib.import_module(module), name)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m eval", description="Test set, scoring and version comparison.")
    parser.add_argument("--config", help="clean-audio.json; the defaults are used without it")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("search", help="add a title and queue every possible hit for marking")
    p.add_argument("title", help="path inside the library")
    p.add_argument("--role", required=True, choices=(DESIGN, HELD_BACK))
    p.add_argument("--m1", action="store_true", help="one of the five hand-counted titles")
    p.add_argument("--srt", help="read this subtitle file instead of the saved transcript")
    p.add_argument("--kind", choices=("film", "episode"), default="film", help="with --srt")

    p = sub.add_parser("import-run", help="queue words a run flagged that nobody has marked, and the M1 cuts")
    p.add_argument("run")

    p = sub.add_parser("mark", help="serve the marking page")
    p.add_argument("--as", dest="who", choices=PEOPLE, default="owner")
    p.add_argument("--bind", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8097)
    p.add_argument("--public-origin", help="the address the browser uses, if it comes through a tunnel or proxy")

    sub.add_parser("status", help="what still has to be marked")

    p = sub.add_parser("replay", help="run a version over saved transcripts")
    p.add_argument("--decide", required=True, help="module:function, a contract Decide")
    p.add_argument("--judge", required=True, help="module:callable that takes the config and returns a Judge")
    p.add_argument("--label", default="", help="a readable name, such as 8")
    p.add_argument("--words", help="another word list than the config's")
    p.add_argument("--transcripts", help="another state folder to read transcripts from, for a new speech model")
    p.add_argument("--sample", type=int, help="only this many titles; use it when the judge's instructions changed")
    p.add_argument("--test-set-only", action="store_true")
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--out", required=True)

    p = sub.add_parser("from-records", help="make a run of what was really done to the finished titles")
    p.add_argument("--version")
    p.add_argument("--out", required=True)

    p = sub.add_parser("score", help="score a run against section 9")
    p.add_argument("run")
    p.add_argument("--scope", choices=("m1", DESIGN, HELD_BACK, "all"), default="m1")

    p = sub.add_parser("compare", help="may the new version replace the current one? Exits 1 if not")
    p.add_argument("current")
    p.add_argument("new")
    p.add_argument("--new-recogniser", action="store_true", help="the speech model is what changed")
    p.add_argument("--for-designer", action="store_true", help="JSON without anything about held-back titles")

    p = sub.add_parser("preview", help="what the new version would change")
    p.add_argument("current")
    p.add_argument("new")

    args = parser.parse_args(argv)
    try:
        return run(args)
    except (TestSetError, ReplayError, ContractError, OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


def run(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    state = Path(config["state_dir"])
    testset, store = TestSet(state), Store(state)

    if args.command == "search":
        name = relative_title(args.title)
        if args.srt:
            source = Fingerprint.of(Path(config["library_root"]) / name)
            script = dialogue.read_srt(args.srt, name, args.kind, source)
        elif (script := store.load_transcript(name)) is None:
            raise TestSetError(f"{name}: no saved transcript; give --srt to use a subtitle file")
        title, added = search_title(testset, script, WordList.load(config["words_file"]), args.role, args.m1,
                                    ROUGH_SUBTITLES if args.srt else scoring.SLACK)
        print(f"{title.title}: {added} new words to mark, {len(title.unmarked)} open")

    elif args.command == "import-run":
        words, edits = replay.import_run(testset, Run.load(args.run))
        print(f"{words} new words and {edits} cuts to mark")

    elif args.command == "mark":
        server = mark.Server(testset, args.bind, args.port, args.who, args.public_origin)
        if args.bind not in ("127.0.0.1", "localhost"):
            print("Warning: others on this network can read this unencrypted page's traffic.", file=sys.stderr)
        print(f"Open this link. It works once:\n{server.url}\nCtrl+C stops. Every answer is already saved.", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()

    elif args.command == "status":
        for t in testset.all():
            print(f"{t.title} [{t.role}{', M1' if t.m1 else ''}]: {'; '.join(t.problems()) or 'complete'}")
        for reason in (found := held_back_problems(testset, config)):
            print(reason.text)
        print("No version can be accepted yet." if found else "The held-back titles are complete.")

    elif args.command == "replay":
        source = Store(args.transcripts) if args.transcripts else store
        words, judge = WordList.load(args.words or config["words_file"]), attribute(args.judge)(config)
        every = replay.transcripts(source)
        titles = [t.title for t in testset.all()] if args.test_set_only else every
        if args.sample:
            titles = replay.choose_sample(titles, args.sample, args.seed)
        done = replay.replay(source, titles, attribute(args.decide), words, judge, config,
                             replay.version_for(config, words, judge, replay.recogniser_of(source)), state / "eval" / "judge-cache", args.label,
                             len(every) if args.sample else None)
        done.save(args.out)
        print(f"Version {done.label} ({done.version}): {len(done.titles)} titles replayed, {len(done.failed)} failed")
        for name, why in done.failed.items():
            print(f"    {name}: {why}")
        return 1 if done.failed else 0

    elif args.command == "from-records":
        done = replay.from_records(store, args.version)
        done.save(args.out)
        print(f"Version {done.version}: {len(done.titles)} titles, {len(done.failed)} left out")

    elif args.command == "score":
        result = scoring.score(testset, Run.load(args.run), config, args.scope)
        print(scoring.report(result))
        return 0 if result.met else 1

    elif args.command == "compare":
        result = compare(testset, Run.load(args.current), Run.load(args.new), config, args.new_recogniser)
        print(json.dumps(result.for_designer()) if args.for_designer else result.text())
        return 0 if result.accepted else 1

    elif args.command == "preview":
        result = replay.preview(Run.load(args.current), Run.load(args.new))
        print(result.text)
        if result.judge_changed and result.sampled_from is None:
            print("The judge changed, so this replay asked it about every title again.")
        for name in result.changed:
            print(f"    {name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
