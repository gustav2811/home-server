"""Cards for Marvin and the curator (root side; the gateway renders and sends them).

Cards are Block Kit-style dicts (header, section, markdown, context, actions), one format for every
sender; the Telegram gateway turns them into HTML text plus inline buttons. Each builder returns
(fallback_text, blocks); the fallback text is what ntfy gets when the chat is down. Dynamic text goes
into mrkdwn or plain_text objects only; the gateway HTML-escapes all of it before sending, so log
text can never become markup or a link. Button values carry only validated IDs.
"""
import time

NAME = "Marvin"
OUTCOME = {
    "RESOLVED": ("✅", "Fixed"),
    "NO-ACTION-NEEDED": ("👀", "All good"),
    "UNRESOLVED": ("⚠️", "Needs you"),
    "NO-REPORT": ("⚠️", "Needs a look"),
    "FAILED": ("🛑", "Something broke"),
}


def plain(text: str, limit: int = 150) -> dict:
    return {"type": "plain_text", "text": (text or " ")[:limit], "emoji": True}


def md(text: str, limit: int = 2900) -> dict:
    return {"type": "mrkdwn", "text": (text or " ")[:limit]}


def button(text: str, action_id: str, value: str | None = None, style: str | None = None, url: str | None = None,
           confirm: dict | None = None, web_app: str | None = None) -> dict:
    b = {"type": "button", "text": plain(text, 75), "action_id": action_id}
    if web_app:
        b["web_app"] = web_app
    if confirm:
        b["confirm"] = confirm
    if value:
        b["value"] = value
    if style:
        b["style"] = style
    if url:
        b["url"] = url
    return b


def context(*parts: str) -> dict:
    return {"type": "context", "elements": [md(" · ".join(p for p in parts if p), 2900)]}


def clock(ts: float | None = None) -> str:
    return time.strftime("%H:%M", time.localtime(ts or time.time()))


def code(text: str) -> str:
    return "```" + (text or "").replace("```", "ˋˋˋ")[:2800] + "```"


def report_card(outcome: str, label: str, summary: str, owner_action: str | None, nid: str | None,
                mode: str, running: bool = False, steps: list | None = None) -> tuple[str, list]:
    emoji, words = OUTCOME.get(outcome, ("ℹ️", outcome.title()))
    title = f"{emoji} {words}: {label}"
    blocks = [{"type": "header", "text": plain(title)}, {"type": "section", "text": md(summary or "(no summary)")}]
    if owner_action and owner_action.strip().lower() not in ("none", "see log", "none.", ""):
        blocks.append({"type": "section", "text": md(f"*What I need from you:* {owner_action}")})
    if steps:
        blocks.append({"type": "context", "elements": [md(did_line(steps), 2900)]})
    blocks.append(context(f"#{nid}" if nid else "", clock(), mode, "swipe to reply to ask me about it"))
    actions = [button("Details", "details", nid)] if nid else []
    if running:
        actions.append(button("Stop", "stop", None, "danger"))
    if nid:
        actions += [button("Snooze 1h", "snooze", "1h"), *feedback_buttons(nid)]
    if actions:
        blocks.append({"type": "actions", "elements": actions})
    return f"{title}: {(summary or '')[:140]}", blocks


def weekly_card(text: str, nid: str | None) -> tuple[str, list]:
    title = "🗓️ Weekly check: all quiet"
    return f"{title}. {text}", [{"type": "header", "text": plain(title)}, {"type": "section", "text": md(text)},
                                context(f"#{nid}" if nid else "", clock(), "weekly review")]


