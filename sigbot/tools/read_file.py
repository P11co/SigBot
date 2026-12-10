"""read_file: re-open a document shared earlier in this chat (only this chat's files)."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime

from sigbot.files import FILE_NOTE, display_name, file_block, is_readable, load_file, pdf_ocr
from sigbot.store import Store
from sigbot.tools import Tool, ToolContext

MAX_SCAN = 2000  # latest messages with attachments that are looked through
MAX_LISTED = 10  # file names offered when nothing matches


def read_file_tool(store: Store, fetch_attachment: Callable[[str], Awaitable[bytes]] | None, cfg=None, llm=None) -> Tool:
    async def read_file(ctx: ToolContext, args: dict) -> str:
        name = (args.get("name") or "").strip()
        found = [(row, a) for row in store.messages_with_attachments(ctx.chat, MAX_SCAN)
                 for a in row["attachments"] if is_readable(a)]  # newest first
        if not found:
            return "no readable files have been shared in this chat"
        want = name.casefold()
        hit = next(((row, a) for row, a in found if want and want in display_name(a).casefold()), None)
        if hit is None:
            names = list(dict.fromkeys(display_name(a) for _, a in found))[:MAX_LISTED]
            return f"no file called {name!r} in this chat; files here (newest first): {', '.join(names)}"
        row, a = hit
        ft = await load_file(store, fetch_attachment, a, ocr=pdf_ocr(cfg, store, ctx.chat, llm))  # FileError -> "error: <reason>"
        when = datetime.fromtimestamp(row["ts"] / 1000, ctx.now.tzinfo)
        return f"Shared by {row['sender_name']} on {when:%Y-%m-%d %H:%M}. {FILE_NOTE}\n{file_block(display_name(a), ft)}"

    return Tool(
        "read_file",
        "Open a PDF, Office document or text file shared earlier in this chat (shown as [file: name]) and get its "
        "text. Matches part of the file name, newest file first.",
        {
            "type": "object",
            "properties": {"name": {"type": "string", "description": "the file name or part of it"}},
            "required": ["name"],
        },
        read_file,
    )
