from __future__ import annotations

from sigbot.links import NO_ACCESS, Links
from sigbot.memory import MemoryStore
from sigbot.tools import Tool, ToolContext

PATH = {
    "type": "string",
    "description": "MEMORY.md, people/<name>.md, events/<slug>.md or days/YYYY-MM-DD.md (lowercase a-z, 0-9, -)",
}
CHAT = {
    "type": "string",
    "description": "name of a group linked to this private chat with /link (read-only); omit for this chat",
}


def describe_diff(added: int, removed: int, existed: bool = True) -> str:
    """The change part of a 💾 line: "+1 line", "−2 lines", "+1 −4 lines", "new · 3 lines"
    or — the case the chat must be able to see, e.g. after "forget that" — "no change"."""
    if not existed:
        return f"new · {added} line{'s' * (added != 1)}"
    if not added and not removed:
        return "no change"
    parts = [f"+{added}" if added else "", f"−{removed}" if removed else ""]
    return f"{' '.join(p for p in parts if p)} line{'s' * (added + removed != 1)}"


def render_pending(rows: list[dict], now) -> str:
    """The receipt lines waiting for a chat, merged for the reply that carries them.
    mem: rows collapse per file into one 💾 line — the journal may write the same file several
    times a night, and the chat wants the sum, not the history. Everything else (a series that
    ended, a reminder never delivered) renders as its own line. Counts only, never text."""
    if not rows:
        return ""
    import re
    mem: dict[str, dict] = {}
    other = []
    for row in rows:
        slot = None
        if m := re.fullmatch(r"mem:(\S+) \+(\d+) −(\d+)", row["line"]):
            path, added, removed = m.group(1), int(m.group(2)), int(m.group(3))
            slot = mem.setdefault(path, {"added": 0, "removed": 0, "compact": None})
            slot["added"] += added
            slot["removed"] += removed
        elif m := re.fullmatch(r"mem:(\S+) compacted (\d+) (\d+)", row["line"]):
            path, before, after = m.group(1), int(m.group(2)), int(m.group(3))
            slot = mem.setdefault(path, {"added": 0, "removed": 0, "compact": None})
            slot["compact"] = (before, after) if slot["compact"] is None else (slot["compact"][0], after)
        if slot is None:
            other.append(row["line"])
    lines = []
    if mem:
        oldest = min(r["created"] for r in rows)
        import datetime as _dt
        age = now - _dt.datetime.fromtimestamp(oldest, now.tzinfo)
        when = _dt.datetime.fromtimestamp(oldest, now.tzinfo)
        label = "overnight" if age.days < 1 else f"since {when:%a} {when.day} {when:%b}"
        if len(mem) > 4:  # a busy night collapses to totals: the files stop mattering next to the volume
            added = sum(v["added"] for v in mem.values())
            removed = sum(v["removed"] for v in mem.values())
            compacted = sum(v["compact"] is not None for v in mem.values())
            extra = f" · {compacted} compacted" if compacted else ""
            lines.append(f"💾 {label} · {len(mem)} files · +{added} −{removed} lines{extra}")
        else:
            parts = []
            for path, change in mem.items():
                added, removed = change["added"], change["removed"]
                bits = [x for x in (f"+{added}" if added else "", f"−{removed}" if removed else "") if x]
                if change["compact"] is not None:
                    bits.append(f"compacted {change['compact'][0]} → {change['compact'][1]}")
                parts.append(f"{path} {' '.join(bits)}")
            lines.append(f"💾 {label} · {' · '.join(parts)}")
    return "\n".join(lines + other)


