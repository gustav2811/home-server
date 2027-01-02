# eval: the test set, scoring and version comparison

Spec: sections 8 and 9 of [`docs/clean-audio-prd.md`](../../../../docs/clean-audio-prd.md). This is the logic the
monthly tuning will rest on, not the monthly loop itself.

## Commands

Run from `ops/home-server/clean-audio`. Add `--config FILE` before the command to use a real config.

```bash
python3 -m eval search "movies/A/A.mkv" --role held-back [--srt A.srt]   # add a title, queue every possible hit
python3 -m eval mark [--as person]             # the marking page; prints a link that works once
python3 -m eval status                         # what still has to be marked
python3 -m eval replay --decide MODULE:NAME --judge MODULE:NAME --label 8 --out 8.json   # no listening
python3 -m eval from-records --out 7.json      # what was really done, for scoring M1
python3 -m eval import-run 8.json              # queue flagged words nobody marked, and the M1 cuts
python3 -m eval score 7.json                   # against section 9
python3 -m eval compare 7.json 8.json          # exits 1 when refused
python3 -m eval preview 7.json 8.json          # "Version 8 catches 4 more, loses none, changes 23 titles."
```

M1 titles are added with `--role design --m1`. A lock file keeps the page and the commands from overwriting each
other. `--as person` can rate cuts and fill gaps, but never changes an answer the owner gave. To use the page on a phone, put a tunnel or proxy with HTTPS in front of it and give its
address with `--public-origin https://name:port`.

Everything is stored under `state_dir` and never in the repo: `testset/` (marks and the transcripts they were made
from) and `eval/judge-cache/`. A title is recognised by its file and its earlier names as well as its path, so a
renamed held-back title stays held back. It contains subtitle text and the real words.

## How a version is judged

`compare` refuses unless all of this holds, and names what didn't:

1. The configured number of held-back titles exists, and every word the wide search found on them is marked by a
   person. Until then it gives no figures at all.
2. Both runs cover the same titles, files and transcripts, and are different versions. When the speech model is what
   changed, say so with `--new-recogniser`; the files and subtitles must still be the same.
3. Every strong word or slur the current version catches is still caught, on held-back and design titles alike.
4. On the held-back titles, and separately on the design titles, no more listed words are missed and no more innocent
   words are lost. Separately, so that cases a version was tuned on can't pay for a loss elsewhere.
5. It is better overall on the held-back titles: **strictly fewer missed words or strictly fewer lost innocent words,
   and not more of either.** No weighting between the two, because any weight would let a version buy one kind of
   mistake with the other. A tie is refused.
6. Its cuts are right. A word counts as caught only if cuts cover at least 80% of it. There is no tolerance when both runs
   used the marked transcripts. With another speech model, a word's own cut may be 0.2 seconds off, but never more than
   half the word; for finished titles, whose times were moved to the actual sound, 0.5 seconds. A cut that misses its
   own word, or a replayed cut that doesn't name its words, is an error.
7. Its cuts aren't wider. The other words inside each cut are counted on the marked dialogue. For each word both
   versions catch, that number may not rise, whatever happens elsewhere; no cut may take more than `judge.max_extra_cut_words`. A newly caught word may have
   a best cut within that limit, since there is no earlier cut to compare it with. If wider cuts really are better,
   `import-run` queues their sentences, and those a person approves no longer count.
8. It removes no more unmarked words on design titles than the current version. Mark them first.

Doing better on design titles alone isn't enough, since the change was designed on them. Doing worse there is a
refusal: those cases are real mistakes that somebody reported.

**What follows from this:** with ten held-back titles, a correct fix for a word that isn't in any of them is a tie, so
it's refused. The owner may want another rule for pure additions. The result also says how likely it is that the
difference is luck; one or two words are always weak evidence.

## Choices worth knowing

- "Listed words removed" leaves out only story moments the owner approved. A word the judge kept wrongly is a miss.
- "No F-word or C-word missed" is checked for the whole groups in `targets.never_missed`, so the S-word counts too.
- An "ambiguous" word is one the owner ticked as a close call. Without ticks, that row stays "not measured".
- A word that falls inside a neighbour's cut counts as removed, whether that was right or wrong.
- An approved story moment that was removed anyway is not counted as a mistake: it may stay, it doesn't have to.
- On a hand-counted title, a removal that matches no counted word is an innocent word lost.
- Rows need complete answers to pass: every cut read, every cut rated. They can fail earlier.
- In a preview, "loses" means words that were removed and now stay. Without marks, nobody knows if that is better.
- Words added by ear, or found in a subtitle file (`--srt`), have rough times. For those a removal nearby counts, and
  nobody can check whether the cut is in the right place, only how many words it says it takes. Search saved
  transcripts where possible.
- Within the tolerances above, a remainder of a word can stay audible without being noticed here. The pipeline's
  self-check and the listeners are what catch that; this compares decisions, not sound.
- When a test title's file is replaced under the same name, its marks no longer fit and `compare` refuses the new file.
  Replay both versions from the test set's own transcripts instead: `replay --transcripts STATE_DIR/testset`.
- Constants with no config key: 5 M1 titles, 20 sincere or innocent uses a week, 1 second of slack when matching, the
  cut tolerances above, and for the reviewer at least 60 verdicts to qualify, 5 in each direction.

## The weekly reviewer

`reviewer.py` picks the sample, plants the mistakes, checks the answer and turns verdicts into cases. Planted
mistakes are design cases with an answer from a person, shown the wrong way round. Where there aren't enough, an
ordinary word is shown as if it had been removed; that has a certain answer but is easy to spot. Both directions must
be planted, at least `planted_missed_max` + 1 of each, or a reviewer that always says the same would pass. A week
where that isn't possible doesn't count: with too few verdicts in the test set, or when nothing was kept that week, so
that a planted "kept" word would stand out.

To qualify, the reviewer needs all five M1 titles finished, at least 60 of the owner's verdicts, 95% agreement, and
more than half right among both the words the owner removed and those the owner kept. `Batch.save` writes `payload.json` for the reviewer and `private/key.json`, which the reviewer's
user must not be able to read. The transcript of the clean track, for reading whole titles, is in `Store.load_heard`; no command uses it yet.

## Tests

`python3 -m unittest discover -s eval -t . -p 'test_*.py'`

- **For real:** the test set on disk, scoring, comparison, cache, command line, and the page over HTTP and in Chromium
  at desktop and phone widths (skipped without node and Playwright).
- **With stand-ins:** `decide` and the judge (`standins.py`), and all dialogue. No real run, subtitle or reviewer.
- **Not tested:** a real phone, Safari or Firefox, a tunnel or proxy in front of the page, a screen reader, how many
  hits the wide search gives on a real film with the real list, and whether planted mistakes fool a real reviewer.
