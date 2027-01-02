# Clean audio for Jellyfin: product spec

Status: draft for owner review, 30 December 2026, revised the same day after an
outside review. Nothing is built or deployed, except a related bug fix (section 7).
Based on an interview with the owner, a read-only survey of the library, and a
review of the Jellyfin 12.4 and client source code. Points marked **(proposed)**
were not discussed in the interview and need the owner's yes.

## 1. Outcome

Family members who ask for it watch films and series without strong swearing or
blasphemy. They do nothing: they open their own profile, press play, and the
words aren't there. Music and background sound carry on underneath, so most of
the time they don't notice that anything was removed.

Everyone else keeps the original sound, from the same library.

**What it promises:** it removes nearly every listed word, and it hides titles
that haven't been prepared yet.
**What it doesn't promise:** it is not a lock. The original track stays in the
audio menu for anyone who goes looking, and no detection catches every word.

## 2. Decisions

| Topic | Decision |
| --- | --- |
| Who gets it | Only people who asked. It follows their Jellyfin profile on every device |
| Shared TV | The open profile decides |
| Level at launch | One: **strong swearing + blasphemy** |
| Levels later | Swearing (Off, Strong, All) plus a separate blasphemy switch: five possible clean versions (section 5) |
| The sound | Only the voice is lifted out; music and effects continue. Surround stays surround **(proposed)** |
| Judging | By meaning, not just by word list. Claude reads the whole dialogue and decides each flagged word in context |
| Key story moments | A strong word may stay when the scene is about it: at most 2 per film and 1 per episode, never blasphemy (section 3) |
| When unsure | Remove it. A word getting through is worse than losing an innocent one |
| Subtitles | The word is dropped quietly, with no dash or asterisks |
| Subtitles in other languages | Left out for good when a title gets its clean track. English stays, forced and hearing-impaired ones too (decided 30 December 2026) |
| Titles not ready | Hidden from these viewers until ready |
| Very sweary titles | Cleaned and shown, with a warning in the description |
| Turning it on | They ask the owner, who sets it once per person |
| Files | Rewritten in place, with the clean track added next to the original. One copy of the video, never two |
| Finished downloads | Removed once the title's new file is verified and its torrent has stopped seeding (approved 30 December 2026) |
| Processing | The owner's Mac clears the existing library; the server handles new arrivals. **Proposed change:** measure the server first, in M1, and leave the Mac out if the server is fast enough (section 6) |
| Reporting | Jellyfin's **Report issue** button, handled by Kino, with a Telegram card for the owner |
| Improving | A closed feedback loop: every mistake becomes a test, and a new version goes live only if it beats the old one (section 8) |
| Weekly check | A separate Claude reviewer on the server samples new edits. The owner doesn't |
| Rollout | Owner tests first, then the backlog, then switch-on |
| Scenes (sex, nudity, violence) | Not at launch, but the design leaves room for skipping them |

## 3. What gets removed

| Group | Launch level | Notes |
| --- | --- | --- |
| F-word, S-word, C-word and variations | Removed | Includes compounds. Rare exception: key story moments |
| Slurs | Removed | Racial, homophobic and similar, including South African ones. Rare exception: key story moments |
| Crude sexual words | Removed when crude | Medical and innocent uses stay |
| "Jesus" or "Christ" as a curse | Removed | Clearly sincere uses stay: prayer, church, a character's name |
| "God damn" | Removed | The whole phrase, although "damn" alone stays |
| "Oh my God", "for God's sake", "I swear to God" | Removed | Likely the most frequent removal in modern series |
| Insults (bitch, bastard, asshole, prick, dick) | **Stays** | |
| Mild words (damn, hell, crap) | **Stays** | |
| British mild words (bloody, bugger, bollocks) | **Stays** | |
| Softened forms (jeez, gosh) | **Stays** | |

The full word list lives in the server's config, not in this public repo.

### Judging by meaning

The word list and speech recognition only *flag* words. Claude then reads the
title's full dialogue once, so it knows who is speaking and what is going on,
and makes two decisions for each flagged word.

**1. Does it go?**

| Group | How it's decided |
| --- | --- |
| F-word, S-word, C-word, slurs | Goes, unless it's a key story moment |
| Blasphemy | Goes as a curse or filler. Stays when sincere: a prayer, a sermon, a real plea to God |
| Crude sexual words | Goes when crude. Stays when the meaning is innocent, such as a cockerel |

