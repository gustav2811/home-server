"""One title from start to finish: the only place that joins the areas. No scheduling here (that is M3)."""
from __future__ import annotations

import copy
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from .interfaces import Addition, DriveTrouble, Pipeline, Releaser, Replacer
from .record import FAILED, NOTHING, PROCESSING, READY, Fingerprint, Store, TitleRecord


class Busy(Exception):
    """Someone is watching, or Jellyfin can't say. Try again later."""


def _stamp(record: TitleRecord) -> TitleRecord:
    record.updated = datetime.now(timezone.utc).isoformat(timespec="seconds")
    return record


def run_title(title: str, kind: str, config: dict, store: Store, pipeline: Pipeline, replacer: Replacer,
              releaser: Releaser | None = None, level: str = "launch", dry_run: bool = True) -> TitleRecord:
    """Returns the title's record. A dry run does the listening and writes no record, transcript or library file."""
    root = Path(config["library_root"])
    source = root / title
    code = config["levels"][level]["code"]
    before = store.load(title)
    parent = Path(config["state_dir"]) / "work"
    parent.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="title-", dir=parent))
    try:
        result = pipeline.process(source, title, kind, work)
        record = result.record
        if not dry_run:
            store.save_transcript(result.transcript)
        if record.status == PROCESSING:
            if releaser is not None:
                try:
                    busy = releaser.playing(title)
                except Exception as exc:
                    raise Busy(f"can't tell whether {title} is playing: {exc}") from exc
                if busy:
                    raise Busy(f"{title} is playing")
            additions = [Addition(result.clean_audio, "audio", code, result.audio_title)]
            if result.clean_subtitles:
                additions.append(Addition(result.clean_subtitles, "subtitle", code, "Clean"))

            def ready(path: Path, output: Fingerprint) -> None:
                """Saved just before the rename. Until the new file is there it matches nothing: hidden."""
                record.title = str(path.relative_to(root))
                record.previous_title = title if record.title != title else None
                record.output, record.clean_codes, record.status = output, [code], READY
                store.save(_stamp(record))
                if record.previous_title:
                    moved = copy.deepcopy(result.transcript)
                    moved.title = record.title
                    store.save_transcript(moved)

            replaced = replacer.replace(source, additions, record.source, ready, dry_run=dry_run)
            if replaced.differences:
                raise RuntimeError("; ".join(replaced.differences))
            if not dry_run and record.previous_title:
                if releaser is not None:
                    releaser.copy_history(title, record.title, dry_run=False)
                store.delete(title)
        elif not dry_run:
            if record.status == NOTHING:
                record.output = record.source
            store.save(_stamp(record))
        return record
    except (Busy, DriveTrouble):
        raise
    except Exception as exc:
        failed = TitleRecord(title=title, kind=kind, status=FAILED, version=before.version if before else "",
                             source=Fingerprint.of(source), failures=(before.failures if before else 0) + 1,
                             error=f"{type(exc).__name__}: {exc}"[:500])
        current = store.load(title)
        if not dry_run and not (current and current.output and current.output.matches(source)):
            store.save(_stamp(failed))
        return failed
    finally:
        shutil.rmtree(work, ignore_errors=True)
