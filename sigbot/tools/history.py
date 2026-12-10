from __future__ import annotations

from datetime import datetime

from sigbot.hearing import MAX_TRANSCRIPTS, dominant_script
from sigbot.media import kind
from sigbot.store import Store
from sigbot.tools import Tool, ToolContext

MAX_MESSAGES = 200


def history_tools(store: Store, transcriber=None, name_of=None, search_limit: int = MAX_MESSAGES,
                  audio_lookup_limit: int = MAX_TRANSCRIPTS, cfg=None) -> list[Tool]:
    # With cfg attached the caps are live settings — /admin changes apply to the very next call,
    # no restart. Without it (tests) the constructor numbers stand.
    def search_cap() -> int:
        return cfg.history_search_limit if cfg is not None else search_limit

    def audio_cap() -> int:
        return cfg.audio_lookup_transcripts if cfg is not None else audio_lookup_limit

    async def search_history(ctx: ToolContext, args: dict) -> str:
        query = (args.get("query") or "").strip()
        limit = max(1, min(int(args.get("last_n") or 50), search_cap()))
        rows = store.search(ctx.chat, query, limit) if query else store.recent(ctx.chat, limit)
        # Audio transcription is a fallback, not a precondition: ordinary text searches should not send
        # unrelated voice notes or audio files to a transcription provider.
        if query and not rows and transcriber is not None and transcriber.enabled and audio_cap():
            scanned = store.recent(ctx.chat, search_cap(), before_ts=ctx.msg_ts or None)
            audio = [a for r in reversed(scanned) for a in r["attachments"] if a.is_voice_note or kind(a) == "audio"]
            # Skip clips that already have transcripts: without this the budget is always spent on the
            # newest three and a search can never reach a fourth voice note.
            known = store.transcripts(a.id for a in audio)
            for attachment in [a for a in audio if a.id not in known][:audio_cap()]:
                await transcriber(attachment, script=dominant_script(query))
            rows = store.search(ctx.chat, query, limit)
        if not rows:
            return "no matching messages"
        return "\n".join(
            f"[{datetime.fromtimestamp(r['ts'] / 1000, ctx.now.tzinfo):%m-%d %H:%M}] {r['sender_name']}: {(r['text'] + store.line_notes(r, name_of or (lambda x: x))).strip()}"
            for r in rows
        )

    return [
        Tool(
            "search_history",
            "Read further back in this chat's message log. Use it for summaries "
            "or finding what someone said. Pass `query` to search by keyword, "
            "or only `last_n` to get the most recent messages.",
            {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "keyword or phrase to search for"},
                    "last_n": {"type": "integer", "description": "number of messages"},
                },
            },
            search_history,
        )
    ]