If Claude isn't sure, the word goes.

**2. What is the best cut?** Claude picks the words to lift out so that the rest
still makes sense and sounds natural.

| Original | Crude cut | Better cut |
| --- | --- | --- |
| "What the [F-word] are you doing?" | "What the … are you doing?" | "What … are you doing?" |
| "[F-word] you, Tom." | "… you, Tom." | "… Tom." |
| "Jesus Christ, look at this." | "… Christ, look at this." | "… look at this." |

Subtitles use the same cut, so what people read always matches what they hear.

### Key story moments

Claude may leave a strong word in when the scene is about that word and makes no
sense without it. An example is a character being called a slur, in a scene
about what that does to them. The limits (approved 30 December 2026):

- Anger, humour, emphasis or realism is never a reason.
- At most 2 in a film and 1 in an episode. The software enforces this, not Claude.
- Blasphemy is never kept as a story moment, only when it's sincere.
- Every kept word is recorded with its reason and checked by the weekly
  reviewer. The owner can have any of them removed.

This is a deliberate exception to "a word getting through is worse", so the
people who asked need to know about it and agree (section 11).

**Not included:** crude or suggestive lines that contain no listed word.

## 4. The experience

### Someone with clean audio on

1. The owner switches it on. They get one message **(proposed)**:
   > Clean audio is on for your profile, on the TV and your phone. Strong
   > swearing and blasphemy are taken out of everything you play. Very rarely a
   > word stays in, because the scene is about it. New titles show up once
   > they're ready, usually by the next morning. If you hear something that got
   > through, open the title on your phone, tap Report issue and choose Audio.
2. They press play as usual. The clean track and clean subtitles are already
   selected.
3. Kino's shelves, Top 10 and Picked for You still work, and contain only
   titles they can play.
4. A title they requested appears later for them than for others.

### Everyone else

Little changes. On a title with a clean track, the audio and subtitle menus have
a second entry, and subtitles in other languages are gone. Very sweary titles
show a warning line. Jellyfin has one description per title, so
everyone sees that line. Wording **(proposed)**: "Clean version: heavily edited,
about 3 gaps a minute." The same words go in the clean track's name, inside the
file, because a metadata refresh can overwrite the description. The reconciler
puts the line back.

### The owner

- One command sets, changes or removes a person's level. Telling Kino in
  Telegram follows in M5.
- A Telegram card only when something needs a decision: a title that failed, a
  report that couldn't be fixed automatically, or a title that needs releasing
  by hand.
- No weekly checking. At most one "apply this improvement?" card a month
  (section 8).

## 5. How it works

```
New or changed video file
  1. Find     subtitles + speech recognition → flagged words with times
  2. Judge    Claude reads the dialogue → keep or remove, and the best cut
  3. Remove   separate voice from background around each cut, drop the voice
  4. Check    a different recogniser listens to the clean track; anything heard → step 3
  5. Add      write a separate new file: the original, minus subtitles in other languages, + clean audio and subtitles
  6. Verify   read it back from disk, compare every stream → rename into place
  7. Release  mark the title ready → it appears for these viewers
```

**The judge has no power beyond its answer.** Subtitle files come from strangers
on the internet, so Claude gets no tools in this step. It can only answer keep or
remove, with a cut and a reason, for words that were flagged. The software checks
the answer against the limits in section 3. If Claude can't be reached for 24
hours, every flagged word is removed, and the title is judged again later
**(proposed)**.

**One clean track inside each file.** Wholphin and Swiftfin ignore live mute
commands, and Jellyfin's skip markers have no "mute" option, so the sound has to
be prepared in advance. An embedded track still allows direct play, which
matters on the family's connection of about 13 Mbit/s. A separate audio file
does not: Jellyfin never direct-plays external audio, and Swiftfin hides it.

**The right track picks itself.** The clean track carries an unusual language
code (`mis`), and these viewers have `mis` as their preferred audio language,
with "play default audio track" off. Clean subtitles use the same trick.
Everyone else keeps the default track. From the source code, all our clients
should respect this; M0 proves it on real devices.

**Room for more levels.** Three codes in Jellyfin's settings page would fit
(`mis`, `mul`, `zxx`), but the full level design needs five versions. The
private-use codes `qaa` to `qae` cover all five. From the source code, Jellyfin's
server and Wholphin both match them exactly. They have one weakness: they can
only be set through Jellyfin's API, so saving the playback settings page in the
web app may wipe them. The reconciler below puts the setting back.