def root_request_card(command: str, why: str, url: str, expires: float, nid: str | None, telegram: bool = False) -> tuple[str, list]:
    """telegram: Face ID in Telegram is enrolled, so Approve opens the Mini App and stays in Telegram."""
    task = command[len("TASK: "):] if command.startswith("TASK: ") else None
    title = "🔐 Root for a task?" if task else "🔐 May I use root?"
    body = [{"type": "section", "text": md(task)}] if task else [
        {"type": "section", "text": md(f"*Why:* {why or 'No reason given.'}")},
        {"type": "section", "text": md(code(command))}]
    blocks = [
        {"type": "header", "text": plain(title)},
        *body,
        {"type": "actions", "elements": (
            [button("Approve with Face ID", "approve_tg", None, "primary", web_app=url.replace("/approve/", "/tg/approve/", 1)),
             button("Deny", "deny", nid or "none", "danger"), button("Passkey in Safari", "approve_link", None, None, url)]
            if telegram else
            [button("Approve with Face ID", "approve_link", None, "primary", url), button("Deny", "deny", nid or "none", "danger")])},
        context(f"#{nid}" if nid else "", f"expires {clock(expires)}", "no Tailscale? reply `approve 123456` with your code",
                "root lasts for this task, at most 30 minutes; you see every command" if task else
                "root lasts for this run only, at most 30 minutes"),
    ]
    return f"{title} {why or command}"[:200], blocks


def exec_card(command: str, rc: int | None = None) -> tuple[str, list]:
    state = "running…" if rc is None else ("done ✓" if rc == 0 else f"exit {rc}")
    text = f"🔐 root {state}: {command[:200]}"
    actions = [] if rc is not None else [{"type": "actions", "elements": [button("Revoke root", "revoke", None, "danger")]}]
    return text, [{"type": "section", "text": md(f"🔐 *root* {state}\n{code(command)}")}, *actions]


def feedback_buttons(nid: str) -> list[dict]:
    # each button gets its own action_id, so a tap always maps to exactly one command
    return [button("👍", "feedback_up", f"up:{nid}"), button("👎", "feedback_down", f"down:{nid}")]


def reply_blocks(text: str, nid: str | None, steps: list | None = None) -> tuple[str, list]:
    body = (text or "(no reply)")[:11000]
    blocks = [{"type": "markdown", "text": body}]
    if steps:
        blocks.append({"type": "context", "elements": [md(did_line(steps), 2900)]})
    blocks.append(context(f"#{nid}" if nid else "", clock(), f"{NAME}"))
    if nid:
        blocks.append({"type": "actions", "elements": feedback_buttons(nid)})
    return body[:200], blocks


def digest_card(greeting: str, fixed: list[str], held: list[str], needs: list[str], pending: str | None,
                still_open: list[str] | None = None, to_review: int = 0) -> tuple[str, list]:
    """Morning (or end-of-snooze) summary in Marvin's voice. Callers skip it when all lists are empty."""
    blocks = [{"type": "header", "text": plain(greeting)}]
    if needs or pending:
        lines = [f"• {n}" for n in needs[:8]] + ([f"• Root request waiting: `{pending[:120]}`"] if pending else [])
        blocks.append({"type": "section", "text": md("*Flagged for you*\n" + "\n".join(lines))})
    if still_open:
        blocks.append({"type": "section", "text": md("*Still open*\n" + "\n".join(f"• {o}" for o in still_open[:8]))})
    if to_review:
        blocks.append({"type": "section", "text": md(f"*{to_review} house note(s) to review* on my dashboard (/home).")})
    if fixed:
        blocks.append({"type": "section", "text": md("*Sorted while you were away*\n" + "\n".join(f"• {f}" for f in fixed[:10]))})
    if held:
        blocks.append({"type": "section", "text": md("*Other updates I held back*\n" + "\n".join(f"• {h}" for h in held[:10]))})
    blocks.append(context(clock(), "reply here if you want the details of anything"))
    summary = (f"{len(needs)} need you, " if needs else "") + f"{len(fixed)} sorted, {len(held)} other updates"
    return f"{greeting} {summary}", blocks


