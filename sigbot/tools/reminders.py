from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta

from sigbot.recurrence import FREQS, MAX_INTERVAL, WEEKDAYS, describe, first_occurrence, next_occurrence, parse_rule
from sigbot.store import Store
from sigbot.tools import Tool, ToolContext

MAX_AHEAD = timedelta(days=365)  # for the first occurrence of a repeating reminder too
MAX_REPEATING = 20  # pending repeating reminders per chat
MAX_TASKS = 5  # pending tasks per chat: every run costs model calls and searches

REPEAT_SCHEMA = {
    "type": "object",
    "description": "only for a repeating reminder; `when` is then its first time",
    "properties": {
        "freq": {"type": "string", "enum": list(FREQS)},
        "interval": {"type": "integer", "minimum": 1, "maximum": MAX_INTERVAL,
                     "description": "every N days/weeks/months/years (default 1)"},
        "weekdays": {"type": "array", "items": {"type": "string", "enum": [*WEEKDAYS, "weekdays"]},
                     "description": 'weekly only; default = the weekday of `when`; "weekdays" = Mon–Fri'},
    },
    "required": ["freq"],
    "additionalProperties": False,
}

TASK_SCHEMA = {"type": "boolean", "description": "true: `text` is a job you do at that time, not words to post"}

# What a scheduled task may need when it runs. The runner satisfies web/history/memory/poll_tally/members
# (checked against its real tool list); the rest are impossible unsupervised, and declaring one is
# an error with nothing created — no false success to take back.
NEEDS = ["web", "history", "memory", "poll_tally", "members", "photo_or_file", "act_in_chat", "other_chat",
         "change_memory", "more_than_daily"]
NEED_WHY = {
    "photo_or_file": "look at photos or files",
    "act_in_chat": "act in the chat (react, make or close polls, pin, delete)",
    "other_chat": "post in another chat or reach a person directly",
    "change_memory": "change what it remembers",
    "more_than_daily": "run more often than daily",
}
NEED_TOOL = {"web": "web_search", "history": "search_history", "memory": "memory_search", "poll_tally": "poll_results",
             "members": "group_members"}
NEEDS_SCHEMA = {
    "type": "array",
    "items": {"type": "string", "enum": NEEDS},
    "description": "required for a task: everything the job will need when it runs. web = search the web; "
                   "history = read this chat; memory = read notes; poll_tally = read a poll's results; "
                   "members = see who is in this group (names only; can pick someone at random); "
                   "the rest are impossible for a scheduled task and declaring one fails with nothing created. "
                   "Use [] for a job that only writes from what it knows.",
}
TEXT_FOR_TASK = "; for a task, the instruction you'll carry out then, complete enough to follow with no other context"
TASK_DESCRIPTION = (
    " If something has to be DONE at that time (fetch headlines, check the weather, summarise the day's chat), set "
    "`task: true`: `text` is then an instruction you carry out at that time, e.g. \"search today's top headlines "
    "and summarise them in 5 bullets\", and your answer is what gets posted. A task runs with nobody there and "
    "only these tools: {can}. It can't act on the chat (no reactions, polls or pins), set reminders, see "
    "photos or files, speak, change memory, or post anywhere but this chat. You must declare `needs`; if the "
    "job needs anything impossible, creating it fails and nothing is stored — say so and offer what you can."
)