- **Launch** uses `mis`, because it survives that settings page.
- **M0 also tests `qaa`** on every client, so we know before the backlog run
  whether five versions are possible. If they aren't, the limit is three.
- **Only versions someone uses are made.** Each adds its own audio track to every
  title. Transcripts and word times are kept, so a new level doesn't need the
  listening step again.

**Titles with nothing to remove** get no extra audio or subtitles and are released
straight away. Files with several languages always get one, because the fallback could
otherwise be the wrong language.

### The clean track's format

| | Choice **(proposed)** |
| --- | --- |
| Channels | Same as the original: 5.1 stays 5.1, stereo stays stereo |
| Codec | AAC, which every client we use should play directly. M0 confirms it |
| Bitrate | 256–384 kbit/s for 5.1 and 128–192 kbit/s for stereo. M1 picks the lowest that sounds the same as the original |

**How the voice is removed is still open.** In 5.1 sound, most dialogue sits in
the centre channel. Editing only that channel may sound cleaner than separating
voices across the whole mix, and take far less work. About 140 of the 233 MKV
files have 5.1 sound or better; the MP4s weren't checked. M1 compares three
methods on the same scenes: muting the centre channel, voice separation on the
centre channel only, and voice separation on everything. Stereo files need
separation whichever wins.

### Hiding titles that aren't ready

These viewers can only see titles tagged `clean-ready`. The tag lives in
Jellyfin's database and says nothing about the file, so it can go stale. From the
12.4 source code:

| Event | Without protection |
| --- | --- |
| An upgrade with a different filename | Safe. Jellyfin treats it as a new title with no tag, so it's hidden |
| An upgrade or replacement with the **same filename** | **Unsafe.** Same title, same tag, original audio |
| "Replace all metadata" | Safe for `clean-ready`, which disappears. **Unsafe** for a blocking tag, which disappears too |
| A new episode in a ready series | **Unsafe.** Episodes inherit the series tag |

**Readiness comes from the file, not the tag.** The job keeps a record for each
title with a fingerprint of the exact file it finished. A title is ready only if
the file on disk still matches, and it either contains the clean track or was
recorded as having nothing to remove.

**A reconciler keeps the tags honest.** It compares every tag with the files
after each import and every few minutes, removes any `clean-ready` tag that isn't
justified, and re-applies these viewers' playback settings. If it stops running,
the server monitoring raises an alert.

**Imports close the gap before it opens.** The reconciler alone would still leave
a few minutes, so Sonarr and Radarr first call our script, through their "Import
Using Script" setting:

1. Before the file lands, remove `clean-ready` from the film, or from the whole
   series. Every finished episode carries its own tag, so those stay visible to
   Next Up.
2. The file lands and Jellyfin scans it. With no tag anywhere, it's hidden.
3. Put a blocking tag on the new episode, then give the series its tag back.
4. When the episode is finished, swap the blocking tag for `clean-ready`.

The reconciler leaves a series alone while its import is under way, so the two
don't undo each other's work.

The script needs care, because it runs for every import, not only for these
viewers. From the source code, Sonarr and Radarr expect it to move the file
itself unless it tells them to do it. And if it fails, that import fails for the
whole household. So it does nothing but change tags and hand the move back, and
M0 tests what happens when Jellyfin can't be reached.

For these viewers the series page disappears for a few minutes. That's the right
way to fail. A tag in an NFO file next to the episode is a useful second layer,
but not enough alone: Jellyfin saves a new file before it reads the NFO.

**Files copied in by hand** skip the script, so only the reconciler protects
those. M0 measures how long that gap is.

Two more consequences of the allowed-tag limit:

- **Shelves:** collections are hidden unless they carry the tag, so Kino and the
  Top 10 job must add it. Kino must also choose only ready titles for these
  viewers' Picked for You.
- **Other libraries:** the limit applies to everything a viewer can see. Family
  accounts have only Movies, Shows and Collections today. If one of them ever
  gets music or home videos, those need the tag too.

### Replacing a file safely

This is the one step that can't be undone, so the old file outlives the new one's
first day. Of the 368 files, 163 still have a copy in the downloads folder. For
the other 205, the library file is the only copy.