def status_blocks(lines: list[str]) -> tuple[str, list]:
    head, rest = (lines[0] if lines else "status unknown"), lines[1:]
    return "🏠 " + " · ".join(lines)[:200], [
        {"type": "header", "text": plain("🏠 House status")},
        {"type": "section", "text": md(f"*{head}*")},
        {"type": "section", "fields": [md(line, 1900) for line in rest[:10]]} if rest else {"type": "divider"},
        context(clock(), "send `help` for what I can do"),
    ]


def home_view(status_lines: list[str], pending: dict | None, recent: list[tuple[str, str]], notes: list[str],
              paused: bool, attention: str = "", snoozed: bool = False, incidents: list[str] | None = None,
              house: list[dict] | None = None, proposals: list[dict] | None = None) -> dict:
    blocks = [{"type": "header", "text": plain(f"🏠 {NAME}, your house steward")},
              {"type": "section", "text": md("I keep an eye on the Lenovo, fix what I'm allowed to, and ask before anything big. "
                                              "Message me in this chat any time.")},
              {"type": "divider"},
              {"type": "section", "text": md("*Right now*\n" + "\n".join(f"• {line}" for line in status_lines[:8]))}]
    if pending:
        blocks += [{"type": "section", "text": md(f"*Waiting for you:* root for\n{code(pending['command'])}")},
                   {"type": "actions", "elements": [button("Approve with Face ID", "approve_link", None, "primary", pending["url"]),
                                                    button("Deny", "deny", "none", "danger")]}]
    if incidents:
        blocks.append({"type": "section", "text": md("*Still open*\n" + "\n".join(f"• {i}" for i in incidents[:8]))})
    for row in (proposals or [])[:5]:
        blocks += [{"type": "section", "text": md(f"*To review:* {note_line(row)}")}, note_buttons(row["id"])]
    if attention:
        blocks += [{"type": "section", "text": md(f"*Interruptions*\n{attention}")},
                   {"type": "actions", "elements": ([button("Unsnooze", "unsnooze", None)] if snoozed else
                                                    [button("Snooze 1h", "snooze", "1h"), button("Snooze until morning", "snooze_morning", "morning")])}]
    blocks += [{"type": "divider"},
               {"type": "section", "text": md("*Recently*\n" + ("\n".join(f"• {t} ({c})" for c, t in recent[-6:][::-1]) or "• nothing yet"))},
               {"type": "section", "text": md("*Your preferences I keep*\n" + ("\n".join(f"{i}. {n}" for i, n in enumerate(notes, 1)) or "none yet"))},
               {"type": "section", "text": md("*What I know about the house*\n" + ("\n".join(f"#{h['id']} {h['text']}" for h in (house or [])[:15]) or "nothing kept yet"))},
               {"type": "divider"},
               {"type": "actions", "elements": [
                   button("Refresh", "home", None),
                   button("Resume alerts" if paused else "Pause alerts", "resume" if paused else "pause", None, None if paused else "danger"),
                   button("Revoke root", "revoke", None)]},
               context(f"updated {clock()}", "pause stops automatic runs; revoke ends any root access")]
    return {"type": "home", "blocks": blocks[:100]}


# ---------- live progress (phase B) ----------

MARK = {"run": "⏳", "ok": "✅", "fail": "❌"}


def took(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 60}m {s % 60:02d}s" if s >= 60 else f"{s}s"


def did_line(steps: list[dict], limit: int = 8) -> str:
    """Compact activity line for the final card: what Marvin actually did."""
    if not steps:
        return ""
    shown = [f"{MARK.get(s.get('state'), '•')} {s.get('label', '')}" for s in steps[:limit]]
    more = f" +{len(steps) - limit} more" if len(steps) > limit else ""
    return "What I did: " + " · ".join(shown) + more


def progress_card(title: str, steps: list[dict], elapsed: float, state: str = "working") -> tuple[str, list]:
    lines = [f"{MARK.get(s.get('state'), '•')} {s.get('label', '')}" for s in steps[-12:]]
    if len(steps) > 12:
        lines.insert(0, f"… {len(steps) - 12} earlier steps")
    status = {"working": "working on it", "waiting": "⏸ waiting for your approval (see below)",
              "done": "done, result below"}.get(state, state)
    blocks = [{"type": "section", "text": md(f"*{title}*")}]
    if lines:
        blocks.append({"type": "context", "elements": [md("\n".join(lines), 2900)]})
    blocks.append(context(status, took(elapsed)))
    return title, blocks


