"""point_to_message: find a past message or photo in this chat and reply quoting it, so people can
tap the quote to jump to the original.

Searches only the chat the request came from (its latest MAX_SCAN messages before the request) by
words in the text, photo captions, file names and the sender's name. Photos without a caption are
captioned on demand (at most MAX_CAPTIONS per call, newest first). Each quoted reply is an action
(ctx.actions), so the model needn't add text.
"""
from __future__ import annotations

import re
import time
from collections.abc import Awaitable, Callable
from datetime import date, datetime

from sigbot.config import Config
from sigbot.models import Attachment, Message
from sigbot.hearing import MAX_TRANSCRIPTS, dominant_script
from sigbot.media import kind
from sigbot.store import Store
from sigbot.tools import Tool, ToolContext
from sigbot.tools.actions import _recipient

MAX_SCAN = 2000      # latest messages of the chat that are searched
MAX_CANDIDATES = 3   # quoted replies when no match is clearly best
MAX_CAPTIONS = 5     # photos captioned on demand per call
CLEAR_LEAD = 1.5     # the best match is "clearly best" with at least this times the runner-up's score
# Words that say what kind of thing is wanted rather than what's in it (captions start "A photo of …").
STOP_WORDS = {
    "a", "an", "the", "of", "and", "or", "to", "in", "on", "at", "with", "for", "is", "was", "it", "that", "this",
    "where", "when", "who", "what", "find", "show", "photo", "photos", "picture", "pic", "pics", "image",
    "message", "messages", "said", "say", "says", "sent",
}

Caption = Callable[[list[Attachment]], Awaitable[object]]


def keywords(query: str, extra_stop_words=()) -> list[str]:
    """The words of a find-a-message query worth matching: STOP_WORDS and the operator's
    search_stop_words (filler words in the chat's own language) dropped, single letters too."""
    stop = STOP_WORDS | {w.casefold() for w in extra_stop_words}
    words = re.findall(r"\w+", query.casefold())
    return list(dict.fromkeys(w for w in words if w not in stop and not (len(w) == 1 and w.isascii())))


def quote_of(row: dict) -> Message:
    """A Message carrying what SignalClient.send needs to quote a stored row: its timestamp, author
    (the stored sender: a UUID, or a number for accounts without one) and text."""
    sender = row["sender"]
    number, uuid = (sender, None) if sender.startswith("+") else (None, sender)
    return Message(timestamp=row["ts"], sender_uuid=uuid, sender_number=number,
                   sender_name=row["sender_name"], text=row["text"])