1. **Always a new file.** The job writes a temporary file on the same drive and
   renames it into place. It never writes into the existing file: where that
   file shares its storage with a seeding copy, both would be corrupted.
2. **Compare everything.** Video, every audio track, every subtitle, chapters,
   attachments such as fonts, track names, languages, and default and forced
   flags. Only two differences are allowed: the added clean audio and subtitles,
   and the subtitles in other languages that were left out.
3. **Read it back from the disk,** not from memory, before the rename.
4. **Keep the old file for at least 24 hours.** If there's no copy in the
   downloads folder, the job first links the original into a holding folder
   outside the library, so the title is never missing in between. After a day it
   reads the new file once more, and only then removes the finished torrent or
   the held original.
5. **Check the drive** before each title: the right disk, mounted, with no new
   errors. If it drops off, the whole run stops, the owner gets a card, and
   nothing continues until the drive has been checked. A half-written temporary
   file is thrown away.

**The drive has to stay quiet before the backlog.** It's a USB disk on the
laptop's Thunderbolt port, and the server's log shows two incidents:

| Date | What happened |
| --- | --- |
| 9 December | One drop, for about a second |
| 26 December, 00:58 to 01:04 | 25 drops in seven minutes, with failed writes. It was mounted again at 01:07, and the log shows no errors since |

On 27 December Marvin found the disk and its filesystem healthy. The likely cause
was the Thunderbolt controller saving power, which is now switched off
(`/etc/udev/rules.d/90-wd-thunderbolt-nopm.rules`). The backlog would rewrite up
to 750 GB, probably the heaviest load this drive has had. So M2 starts after two
weeks without a drop **(proposed)**, which is 10 January at the earliest. If it
does drop again, the next step is a cable with extra power, or the laptop's
normal USB port.

### Later: skipping scenes

**No second video is needed.** Skipping a scene takes only a start and end time,
a few bytes per scene. The app jumps from one to the other, for these viewers
only, and the file isn't touched. A second copy of the video would be needed
only to blur or black out part of the picture, which is out of scope.

Word times are stored per title as "start, end, category, source". Scene times
can use the same record and be published as Jellyfin skip markers, which our
apps already understand. Jellyfin has no "scene" marker type, so we'd borrow one
we don't use, such as Commercial, and set these viewers' apps to skip it. The
jump itself can be noticeable, especially if music is playing. Scene detection
is a separate project.

## 6. Fit with the current setup

Measured on 30 December 2026:

| | Films | Episodes |
| --- | --- | --- |
| Video files | 125 (405 GB) | 243 (341 GB) |
| English text subtitles | 103 | 242 |
| Image-only English subtitles | 20 | 1 |
| No English subtitles found | 2 | 0 |

- **Subtitles** exist for 345 of 368 files, which makes detection much stronger.
  For the other 23, Bazarr looks for text subtitles first. If none turn up, the
  title goes through on speech recognition alone.
- **Storage for the clean track: at most 55–80 GB, or 7–11%,** depending on the
  bitrate M1 picks. The library is about 470 hours of video in 750 GB. A player
  plays one audio track from start to end, so the clean track has to be full
  length, not just the changed seconds. But sound is small: 250–375 MB for an
  average film of 3.2 GB. Titles with nothing to remove need no track at all.
- **Avoiding a real doubling:** 163 library files (581 GB) currently share their
  storage with the downloads folder. Rewriting one leaves the old copy behind
  there, and finished torrents are stopped but never removed. So once a new file
  passes every check in section 5 and its torrent has stopped seeding (72 hours
  at most), the job removes the finished torrent and its old copy. Nothing is
  lost: the new file contains the same picture and original sound. Without this
  step, the backlog would use up to 581 GB of the 1.9 TB free, permanently. This
  covers only torrents whose title has been rewritten. Other downloads are left
  alone, and if verification fails, the old copy stays.
- **Server:** Intel i7-8565U (4 cores), 7 GB RAM with about 2.8 GB available, no
  graphics card. It heats up under full load, so jobs run at night, one at a
  time, at low priority, and pause while Jellyfin is converting a stream.
