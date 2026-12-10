"""The operator DM as display items: plain data, no widgets.

ChatTab reads the store and calls build_items; the Transcript widget mounts one widget per item and
keeps it, keyed by Item.key, across refreshes. Everything about order, trace linking, queued and
in-flight state is decided here, where tests can check it without running Textual.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from sigbot.console import CONSOLE_MAX_AGE

OUTCOMES = {"no_text": "no reply text", "exception": "failed"}


def tokens(n: int) -> str:
    """950 -> "950", 8002 -> "8.0k", 1_250_000 -> "1.2M"."""
    if n < 1000:
        return str(n)
    if n < 1_000_000:
        return f"{n / 1000:.1f}k"
    return f"{n / 1_000_000:.1f}M"


def duration(seconds: float) -> str:
    """2.04 -> "2.0s", 62.5 -> "1m 02s"."""
    if seconds < 60:
        return f"{seconds:.1f}s"
    minutes, rest = divmod(int(round(seconds)), 60)
    return f"{minutes}m {rest:02d}s"


def arguments_summary(raw: object) -> str:
    """Tool input as key=value pairs, values as compact JSON, no braces."""
    text = str(raw or "").strip()
    if not text:
        return ""
    try:
        value = json.loads(text)
    except (TypeError, json.JSONDecodeError):
        return " ".join(text.split())
    if not isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return " ".join(f"{key}={json.dumps(item, ensure_ascii=False, separators=(',', ':'))}"
                    for key, item in value.items())


@dataclass(frozen=True)
class Step:
    """One line of a turn's work."""
    kind: str         # "model" | "reasoning" | "tool" | "result" | "draft" | "unsent" | "exception"
    text: str
    detail: str = ""  # muted tail: arguments, timing


@dataclass(frozen=True)
class Item:
    key: str           # stable across refreshes; the widget for a key is updated, never re-created
    kind: str          # "day" | "user" | "queued" | "stale" | "work" | "bot" | "note" | "busy"
    text: str = ""
    time: str = ""
    steps: tuple[Step, ...] = ()
    meta: str = ""     # the turn's accounting line
    since_ms: int = 0  # "busy": when the wait began, for the live elapsed counter


def _seconds(value: object) -> float | None:
    return float(value) if isinstance(value, (int, float)) else None


def turn_meta(detail: dict) -> str:
    """'5.3s · 16.4k in · 185 out · persona rewrote it': time, tokens, and only what's unusual."""
    seconds = sum(s for _, s in detail.get("models") or [] if _seconds(s) is not None)
    seconds += sum(t["seconds"] for t in detail.get("tool_details") or [] if _seconds(t.get("seconds")) is not None)
    parts = [duration(seconds)] if seconds else []
    if usage := detail.get("usage") or []:
        guess = "~" if any(u.get("estimated") for u in usage) else ""
        prompt = sum(int(u.get("prompt_tokens") or 0) for u in usage)
        completion = sum(int(u.get("completion_tokens") or 0) for u in usage)
        parts.append(f"{guess}{tokens(prompt)} in · {guess}{tokens(completion)} out")
    if detail.get("persona_rewritten"):
        parts.append("persona rewrote it")
    outcome = detail.get("outcome")
    if outcome not in (None, "answered", "ok"):
        parts.append(OUTCOMES.get(outcome, str(outcome)))
    return " · ".join(parts)


def work_item(trace: dict, reply: str | None) -> Item:
    """A turn trace as steps. `reply` is the answer it produced, or None when none is shown: then the
    draft is the only text there is; otherwise it is a step only when the persona changed it."""
    detail = trace["detail"]
    steps = [Step("model", str(model), duration(s) if _seconds(s) is not None else "")
             for model, s in detail.get("models") or []]
    if reasoning := detail.get("reasoning"):
        steps.append(Step("reasoning", str(reasoning)))
    tools = detail.get("tool_details") or []
    for tool in tools:
        timing = duration(tool["seconds"]) if _seconds(tool.get("seconds")) is not None else ""
        tail = " · ".join(filter(None, (arguments_summary(tool.get("arguments")), timing)))
        steps.append(Step("tool", str(tool.get("name") or "unknown"), tail))
        if result := tool.get("result"):
            steps.append(Step("result", str(result)))
    if not tools:
        steps.extend(Step("tool", str(name)) for name in detail.get("tools") or [])
    draft = str(detail.get("draft") or "")
    if draft and reply is None:
        steps.append(Step("unsent", draft))  # what the bot would have said: always worth seeing
    elif draft and detail.get("persona_rewritten") and draft != reply:
        steps.append(Step("draft", draft))
    if exception := detail.get("exception"):
        steps.append(Step("exception", str(exception)))
    return Item(f"w:{trace['id']}", "work", steps=tuple(steps), meta="" if reply is not None else turn_meta(detail))