# ---------- memory (phase D) ----------

def note_buttons(note_id: int) -> dict:
    # the note number is part of each action_id, so several notes can sit on one Home view
    return {"type": "actions", "elements": [button("Forget", f"forget_note_{note_id}", str(note_id))]}


def note_line(row: dict) -> str:
    about = f"*{row['subject']}:* " if row.get("subject") and row.get("subject") != "the house" else ""
    return f"{about}{row.get('text')}" + (f"  _(how I know: {row.get('basis')})_" if row.get("basis") else "")


def note_proposal_card(row: dict) -> tuple[str, list]:
    """A fact Marvin just verified and kept. No approval needed; Forget drops it."""
    title = "📝 Noted"
    return f"{title}: {row.get('text', '')}"[:200], [
        {"type": "section", "text": md(f"*{title}*\n{note_line(row)}")},
        note_buttons(row["id"]),
        context(f"fact #{row['id']}", "kept for 90 days unless I see it again; /memory lists everything I keep"),
    ]


def marvin_memory_card(rows: list[dict], total: int) -> tuple[str, list]:
    """/memory in Marvin's chat: your preferences and his verified facts, each with Forget (no AI)."""
    if not rows:
        return "I don't keep any notes yet.", [{"type": "section", "text": md("🧠 I don't keep any notes yet.")}]
    blocks = [{"type": "header", "text": plain("🧠 What I remember")}]
    for r in rows:
        mine = r["source"] == "agent"
        about = f"*{r['name']}:* " if r.get("name") and r["name"] != "the house" else ""
        line = ("👀 " if mine else "📌 ") + about + r["text"] + (f"\n_{r['evidence']}_" if mine and r.get("evidence") else "")
        blocks.append({"type": "section", "text": md(line), "accessory": button("Forget", f"forget_note_{r['id']}", str(r["id"]))})
    blocks.append(context("📌 you told me · 👀 I verified (fades after 90 days unless I see it again)",
                          f"and {total - len(rows)} more" if total > len(rows) else ""))
    return f"🧠 {total} thing(s) I remember", blocks[:50]


# ---------- the curator ----------

def mediux_link(set_kind: str | None, set_id: int | None) -> str:
    # plain text: the gateway escapes mrkdwn, so a <url|label> link would show literally
    return f"MediUX set {int(set_id or 0)}"


def curator_clear_out_card(pid: int, c: dict) -> tuple[str, list]:
    title = f"🧹 Clear out {c['title']}?"
    facts = [f"*{c.get('size_gb', '?')} GB*", "ended" if c.get("ended") else "still running",
             f"idle {c['idle_days']} days" if c.get("idle_days") is not None else "never watched",
             f"{c.get('watchers', 0)} viewer(s) ever"]
    confirm = {"title": plain("Delete for good?"), "confirm": plain("Delete"), "deny": plain("Cancel"), "style": "danger",
               "text": md(f"This permanently deletes *{c['title']}* from the disk and tells Sonarr not to fetch it again.")}
    return f"{title} {c.get('reason', '')}"[:200], [
        {"type": "section", "text": md(f"*{title}*\n{c.get('reason') or ''}")},
        context(*facts),
        {"type": "actions", "elements": [button("Delete files", f"cur_delete_{pid}", str(pid), "danger", confirm=confirm),
                                         button("Keep", f"cur_keep_{pid}", str(pid))]},
        context(f"suggestion #{pid}", "the curator never deletes without your tap"),
    ]