def reminder_tools(store: Store, task_tools: Sequence[str] | None = None, rehearse=None) -> list[Tool]:
    """`task_tools`: the tools a task has when it runs (see sigbot.tasks), so the model can tell up front
    whether a job can be scheduled; None = tasks can't run here and aren't offered.
    `rehearse`: async callback running a new task once at creation (sigbot.tasks.Tasks.rehearse);
    its outcome — good or bad — is shown to the chat in the receipt block, not left to the model."""
    can = ", ".join(task_tools or ()) or "no tools, only what you already know"

    async def create_reminder(ctx: ToolContext, args: dict) -> str:
        task = bool(args.get("task"))
        if task and task_tools is None:
            raise ValueError("scheduled tasks aren't available here: a reminder can only post its text as written")
        due = datetime.fromisoformat(args["when"])
        if due.tzinfo is None:
            due = due.replace(tzinfo=ctx.now.tzinfo)
        rule = None
        if args.get("repeat") is not None:
            rule = parse_rule(args["repeat"])
            due = due.astimezone(ctx.now.tzinfo)  # repeats are stepped in the chat's local time
            # The model's `when` anchors the rule — weekday for a plain weekly, day for monthly,
            # month and day for yearly — but its DATE is not trusted: code computes the first
            # occurrence from now, so an invented date can't skip days the user asked for.
            if rule["freq"] == "weekly" and not rule.get("weekdays"):
                rule = {**rule, "weekdays": [WEEKDAYS[due.weekday()]]}
            if rule["freq"] == "monthly":
                rule = {**rule, "day": due.day}
            if rule["freq"] == "yearly":
                rule = {**rule, "month": due.month, "day": due.day}
            if sum(r["repeat"] is not None for r in store.pending_reminders(ctx.chat)) >= MAX_REPEATING:
                raise ValueError(f"too many repeating reminders here ({MAX_REPEATING}) — cancel some first")
            due = first_occurrence(ctx.now, due.time(), rule)
        if due <= ctx.now:  # after any recompute: a one-off in the past errors, a repeat never does
            raise ValueError("that time is in the past")
        if due - ctx.now > MAX_AHEAD:
            raise ValueError("that's more than a year away")
        if task and sum(bool(r["task"]) for r in store.pending_reminders(ctx.chat)) >= MAX_TASKS:
            raise ValueError(f"too many scheduled tasks here ({MAX_TASKS}) — cancel some first")
        if task:
            needs = args.get("needs")
            if needs is None:
                raise ValueError("a task must declare `needs`: everything the job will need when it runs "
                                 "(use [] if it only writes from what it knows)")
            unknown = [n for n in needs if n not in NEEDS]
            if unknown:
                raise ValueError(f"unknown needs: {', '.join(unknown)} — pick from {', '.join(NEEDS)}")
            impossible = [n for n in needs if n in NEED_WHY]
            if impossible:
                need = impossible[0]
                raise ValueError(
                    f"a scheduled task can't {NEED_WHY[need]} — it runs with nobody there and can only look "
                    f"things up ({can}) and post one message in this chat. Nothing was scheduled: tell them "
                    "now that you can't do that part, and offer what you can do instead."
                )
            if "members" in needs and not ctx.is_group:
                raise ValueError("a private chat has no member list — a scheduled task can only use one in a group. "
                                 "Nothing was scheduled.")
            for need in needs:
                if NEED_TOOL.get(need) and NEED_TOOL[need] not in (task_tools or ()):
                    raise ValueError(
                        f"this bot can't give a scheduled task '{need}' here (no {NEED_TOOL[need]}). "
                        "Nothing was scheduled: tell them, and offer what you can do instead."
                    )
        text = args["text"].strip()
        rid = store.add_reminder(
            creator=ctx.asker, chat=ctx.chat, due=int(due.timestamp()), text=text, is_group=ctx.is_group,
            repeat=rule, task=task,
        )
        row = {"id": rid, "due": int(due.timestamp()), "repeat": rule, "text": text, "task": task,
               "chat": ctx.chat, "creator": ctx.asker, "is_group": ctx.is_group}
        ctx.receipts.append(receipt(row, ctx.now))
        rehearsal_note = ""
        if task and rehearse is not None:
            from sigbot.bot import failure_reason
            try:
                outcome = " ".join((await rehearse(row)).split())
                rehearsal_note = outcome[:200].rstrip() + "…" if len(outcome) > 200 else outcome
                ctx.receipts.append(f"↳ rehearsal: {rehearsal_note}")
            except Exception as e:
                rehearsal_note = f"failed: {failure_reason(e)}"
                ctx.receipts.append(f"↳ rehearsal {rehearsal_note}")
        first = f"{due.astimezone(ctx.now.tzinfo):%a %Y-%m-%d %H:%M}"
        kind = "task" if task else "reminder"
        out = f"repeating {kind} #{rid} set: {describe(rule, due)}, first on {first}" if rule else f"{kind} #{rid} set for {first}"
        if task:
            result = (f"{out}. When it runs you'll only have: {can}; the result is posted in this chat.")
            if rehearsal_note:
                result += (" A rehearsal just ran it once with those tools — outcome: "
                           f"{rehearsal_note} — shown under your reply. If it failed, say that clearly and "
                           "offer to cancel or adjust the job; if it looks wrong, say so.")
            return result
        if task_tools is not None:
            return f"{out} (it posts that text as written; nothing is looked up or done then)"
        return out

    async def list_reminders(ctx: ToolContext, args: dict) -> str:
        rows = store.pending_reminders(ctx.chat)
        if not rows:
            return "no pending reminders"
        return "\n".join(_line(r, ctx) for r in rows)

    async def cancel_reminder(ctx: ToolContext, args: dict) -> str:
        rid = int(args["id"])
        row = next((r for r in store.pending_reminders(ctx.chat) if r["id"] == rid), None)
        if row is not None and store.cancel_reminder(rid, ctx.chat):
            ctx.receipts.append(receipt(row, ctx.now, cancelled=True))
            return f"cancelled #{rid}"
        return f"no pending reminder #{rid} in this chat"

    return [
        Tool(
            "create_reminder",
            "Schedule a reminder for this chat at a given time, once or repeating "
            "(`repeat`: daily, weekly, monthly or yearly; nothing more often than daily). "
            "`when` is ISO 8601 in the group's local time, e.g. 2026-10-30T18:00:00. "
            "Work out relative times ('tomorrow 6pm', 'in 2 hours') from the current time in your instructions. "
            "A reminder posts `text` as written: you don't run at that time, so nothing is looked up or written then."
            + TASK_DESCRIPTION.format(can=can) * (task_tools is not None),
            {
                "type": "object",
                "properties": {
                    "when": {"type": "string"},
                    "text": {"type": "string", "description": "what to remind" + TEXT_FOR_TASK * (task_tools is not None)},
                    "repeat": REPEAT_SCHEMA,
                    **({"task": TASK_SCHEMA, "needs": NEEDS_SCHEMA} if task_tools is not None else {}),
                },
                "required": ["when", "text"],
            },
            create_reminder,
        ),
        Tool("list_reminders", "List pending reminders in this chat (one-off and repeating).", {"type": "object", "properties": {}}, list_reminders),
        Tool(
            "cancel_reminder",
            "Cancel a pending reminder by its id (see list_reminders); for a repeating one this stops the series.",
            {"type": "object", "properties": {"id": {"type": "integer"}}, "required": ["id"]},
            cancel_reminder,
        ),
    ]