def build_items(rows: list[dict], traces: list[dict], pending: list[dict], *, tz: ZoneInfo, now_ms: float,
                bot_name: str, bot_alive: bool) -> list[Item]:
    """The DM in display order. `rows` are store.recent rows, `traces` this chat's trace rows,
    `pending` this chat's console_inbox rows."""
    bot_ts = {row["ts"] for row in rows if row["is_bot"]}
    for_reply: dict[int, list[dict]] = {}
    under_prompt: dict[int, list[dict]] = {}
    progress: dict[int, list[dict]] = {}
    traced: set[int] = set()
    for trace in traces:
        if trace["kind"] == "progress":  # a reply in flight, not a finished one
            progress.setdefault(trace["msg_ts"], []).append(trace)
            continue
        traced.add(trace["msg_ts"])
        if trace["kind"] == "turn" and trace["detail"].get("reply_ts") in bot_ts:
            for_reply.setdefault(trace["detail"]["reply_ts"], []).append(trace)
        elif trace["kind"] in ("turn", "cap_drop", "send_failure"):
            under_prompt.setdefault(trace["msg_ts"], []).append(trace)

    entries = sorted([(row["ts"], False, row) for row in rows] + [(row["ts"], True, row) for row in pending],
                     key=lambda entry: (entry[0], entry[1]))
    items: list[Item] = []
    day = None
    for ts, is_pending, row in entries:
        local = datetime.fromtimestamp(ts / 1000, tz)
        if day is not None and local.date() != day:
            items.append(Item(f"day:{local.date()}", "day", f"{local:%a} {local.day} {local:%b}"))
        day = local.date()
        stamp = f"{local:%H:%M}"
        if is_pending:
            stale = now_ms - ts > CONSOLE_MAX_AGE * 1000
            items.append(Item(f"q:{ts}", "stale" if stale else "queued", row["text"], stamp))
        elif row["is_bot"]:
            turns = for_reply.get(ts, [])
            items.extend(work_item(trace, row["text"]) for trace in turns)
            meta = " · ".join(filter(None, (turn_meta(trace["detail"]) for trace in turns)))
            items.append(Item(f"b:{ts}", "bot", row["text"], stamp, meta=meta))
        else:
            items.append(Item(f"u:{ts}", "user", row["text"], stamp))
            for trace in under_prompt.get(ts, []):
                if trace["kind"] == "turn":
                    items.append(work_item(trace, None))
                else:
                    items.append(Item(f"n:{trace['id']}", "note", str(trace["detail"].get("message") or trace["kind"])))

    # Live state, derived without any bot change: a queued line waits for the pump; a consumed line
    # with no trace and no answer yet is being worked on. Both give up after the console's max age.
    if bot_alive and entries:
        ts, is_pending, row = entries[-1]
        fresh = now_ms - ts <= CONSOLE_MAX_AGE * 1000
        if is_pending and fresh:
            items.append(Item(f"busy:{ts}", "busy", "waiting for the bot to pick it up", since_ms=ts))
        elif not is_pending and not row["is_bot"] and ts not in traced and fresh:
            steps = progress_steps(progress.get(ts, []))
            if steps:
                items.append(Item(f"p:{ts}", "work", steps=tuple(steps)))
            # The newest step is what runs now: a tool, or the model thinking again after one.
            doing = f"running {steps[-1].text}" if steps and steps[-1].kind == "tool" else "working"
            items.append(Item(f"busy:{ts}", "busy", f"{bot_name} is {doing}", since_ms=ts))
    return items


def progress_steps(rows: list[dict]) -> list[Step]:
    """A reply's live steps so far, from the bot's progress rows: model calls and tools started."""
    steps = []
    for row in rows:
        detail = row["detail"]
        if detail.get("step") == "model":
            steps.append(Step("model", str(detail.get("model") or "")))
        elif detail.get("step") == "tool":
            steps.append(Step("tool", str(detail.get("name") or "unknown"), arguments_summary(detail.get("arguments"))))
    return steps


# Compact mode shows this many lines of a step before "… +N lines"; full mode shows everything.
COMPACT_LINES = {"result": 2, "reasoning": 1, "unsent": 4, "exception": 2}


def visible_steps(steps: tuple[Step, ...], *, full: bool) -> list[Step]:
    """The steps a trace mode shows: compact caps tall steps and hides the draft; full shows all."""
    shown = []
    for step in steps:
        if step.kind == "draft" and not full:
            continue
        limit = None if full else COMPACT_LINES.get(step.kind)
        lines = step.text.splitlines() or [""]
        if limit is not None and len(lines) > limit:
            step = Step(step.kind, "\n".join(lines[:limit]) + f"\n… +{len(lines) - limit} lines", step.detail)
        shown.append(step)
    return shown