def curator_request_card(pid: int, r: dict) -> tuple[str, list]:
    title = f"🎟️ Popular now: {r['title']} ({r.get('year', '')})"
    rating = f"TMDB {r['rating']:.1f} from {r.get('votes', 0)} votes" if isinstance(r.get("rating"), (int, float)) else ""
    return f"{title}: {r.get('pitch', '')}"[:200], [
        {"type": "section", "text": md(f"*{title}*\n{r.get('pitch') or ''}")},
        context(rating, "trending this week, not on our shelves"),
        {"type": "actions", "elements": [button("Request", f"cur_request_{pid}", str(pid), "primary"),
                                         button("Skip", f"cur_skip_{pid}", str(pid))]},
    ]


def curator_decided_card(title: str, status: str, note: str) -> tuple[str, list]:
    emoji = {"deleted": "🗑️", "kept": "📼", "requested": "🎟️", "skipped": "➖", "withdrawn": "↩️", "expired": "⌛"}.get(status, "✔️")
    return f"{emoji} {note}"[:200], [{"type": "section", "text": md(f"{emoji} {note}")}, context(clock(), "curator")]


def curator_programme_card(note: str, changes: list[str], art: list[dict], overridden: list[str], playlists: int,
                           learned: list[dict] | None = None) -> tuple[str, list]:
    title = "🎬 Tonight's programme"
    blocks = [{"type": "header", "text": plain(title)}, {"type": "section", "text": md(note or "The shelves are set.")}]
    if changes:
        blocks.append({"type": "section", "text": md("*Front of house*\n" + "\n".join(f"• {c}" for c in changes[:10]))})
    for row in art[:10]:  # one Revert per cover: the quickest way to tell the curator "not that"
        blocks.append({"type": "section", "text": md(f"🖼️ *{row['title']}*: {mediux_link(row.get('set_kind'), row.get('set_id'))} "
                                                       f"by {row.get('creator')}. {row.get('why') or ''}"),
                       "accessory": button("Revert", f"cur_revert_{row['id']}", str(row["id"]))})
    if overridden:
        blocks.append({"type": "section", "text": md("*You changed* " + ", ".join(overridden[:8]) + ". Noted; I'll learn from it.")})
    for row in (learned or [])[:8]:  # what Kino concluded tonight: the owner sees every new belief and can drop it
        blocks.append({"type": "section", "text": md(f"🧠 *Learned about {row.get('name') or 'the house'}:* {row['text']}"),
                       "accessory": button("Forget", f"cur_forget_{row['id']}", str(row["id"]))})
    blocks.append(context(f"{playlists} Picked for You playlist(s) refreshed" if playlists else "",
                          clock(), "reply here to ask for changes"))
    return f"{title}: {(note or '')[:150]}", blocks[:50]


STAGE = {
    "pending": ("🙋", "Waiting for your OK."),
    "approved": ("⏳", "Approved. {arr} is fetching it."),
    "partial": ("📺", "Part of it is in Jellyfin; the rest is on its way."),
    "available": ("✅", "In Jellyfin now."),
    "declined": ("🚫", "Declined."),
    "failed": ("⚠️", "Seerr couldn't hand it to {arr}. Have a look in Seerr."),
}


def seerr_request_card(info: dict, stage: str, pid: int | None = None) -> tuple[str, list]:
    """A household request from Seerr. Approve / Decline only while it waits for the owner (pid = its proposal)."""
    series = info.get("kind") == "tv"
    what = info.get("title") or "something"
    if info.get("year"):
        what += f" ({info['year']})"
    emoji, words = STAGE.get(stage, ("🎟️", stage.title()))
    words = words.format(arr="Sonarr" if series else "Radarr")
    seasons = info.get("seasons") or []
    title = f"{emoji} {info.get('by') or 'Someone'} asked for {what}"
    blocks = [{"type": "section", "text": md(f"*{title}*\n{words}")},
              context("series" if series else "film",
                      ("season " if len(seasons) == 1 else "seasons ") + ", ".join(str(n) for n in seasons[:12]) if seasons else "",
                      "4K" if info.get("is4k") else "", f"Seerr request {int(info.get('id') or 0)}")]
    if stage == "pending" and pid:
        blocks.append({"type": "actions", "elements": [button("Approve", f"cur_approve_{pid}", str(pid), "primary"),
                                                       button("Decline", f"cur_decline_{pid}", str(pid))]})
    return f"{title}. {words}"[:200], blocks


