"""Things the bot can do in the chat besides replying: react, polls, pins.

Every tool acts only in the chat the request came from (ctx.recipient), on the triggering message
or the message it quotes. Each success adds a note to ctx.actions, so a reply that is only an
action can go out without text (see Brain.reply).
"""
from __future__ import annotations

import time

from sigbot.store import Store
from sigbot.tools import Tool, ToolContext

MAX_EMOJI_LEN = 10  # code points: ZWJ sequences, skin tones and flags are several
MAX_QUESTION = 200
MIN_ANSWERS, MAX_ANSWERS = 2, 10
TARGET = {"type": "string", "enum": ["trigger", "quoted"]}


def _target(ctx: ToolContext, target: str) -> tuple[str, int]:
    """(author, timestamp) of the "trigger" message or the "quoted" one."""
    if target == "trigger":
        if not ctx.msg_ts or not ctx.msg_author:
            raise ValueError("there's no message to act on here")
        return ctx.msg_author, ctx.msg_ts
    if target == "quoted":
        if not ctx.quote_ts or not ctx.quote_author:
            raise ValueError("there's no quoted message: the person didn't reply to (quote) a message")
        return ctx.quote_author, ctx.quote_ts
    raise ValueError('target must be "trigger" or "quoted"')


def _recipient(ctx: ToolContext) -> str:
    if not ctx.recipient:
        raise ValueError("no chat to act in")
    return ctx.recipient


def _poll_report(poll: dict, name_of) -> str:
    counts = {i: [] for i in range(len(poll["options"]))}
    for vote in poll["votes"]:
        for index in vote["options"]:
            if index in counts:
                counts[index].append(name_of(vote["voter"]) or vote["voter"])
    lines = [f"poll: {poll['question']} ({'closed' if poll['closed'] else 'open'})"]
    for index, option in enumerate(poll["options"]):
        voters = counts[index]
        lines.append(f"- {option}: {len(voters)}" + (f" ({', '.join(voters)})" if voters else ""))
    return "\n".join(lines)


def _matching_polls(store: Store, chat: str, want: str, include_closed: bool = False) -> list[dict]:
    rows = store.db.execute(
        "SELECT ts, question FROM polls WHERE chat = ? ORDER BY ts DESC", (chat,)
    ).fetchall()
    exact, partial = [], []
    for row in rows:
        question = row["question"].casefold()
        poll = store.poll(chat, row["ts"])
        if not poll or not (include_closed or not poll["closed"]):
            continue
        if question == want:
            exact.append(poll)
        elif want in question:
            partial.append(poll)
    return exact or partial


def poll_results_tool(store: Store, name_of=None) -> "Tool":
    """Read-only poll results — pure lookups, so scheduled tasks may have it too (it is in TASK_TOOLS)."""
    resolve = name_of or (lambda x: x)

    async def poll_results(ctx: ToolContext, args: dict) -> str:
        want = (args.get("question") or "").strip().casefold()
        if not want:
            raise ValueError("say which poll (its question, or part of it)")
        matches = _matching_polls(store, ctx.chat, want, include_closed=True)
        if not matches:
            raise ValueError("no poll with that question in this chat")
        if len(matches) > 1:
            # Re-running the same question is normal ("Lunch?" every day): identical questions resolve
            # to the newest poll rather than a dead-end "say more of the question" you can't act on.
            if len({p["question"].casefold() for p in matches}) == 1:
                return _poll_report(max(matches, key=lambda p: p["ts"]), resolve)
            choices = "; ".join(f'"{p["question"]}"' for p in matches[:5])
            return f"several polls match: {choices} — say more of the question"
        return _poll_report(matches[0], resolve)

    return Tool(
        "poll_results",
        "Show the current or final results of a poll in this chat: votes per answer, voter names and whether it is open.",
        {"type": "object", "properties": {"question": {"type": "string"}}, "required": ["question"]},
        poll_results,
    )