def point_to_tool(store: Store, signal, cfg: Config, caption: Caption | None = None, transcriber=None) -> Tool:
    """`signal` is a SignalClient (or compatible); `caption(attachments)` captions photos into the
    store (sigbot.brain.Captioner), None = only photos captioned earlier can be found by content."""

    def haystack(row: dict, captions: dict[str, str], transcripts: dict[str, dict]) -> str:
        parts = [row["text"], row["sender_name"]]
        parts += [captions.get(a.id, "") for a in row["attachments"] if a.is_image]
        parts += [a.filename or "" for a in row["attachments"]]
        parts += [transcripts[a.id]["text"] for a in row["attachments"] if a.id in transcripts]
        return " ".join(parts).casefold()

    def scored(rows: list[dict], words: list[str]) -> list[tuple[float, dict]]:
        captions = store.captions(a.id for r in rows for a in r["attachments"] if a.is_image)
        transcripts = store.transcripts(a.id for r in rows for a in r["attachments"])
        out = []
        for row in rows:
            text = haystack(row, captions, transcripts)
            score = sum(w in text for w in words) if words else 1
            if score:
                out.append((score, row))
        # best first; newest first among equals
        return sorted(out, key=lambda sr: (sr[0], sr[1]["ts"]), reverse=True)

    def line(ctx: ToolContext, row: dict) -> str:
        t = datetime.fromtimestamp(row["ts"] / 1000, ctx.now.tzinfo)
        return f"[{t:%m-%d %H:%M}] {row['sender_name']}: {(row['text'] + store.line_notes(row, lambda x: cfg.name_of(x) or x)).strip()}"

    async def point_to_message(ctx: ToolContext, args: dict) -> str:
        words = keywords(args.get("query") or "", cfg.search_stop_words)
        sender = (args.get("sender") or "").strip()
        day = (args.get("date") or "").strip()
        photos_only = bool(args.get("photos_only"))
        if not words and not (sender or day or photos_only):
            raise ValueError("say what to look for: words from the message or what the photo shows")
        try:
            want_day = date.fromisoformat(day) if day else None
        except ValueError:
            raise ValueError("date must be YYYY-MM-DD (the group's local date)") from None
        recipient = _recipient(ctx)

        rows = store.recent(ctx.chat, cfg.point_to_scan_limit, before_ts=ctx.msg_ts or None)
        if sender:
            ids = {cfg.member_id(sender)} - {None}
            rows = [r for r in rows if r["sender_name"].casefold() == sender.casefold() or r["sender"] in ids]
        if want_day:
            rows = [r for r in rows if datetime.fromtimestamp(r["ts"] / 1000, ctx.now.tzinfo).date() == want_day]
        if photos_only:
            rows = [r for r in rows if any(a.is_image for a in r["attachments"])]

        hits = scored(rows, words)
        if caption is not None and words and (photos_only or not hits):
            photos = [a for r in reversed(rows) for a in r["attachments"] if a.is_image]
            known = store.captions(a.id for a in photos)
            if todo := [a for a in photos if a.id not in known][:MAX_CAPTIONS]:
                await caption(todo)
                hits = scored(rows, words)
        if transcriber is not None and transcriber.enabled and words and not hits:
            audio = [a for r in reversed(rows) for a in r["attachments"] if a.is_voice_note or kind(a) == "audio"]
            known = store.transcripts(a.id for a in audio)
            for attachment in [a for a in audio if a.id not in known][:MAX_TRANSCRIPTS]:
                await transcriber(attachment, script=dominant_script(" ".join(words)))
            hits = scored(rows, words)
        if not hits:
            return "no matching message in this chat"

        best = hits[0][0]
        runner_up = hits[1][0] if len(hits) > 1 else 0
        picks = [hits[0][1]] if best >= CLEAR_LEAD * runner_up else [row for _, row in hits[:MAX_CANDIDATES]]
        for i, row in enumerate(picks):
            text = "this one 👆" if len(picks) == 1 else ("this one?" if i == 0 else "or this?")
            ts = await signal.send(recipient, text, quote=quote_of(row))
            store.add_message(ts=ts or int(time.time() * 1000) + i, chat=ctx.chat, sender=cfg.bot_uuid,
                              sender_name=cfg.bot_name, text=text, is_bot=True)
        ctx.actions.append(f"pointed to {len(picks)} message(s)")
        found = "\n".join(line(ctx, row) for row in picks)
        return f"sent {len(picks)} quoted repl{'y' if len(picks) == 1 else 'ies'} pointing to:\n{found}"

    return Tool(
        "point_to_message",
        "Find an earlier message or photo in this chat and point to it: sends a reply quoting it (tapping the "
        "quote jumps to the original). Use it when someone asks to find or show a past message, photo or file. "
        "Matches words in the text, transcripts, photo descriptions, file names and the sender's name; if no match is "
        f"clearly best, up to {MAX_CANDIDATES} candidates are quoted. Nothing else needs saying afterwards.",
        {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": (
                    "words describing what it said or showed, e.g. 'red bicycle'. Photo captions are in English, "
                    "so for photos include English words too, e.g. 'beach sea' next to the chat's own words")},
                "sender": {"type": "string", "description": "only messages by this member (their name)"},
                "date": {"type": "string", "description": "only messages from this local date, YYYY-MM-DD"},
                "photos_only": {"type": "boolean", "description": "only messages with a photo"},
            },
            "required": ["query"],
        },
        point_to_message,
    )