def seerr_delete_card(info: dict, pid: int, due: float | None, why: str = "") -> tuple[str, list]:
    """A household delete request (a Seerr issue saying "delete"). With a due time it goes ahead unless the owner keeps it."""
    series = info.get("kind") == "tv"
    what = info.get("title") or "something"
    if info.get("year"):
        what += f" ({info['year']})"
    title = f"🗑️ {info.get('by') or 'Someone'} asked to delete {what}"
    if due:
        when = time.strftime("%a %H:%M", time.localtime(due))
        words = f"It goes {when} unless you tap Keep."
    else:
        words = f"{why} Delete or keep?".strip()
    confirm = {"title": plain("Delete now?"), "confirm": plain("Delete"), "deny": plain("Cancel"), "style": "danger",
               "text": md(f"Seerr removes *{what}*{' (every season)' if series else ''} and its files. It can be requested again.")}
    return f"{title}. {words}"[:200], [
        {"type": "section", "text": md(f"*{title}*\n{words}")},
        context("the whole series" if series else "film", f"Seerr issue {int(info.get('issue') or 0)}"),
        {"type": "actions", "elements": [button("Keep", f"cur_keep_{pid}", str(pid), "primary"),
                                         button("Delete now" if due else "Delete", f"cur_delete_{pid}", str(pid), "danger", confirm=confirm)]},
    ]


# ---------- Kino's chat ----------

KINO = "Kino"


def jellyfin_link(base: str | None, item_id: str) -> str | None:
    """Open a title in Jellyfin's web app (on a phone, the browser or the installed app takes it). https only."""
    if not base or not str(base).startswith("https://"):
        return None
    return f"{str(base).rstrip('/')}/web/#/details?id={item_id}"


def runtime(ticks) -> str:
    minutes = int((ticks or 0) / 600_000_000)
    return f"{minutes // 60}h {minutes % 60:02d}m" if minutes >= 60 else (f"{minutes}m" if minutes else "")


def kino_reply_blocks(text: str) -> list:
    """Kino's answer: its own words (Markdown), nothing else."""
    return [{"type": "markdown", "text": (text or "…")[:3800]}]


def kino_pick_card(item: dict, why: str, base: str | None) -> tuple[str, list]:
    title = item.get("Name") or "?"
    year = item.get("ProductionYear")
    head = f"🍿 *{title}*" + (f" ({year})" if year else "")
    rating = item.get("CommunityRating")
    facts = ["series" if item.get("Type") == "Series" else runtime(item.get("RunTimeTicks")),
             ", ".join((item.get("Genres") or [])[:3]), f"★ {rating:.1f}" if isinstance(rating, (int, float)) else ""]
    blocks = [{"type": "section", "text": md(f"{head}\n{why}")}, context(*facts)]
    url = jellyfin_link(base, item.get("Id", ""))
    if url:
        blocks.append({"type": "actions", "elements": [button("▶️ Open in Jellyfin", "open", url=url)]})
    return f"🍿 {title}: {why}"[:200], blocks