def memory_tools(memory: MemoryStore, links: Links | None = None) -> list[Tool]:
    async def chat_of(ctx: ToolContext, args: dict) -> tuple[str | None, str]:
        """(chat key to read, reply if there's nothing to read). Without `chat` it's this chat.
        With `chat`: only from a private chat, through a /link grant, while the asker is in the
        group right now (checked live on every call)."""
        name = args.get("chat")
        if not name:
            return ctx.chat, ""
        if ctx.is_group or links is None or not isinstance(name, str):
            return None, NO_ACCESS
        linked = await links.readable(ctx.chat, ctx.asker_ids or (ctx.asker,), name)
        if linked is None:
            return None, NO_ACCESS
        if not memory.has_folder(linked["group_chat"]):  # reading must never create the group's folder
            return None, f"no notes saved for {linked['name']} yet"
        return linked["group_chat"], ""

    async def memory_search(ctx: ToolContext, args: dict) -> str:
        chat, refusal = await chat_of(ctx, args)
        if chat is None:
            return refusal
        hits = memory.search(chat, args["query"])
        return "\n".join(f"{rel}:{n}: {line}" for rel, n, line in hits) or "no matches"

    async def memory_read(ctx: ToolContext, args: dict) -> str:
        chat, refusal = await chat_of(ctx, args)
        if chat is None:
            return refusal
        return memory.read(chat, args["path"], int(args.get("start_line") or 1), int(args.get("lines") or 120))

    async def memory_write(ctx: ToolContext, args: dict) -> str:
        if args.get("chat"):  # linked groups are read-only; writes only ever go to this chat
            return NO_ACCESS
        out, (added, removed, existed) = memory.apply(ctx.chat, args.get("path"), args.get("operations"))
        # the 💾 line, by the same rule as ⏰: no line, nothing was saved — the chat never has to
        # take the model's word that a fact is stored.
        # Counts only, never the text: a forget receipt that quoted the line would post it again.
        ctx.memdiffs.append((args.get("path"), added, removed))
        ctx.receipts.append(f"💾 {args.get('path')} · {describe_diff(added, removed, existed)}")
        return out

    return [
        Tool(
            "memory_search",
            "Search this chat's memory files (including the daily journal in days/). Returns file:line: text; "
            "lines matching every word come first. Use memory_read to see more around a hit. "
            "In a private chat, pass `chat` with a linked group's name to search that group's memory instead.",
            {"type": "object", "properties": {"query": {"type": "string"}, "chat": CHAT}, "required": ["query"]},
            memory_search,
        ),
        Tool(
            "memory_read",
            "Read one of this chat's memory files with line numbers (or a linked group's, with `chat`).",
            {
                "type": "object",
                "properties": {
                    "path": PATH,
                    "start_line": {"type": "integer", "description": "first line to show, default 1"},
                    "lines": {"type": "integer", "description": "how many lines, default 120"},
                    "chat": CHAT,
                },
                "required": ["path"],
            },
            memory_read,
        ),
        Tool(
            "memory_write",
            "Save this chat's memory when someone asks you to remember or forget something, or shares a "
            "lasting fact worth keeping (not trivia). Use typed operations: add one short fact, remove "
            "the line matching a fact, or replace the line matching `old` with `new`. The tool never "
            "rewrites the whole file: every other line stays exactly as it was. Facts are matched by "
            "their words, never line numbers; use memory_search or memory_read for the exact current line "
            "first. Code detects duplicates, so adding a fact that is already "
            "stored is not an error — say it was already saved. Keep each entry one short '- ' bullet "
            "line's worth of text (pass the words, not the dash). Where things go: facts about one person "
            "in people/<name>.md (their lowercase first name), chat-wide facts and decisions in MEMORY.md, "
            "plans that span several messages in events/<slug>.md. Only ever changes this chat's memory; "
            "linked groups are read-only.",
            {
                "type": "object",
                "properties": {
                    "path": {**PATH, "description": "MEMORY.md, people/<name>.md or events/<slug>.md"},
                    "operations": {
                        "type": "array",
                        "description": "the memory changes to apply in order",
                        "minItems": 1,
                        "items": {
                            "type": "object",
                            "properties": {
                                "op": {"type": "string", "enum": ["add", "remove", "replace"]},
                                "text": {"type": "string", "description": "the fact for add/remove"},
                                "old": {"type": "string", "description": "the existing fact replace looks for"},
                                "new": {"type": "string", "description": "the replacement fact for replace"},
                            },
                            "required": ["op"],
                        },
                    },
                },
                "required": ["path", "operations"],
            },
            memory_write,
        ),
    ]