- **Time per film on the server** (estimate from other people's benchmarks): 10
  minutes to 4 hours for listening, depending on the model, plus about 10 seconds
  per removed word. For the whole library, listening alone would take between one
  week and four months of 7-hour nights. The second listen (step 4) comes on top.
  M1 replaces this range with a measurement.
- **17 episodes are AVI files,** which can't hold a language-tagged track. They
  become MKV files, and Jellyfin will treat those as new titles, so the job
  copies their watch history across.
- **Permissions:** Jellyfin keeps read-only access to media. The new job runs as
  its own user with write access to the two library folders only. It removes
  finished torrents through qBittorrent, never by deleting files itself.
- **Sonarr and Radarr:** an upgrade replaces the file and loses the clean track,
  so the title goes back to hidden until it's redone.
- **The Mac may not be needed (proposed change to an owner decision).** It's a
  work machine, and film audio is better kept off it. If M1 shows that the
  server can clear the library within about six weeks of nights **(proposed)**,
  the Mac isn't used. Otherwise it gets only extracted audio, never video, and
  only if that's acceptable at work.
- **What leaves the house:** each title's dialogue text goes to Claude. Kino
  already sends library details and viewing history the same way. Film audio
  never leaves.
- **Claude's cost** (estimate, Sonnet at $2 per million tokens in and $10 out):
  $15–30 once for the whole library, about 10 cents per new film, and up to
  about $1 a week for the reviewer. It uses the server's existing Claude access,
  with its own monthly spending limit.

**Existing tools.** None does the whole job. [Cens-arr](https://github.com/geoguy89/censarr)
(MIT) cross-checks speech recognition with subtitles and connects to Sonarr,
Radarr and Jellyfin. [moviefilter](https://github.com/RyanMichalak9808/moviefilter)
(MIT) removes only the voice and keeps surround sound. Both are small, recent
hobby projects. Plan: evaluate both in M1, reuse what holds up, and pin and
review anything that gets write access to the library.

## 7. Edge cases

| Situation | Behaviour |
| --- | --- |
| Processing fails | The original file is untouched and the title stays hidden. Card to the owner after the second failure |
| Someone is watching when the file is due to be swapped | Wait until playback ends |
| Viewer picks the original by accident | It shouldn't stick. "Remember audio selections" and the subtitle equivalent are turned off for these viewers. **Wholphin ignores that setting:** it keeps its own memory, and one switch applies to the whole series on that TV until someone picks the clean track again. M0 tests this |
| A requested title shows as available too early | No message goes to the family today, but the request screen says "available" as soon as the file is imported. Their welcome message explains the delay. If messages are ever added, they wait for release |
| The library drive drops off mid-run | The run stops and the owner is told. The old file is still there (section 5) |
| Dialogue mainly in another language | Stays hidden until the owner releases it **(proposed)** |
| Songs with swearing in the lyrics | Treated as speech, best effort. The singing drops out for that word **(proposed)** |
| Swearing visible on screen, or lip-readable | Out of scope |
| Downloads and casting | These may use the original track. Tested in M0; if so, it's a known limit we tell them about |
| Only image subtitles (21 titles) or none (2 titles) | Clean subtitles are made from the speech recognition transcript, so every title with something removed has them. They may contain mistakes. The original English subtitles stay in the menu, as on every title, and show the uncensored text if someone picks them |
| Subtitles in other languages | Streaming services put every language in one file: 73 of the 233 MKVs have 20 or more. They go when the file is rewritten anyway, never before, because an extra rewrite would store a seeding title twice. Titles with nothing to remove keep theirs. So does a title without English subtitles, and a track whose language isn't known stays. After the first day they can only come back with a new download |
| Subtitles burned into the picture | Can't be cleaned. The title stays hidden until the owner releases it **(proposed)** |
| A report says "please remove the swearing" | Must never delete the title. Until 30 December, a report of type **Other** containing "remove" or "delete" could delete it after 24 hours. Now only a message that says nothing else, such as "please delete this", runs on a timer. Anything longer waits for the owner. **Fixed and deployed on 30 December** |

## 8. Getting better over time

The system learns from its mistakes in three loops. The details are
**(proposed)**.

| Loop | When | What happens | Who decides |
| --- | --- | --- | --- |
| **Self-check** | Every title, before release | A different recogniser listens to the clean track, and anything it still hears is redone | Automatic |
| **Report** | The night after a report | Fixes that title, then searches every saved transcript for the same mistake. Other titles are fixed only where the subtitles or a second listen agree, so learning that "duck" was once a misheard swear word doesn't cut every duck. Replies on the report when done | Automatic if it removes more; the owner if it removes less |
| **Tuning** | Monthly, once there are at least 20 new mistakes to learn from | Builds a new version from what it learned, and tests it against the current one | The owner taps Apply or Skip |

```
reports, weekly review, disagreements
        → verdict → permanent test case
        → new version → must beat the current one on all test cases
        → preview: which titles would change → owner taps Apply
        → affected titles redone at night → back to the start
```

### Where it learns from

- **Reports.** Nobody has to note a time. The system looks at the last few
  minutes that person watched. M0 checks that Jellyfin's data allows this.
- **The weekly reviewer** (next section).
- **Disagreements** between the subtitles and the speech recognition, or between
  the first and second listen.

**Not used: who switches to the original.** With two or three viewers, removing
the name wouldn't make it anonymous. It would mean watching people who opted in
for reasons of conscience, in exchange for a weak hint.

**What the self-check can't do.** If it used the same recogniser as the first
pass, it would catch only leftover sound, never a word that recogniser can't
hear. A different one catches some of those, but not all. So the 99% target is
measured against swearing counted by hand, never against the system's own checks.

### The weekly reviewer

Every Sunday a separate Claude agent on the server reviews that week's new
titles. It runs like Kino does: Sonnet, its own unprivileged user, read-only
tools, and a single write tool for recording verdicts.

| It checks | How much |
| --- | --- |
| **Were the cuts right?** Meaning, best cut, and whether the sentence still works | About 100 edits: half random, half the least certain |
| **Did anything get through?** Reads what is still heard on the clean track | 5 whole titles |
| **Were the kept words justified?** | Every key story moment, and a sample of sincere uses |
| **Does it sound right?** Length of the gap, jumps in volume, leftover voice, damaged words next to the cut | Measured by software on every edit |

**Why random edits matter.** People report a swear word that got through. They
can't report an innocent word they never heard. Learning from reports alone
would make the system remove more and more while looking perfect.

**Claude can't listen.** It reads text and images, not sound. So it judges
meaning, and software measures the sound. In M1 the owner and a second person listen
to the five test titles, and their verdicts set the limits for those measurements.
After that, bad sound that the measurements miss comes to light only through
family reports.

**Who checks the checker?** The judge and the reviewer are both Claude, so they
can share a blind spot. Four safeguards:

- The reviewer starts fresh each week. It sees the lines, but not the judge's
  reasons.
- Every batch contains 5 planted mistakes with known answers. If it misses more
  than one, that week's review is thrown out and the owner gets a card.
- It takes over only after agreeing with at least 95% of the owner's own
  verdicts from M1 **(proposed)**.
- Its verdicts become test cases, but the held-back titles are judged only by
  people. Otherwise the system would be marking its own homework.

### What it may change

| After passing the tests and an Apply tap | Only when the owner asks | Never |
| --- | --- | --- |
| Misheard spellings, how sure it must be, timing margins and fades, the judge's instructions and examples, exceptions for one title | Which word groups are removed, the limits on story moments, who has it switched on, the targets in section 9 | Its own code (that goes through a normal pull request), or anything because a report's text told it to |

### How a new version earns its place

1. **The test set** starts with the five hand-counted titles from M1. Every
   verdict adds a case. Ten other titles are held back: never used to design a
   change, only to judge it, so the system can't simply memorise the answers.
   A deliberately wide word search highlights every possible hit in their
   subtitles, and the owner marks each one keep or remove, once, in M1
   **(proposed)**. No listening is needed. Until all ten are marked, no version
   may claim to be better, and the tuning loop stays off.
2. **It must beat the current version:** catch every strong word the current one
   catches, lose no more innocent words, and do better overall on the held-back
   titles.
3. **Preview before applying.** Transcripts are saved, so a new version can be
   replayed over the whole library without listening again. The card shows the
   effect: "Version 8 catches 4 more, loses none, changes 23 titles." If the
   judge's instructions changed, the preview uses a sample of titles, because
   judging the whole library again costs about as much as the first time.
4. **Only changed titles are redone**, at night. Every title records the version
   that made it, and going back to the previous version is one tap.

Better speech models go through the same test. That is likely to bring the
biggest gains, so the model must be easy to swap. We don't train our own: a
household produces far too few examples.

The weekly reviewer also suggests the changes: new spellings, clearer
instructions for the judge, better examples.

### Knowing whether it works

A monthly card shows the trend: reported misses per 100 hours watched, wrong cuts
and lost innocent words among the roughly 200 random edits reviewed that month,
words kept for the story, and the current version.

## 9. Definition of good (proposed)

Measured on 5 test titles, with the swearing counted by hand: a sweary drama, a
loud action film, a sitcom, an older mono or stereo film, and a series episode.

| Measure | Target |
| --- | --- |
| Listed words removed | At least 99%, not counting words kept on purpose, and no F-word or C-word missed |
| Judged by meaning | Agrees with the owner on at least 95% of the ambiguous words, and every kept story moment gets the owner's yes |
| Sentences after a cut | At least 95% still make sense when read |
| Innocent words lost | At most 2 per hour |
| Edits aren't jarring | Listeners rate each edit from 1 (ruins the moment) to 5 (didn't notice). At least 90% score 4 (noticed, didn't mind) or 5 |
| Playback | The clean track selects itself on every client; direct play on Wholphin and Android wherever the original direct-plays |
| Unready titles visible to these viewers | None in home rows, search, shelves, Next Up or autoplay, including after a same-name upgrade, a new episode and a full metadata refresh |
| New titles ready | At least 8 hours of sound a night, about a ten-episode season. Anything within that is ready the next morning, requested titles first. The rest follows on later nights |
| Everything in the original file | Unchanged after the rewrite: every stream, chapter, attachment and flag, except the subtitles in other languages |

A title counts as **very sweary** above one removal per minute on average
**(proposed)**, to be tuned during the test.

## 10. Milestones

| | Scope | Done when |
| --- | --- | --- |
| **Before M0** | Deploy the delete-request fix | **Done 30 December.** A report that mentions swearing no longer starts a delete timer |
| **M0: prove the playback** | One film and one series with hand-made clean tracks, on a test profile. No detection yet | Track selection, subtitles, hiding, next episode, downloads and casting are tested on Wholphin, Android, web and iPhone, a first version of the import script and reconciler survives a new episode, a same-name upgrade and a metadata refresh, `qaa` is tested next to `mis`, and a report can be matched to what the person was watching |
| **M1: prove the sound** | The five test titles, processed on the server. Includes comparing the three removal methods, choosing codec and bitrate, measuring speed, judging by meaning, the test set, version numbers and saved transcripts. The owner's verdicts also qualify the weekly reviewer | Section 9 targets met, the owner and the second listener are happy with how it sounds, and the Mac question is answered |
| **M2: backlog** | Starts only after two weeks without a drive drop (section 5). The library is processed, by the server or with the Mac's help. The server rewrites the files | Every title is ready, or on the owner's list |
| **M3: new arrivals and switch-on** | Nightly server job, the import script and reconciler, the report loop, the weekly reviewer, failure cards, Kino's shelf changes, monitoring | A week of new titles handled without help, then on for the people who asked |
| **M4: tuning loop** | Monthly versions, replay preview, Apply or Skip card, rollback | One new version has beaten the old one, been applied, and been rolled back once as a drill |
| **M5: later** | "All swearing" level, self-service page, setting levels through Kino, scene skipping | Only if someone asks |

M0 comes first because it's the cheapest way to find out that the design doesn't
work. If automatic track selection fails on Wholphin, the fallback is a separate
clean library, which costs up to about 750 GB and Kino's shelves for these
viewers.

**Undo:** clearing a person's setting restores the original for them at once.
The added tracks do no harm if they stay, and can be stripped without touching
the original audio.

## 11. Open questions

1. **Have the people who asked seen section 3?** The list is the owner's view of
   what they want. Insults such as "bitch" and "bastard" staying in is the most
   likely surprise. Ask before M2, because changing the list later means
   reprocessing titles.
2. **Is one level enough?** They asked for variable levels, and launch has one.
   If someone wants mild words gone too, it's cheaper to add that level before
   the backlog run than after.
3. **Do they accept key story moments?** They asked for strong words to be gone,
   and this lets a rare one stay. If anyone objects, switch it off for everyone:
   there is only one clean track.
4. **May M1 decide whether the Mac is used?** The owner chose the Mac for the
   existing library. The proposal is to measure the server first.
5. **Will the owner mark ten more titles in M1?** That's a one-off reading job.
   Without it, the system can't prove that a new version is better.
6. **Are the other proposed targets and defaults right** (sections 4 to 9)?