def action_tools(signal, store: Store, bot_uuid: str = "", bot_name: str = "", name_of=None) -> list[Tool]:
    """`signal` is a SignalClient (or compatible); bot_uuid/bot_name label created polls in the message log."""

    resolve_name = name_of or (lambda x: x)

    async def react(ctx: ToolContext, args: dict) -> str:
        emoji = (args.get("emoji") or "").strip()
        if not emoji or len(emoji) > MAX_EMOJI_LEN or emoji.isascii() or any(c.isspace() for c in emoji):
            raise ValueError("emoji must be a single emoji, e.g. 👍")
        author, ts = _target(ctx, args.get("target") or "trigger")
        await signal.react(_recipient(ctx), emoji, author, ts)
        ctx.actions.append(f"reacted {emoji}")
        return f"reacted {emoji}"

    async def create_poll(ctx: ToolContext, args: dict) -> str:
        question = (args.get("question") or "").strip()
        if not question or len(question) > MAX_QUESTION:
            raise ValueError(f"the question must be 1-{MAX_QUESTION} characters")
        answers = args.get("answers")
        if not isinstance(answers, list):
            raise ValueError("answers must be a list of strings")
        answers = [str(a).strip() for a in answers]
        if not MIN_ANSWERS <= len(answers) <= MAX_ANSWERS:
            raise ValueError(f"a poll needs {MIN_ANSWERS}-{MAX_ANSWERS} answers")
        if not all(answers) or len({a.casefold() for a in answers}) != len(answers):
            raise ValueError("answers must be non-empty and all different")
        multiple = bool(args.get("allow_multiple"))
        ts = await signal.create_poll(_recipient(ctx), question, answers, multiple)
        if ts:
            store.add_poll(ctx.chat, ts, question, answers, author=bot_uuid)
        store.add_message(
            ts=ts or int(time.time() * 1000), chat=ctx.chat, sender=bot_uuid, sender_name=bot_name,
            text=f"[poll] {question} — {' / '.join(answers)}", is_bot=True,
        )
        ctx.actions.append(f"created poll: {question}")
        return f"poll sent: {question}"

    async def close_poll(ctx: ToolContext, args: dict) -> str:
        want = (args.get("question") or "").strip().casefold()
        if not want:
            raise ValueError("say which poll to close (its question)")
        polls = store.open_polls(ctx.chat, author=bot_uuid)  # only the bot may close its own polls
        exact = [p for p in polls if p["question"].casefold() == want]
        partial = [p for p in polls if want in p["question"].casefold()]
        hit = max(exact, key=lambda p: p["ts"], default=None)
        if hit is None and len(partial) == 1:
            hit = partial[0]
        if hit is None and len(partial) > 1:
            # Closing can't be undone: never guess between several matches — say what they are.
            choices = "; ".join(f'"{p["question"]}"' for p in partial[:5])
            raise ValueError(f"several open polls match: {choices} — say more of the question")
        if hit is None:
            raise ValueError("no open poll of yours with that question in this chat")
        await signal.close_poll(_recipient(ctx), hit["ts"])
        store.close_poll(ctx.chat, hit["ts"])
        ctx.actions.append(f"closed poll: {hit['question']}")
        return f"closed the poll\n{_poll_report(store.poll(ctx.chat, hit['ts']) or hit, resolve_name)}"

    async def pin_message(ctx: ToolContext, args: dict) -> str:
        if not ctx.is_group or not ctx.recipient.startswith("group."):
            raise ValueError("pinning only works in group chats, not in a private chat")
        author, ts = _target(ctx, args.get("target") or "quoted")
        unpin = bool(args.get("unpin"))
        await signal.pin(ctx.recipient, author, ts, unpin=unpin)
        done = "unpinned" if unpin else "pinned"
        ctx.actions.append(f"{done} a message")
        return f"{done} the message"

    return [
        Tool(
            "react",
            "React with an emoji to a message in this chat: the message that asked you (target \"trigger\", "
            "default) or the message it replies to (\"quoted\"). Use it for quick acknowledgements instead of "
            "a message that is only an emoji.",
            {
                "type": "object",
                "properties": {"emoji": {"type": "string", "description": "one emoji, e.g. 👍"}, "target": TARGET},
                "required": ["emoji"],
            },
            react,
        ),
        Tool(
            "create_poll",
            f"Post a native Signal poll in this chat ({MIN_ANSWERS}-{MAX_ANSWERS} different answers). "
            "Use it when the group is choosing between options or someone asks for a poll.",
            {
                "type": "object",
                "properties": {
                    "question": {"type": "string"},
                    "answers": {"type": "array", "items": {"type": "string"}},
                    "allow_multiple": {"type": "boolean", "description": "people may pick several answers"},
                },
                "required": ["question", "answers"],
            },
            create_poll,
        ),
        poll_results_tool(store, name_of),
        Tool(
            "close_poll",
            "Close (end voting on) one of your own open polls in this chat, found by its question "
            "(or part of it); the latest match is closed.",
            {"type": "object", "properties": {"question": {"type": "string"}}, "required": ["question"]},
            close_poll,
        ),
        Tool(
            "pin_message",
            "Pin (or unpin) a message in this group chat, only when someone asks: the message they reply to "
            "(target \"quoted\", default) or their own message (\"trigger\"). Groups only.",
            {
                "type": "object",
                "properties": {"target": TARGET, "unpin": {"type": "boolean"}},
            },
            pin_message,
        ),
    ]