def ago(ts: float | None, now: float | None = None) -> str:
    if not ts:
        return ""
    s = (now or time.time()) - ts
    if s < 3600:
        return f"{max(1, int(s // 60))} min ago"
    if s < 86400:
        return f"{int(s // 3600)} h ago"
    days = int(s // 86400)
    return "yesterday" if days == 1 else f"{days} days ago"


def kino_requests_card(rows: list[tuple[dict, str, float]], now: float | None = None) -> tuple[str, list]:
    """/requests: (info, stage, created) newest first."""
    if not rows:
        return "No requests yet.", [{"type": "section", "text": md("🎟️ *Requests*\nNobody has asked for anything yet.")}]
    lines = []
    for info, stage, created in rows:
        emoji = STAGE.get(stage, ("🎟️", ""))[0]
        what = info.get("title") or "?"
        if info.get("year"):
            what += f" ({info['year']})"
        word = {"pending": "waiting for you", "approved": "on its way", "partial": "partly in", "available": "in Jellyfin",
                "declined": "declined", "failed": "failed"}.get(stage, stage)
        lines.append(f"{emoji} *{what}*: {word} · {info.get('by') or '?'}, {ago(created, now)}")
    waiting = sum(1 for _, st, _ in rows if st == "pending")
    blocks = [{"type": "section", "text": md("🎟️ *Latest requests*\n" + "\n".join(lines))},
              context(f"{waiting} waiting for you" if waiting else "nothing waiting for you", "newest first")]
    return f"🎟️ Latest requests ({len(rows)})", blocks


def kino_new_card(rows: list[dict], total: int, days: int, base: str | None) -> tuple[str, list]:
    """/new: what arrived lately, newest first; the first few get an Open button."""
    if not rows:
        return f"Nothing new in the last {days} days.", [{"type": "section", "text": md(f"🆕 Nothing new in the last {days} days.")}]
    lines = []
    for r in rows:
        kind = "series" if r.get("type") == "Series" else "film"
        who = f" · asked by {r['asked_by']}" if r.get("asked_by") else ""
        lines.append(f"• *{r.get('title')}* ({kind}, {time.strftime('%d %b', time.strptime(r['added'], '%Y-%m-%d')) if r.get('added') else '?'}){who}")
    blocks = [{"type": "section", "text": md(f"🆕 *New in the last {days} days*\n" + "\n".join(lines))}]
    links = [button(f"▶️ {r.get('title')}"[:40], f"open_{i}", url=jellyfin_link(base, r["id"])) for i, r in enumerate(rows[:3])
             if jellyfin_link(base, r.get("id", ""))]
    if links:
        blocks.append({"type": "actions", "elements": links})
    if total > len(rows):
        blocks.append(context(f"and {total - len(rows)} more"))
    return f"🆕 {total} new title(s) in the last {days} days", blocks


def faceid_enrol_card(url: str) -> tuple[str, list]:
    return "🔐 Set up Face ID in Telegram", [
        {"type": "section", "text": md("🔐 *Face ID for root approvals*\nTap below on the phone you approve from. Telegram asks for Face ID "
                                          "and keeps a key on that phone; after that, root requests are approved here without leaving Telegram.")},
        {"type": "actions", "elements": [button("Set up Face ID", "enrol_tg", None, "primary", web_app=url)]},
        context("open within 10 minutes", "Tailscale must be on"),
    ]


def kino_memory_card(notes: list[dict], total: int) -> tuple[str, list]:
    """/memory: what Kino keeps. The owner's own notes first, then Kino's observations with their evidence; Forget on each."""
    if not notes:
        return "I don't remember anything yet.", [{"type": "section", "text": md(
            "🧠 I don't remember anything yet. Tell me things like \"no horror for Ron\" and I'll keep them.")}]
    blocks = [{"type": "header", "text": plain("🧠 What I remember")}]
    for n in notes:
        mine = n["source"].startswith("you")
        line = f"*{n['about']}:* {n['note']}" + (f"\n_{n['evidence']}_ · fades in {n['fades_in_days']}d" if mine and n.get("evidence") else "")
        blocks.append({"type": "section", "text": md(("👀 " if mine else "📌 ") + line),
                       "accessory": button("Forget", f"cur_forget_{n['note_id']}", str(n["note_id"]))})
    blocks.append(context("📌 you told me · 👀 I noticed (fades unless the data keeps showing it)",
                          f"and {total - len(notes)} more" if total > len(notes) else ""))
    return f"🧠 {total} thing(s) I remember", blocks[:50]