def _line(r: dict, ctx: ToolContext) -> str:
    due = datetime.fromtimestamp(r["due"], ctx.now.tzinfo)
    task = " [task]" if r["task"] else ""
    if not r["repeat"]:
        return f"#{r['id']} {due:%a %m-%d %H:%M}{task}: {r['text']}"
    # a cadence alone hides the first run — "every weekday" doesn't say Monday — so every non-daily
    # repeat shows the next date, same as the receipt does
    nxt = f" (next {due:%a %m-%d})" if r["repeat"].get("freq") != "daily" or r["repeat"].get("interval", 1) > 1 else ""
    return f"#{r['id']} {describe(r['repeat'], due)}{nxt}{task}: {r['text']}"

def receipt(r: dict, now: datetime, cancelled: bool = False, state: str = "") -> str:
    """The one line the chat can trust: what was actually stored (or removed, or ended), rendered
    by code. /help's promise — no ⏰ line means nothing was scheduled — rests on this being
    unavoidable. `state` covers the ways a row stops being pending: cancelled, ended, never
    delivered. A created row has no state and carries its /cancel handle instead."""
    from sigbot.bot import scheduled_item

    kind, when, text = scheduled_item(r, now)
    state = state or ("cancelled" if cancelled else "")
    if state:
        return f"⏰ #{r['id']} · {state} · was \"{text}\" ({when})"
    return f"⏰ #{r['id']} · {kind} · \"{text}\" · {when} · /cancel {r['id']}"
