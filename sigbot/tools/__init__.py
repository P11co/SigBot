from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime

log = logging.getLogger(__name__)


class ToolError(ValueError):
    """A tool failure whose safe, private-detail-free kind may be logged at WARNING."""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


@dataclass(frozen=True)
class ToolContext:
    chat: str        # chat key the request came from
    asker: str       # sender id (UUID)
    asker_name: str
    now: datetime    # timezone-aware
    is_group: bool = False  # chat is a group (else a DM)
    asker_ids: tuple[str, ...] = ()  # every id of the sender (UUID and number), for group membership checks
    # Where and what the action tools (react, poll, pin) act on; "" / 0 / None when unknown.
    recipient: str = ""     # REST API recipient of this chat: "group.…" or the sender's number/UUID
    msg_ts: int = 0         # the triggering message
    msg_author: str = ""    # its sender (number if known, else UUID)
    quote_ts: int | None = None      # the message the trigger replies to, if any
    quote_author: str | None = None
    actions: list[str] = field(default_factory=list)  # notes of actions done (a frozen dataclass's list can grow)
    # Code-rendered lines confirming a stored promise (created or cancelled), appended to the reply
    # verbatim: the model never words what was actually stored, so the chat can audit it.
    receipts: list[str] = field(default_factory=list)
    memdiffs: list[tuple[str, int, int]] = field(default_factory=list)  # (path, added, removed) per memory write
    bill: list[dict] = field(default_factory=list)  # the last split_bill's exact figures (one at most), for the 🧾 line


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    parameters: dict  # JSON schema
    fn: Callable[[ToolContext, dict], Awaitable[str]]


class ToolRegistry:
    """timeout: the default execution budget per tool call — generous enough that healthy action tools
    (whose half-finished side effects are worse than a slow success) never trip it, fatal for true hangs.
    timeouts: per-tool overrides, for network reads that should fail faster. A timeout doesn't kill the
    reply: the model gets the failure as the result and adapts."""

    def __init__(self, tools: Iterable[Tool] = (), timeout: float = 30.0, timeouts: dict[str, float] | None = None):
        self._tools = {t.name: t for t in tools}
        self.timeout = timeout
        self.timeouts = dict(timeouts or {})

    def __contains__(self, name: str) -> bool:
        return name in self._tools

    def accepts(self, name: str, parameter: str) -> bool:
        """Whether that tool is registered and takes that parameter."""
        tool = self._tools.get(name)
        return tool is not None and parameter in tool.parameters.get("properties", {})

    def specs(self) -> list[dict]:
        return [
            {"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.parameters}}
            for t in self._tools.values()
        ]

    async def run(self, name: str, arguments: str, ctx: ToolContext) -> str:
        tool = self._tools.get(name)
        if tool is None:
            return f"error: unknown tool {name}"
        try:
            args = json.loads(arguments or "{}")
        except json.JSONDecodeError as e:
            log.warning("tool %s failed (bad_json)", name)
            if name != "inspect_source":  # its arguments are free-form text — never logged, even at debug
                log.debug("tool %s bad arguments: %s", name, e)
            return "error: the model sent malformed tool arguments"
        try:
            return await asyncio.wait_for(tool.fn(ctx, args), timeout=self.timeouts.get(name, self.timeout))
        except TimeoutError:
            log.warning("tool %s failed (timeout)", name)
            return f"error: {name} took too long — answer with what you have or try something else"
        except Exception as e:
            # error text can echo private arguments, so only the safe kind goes above DEBUG
            kind = e.kind if isinstance(e, ToolError) else type(e).__name__
            log.warning("tool %s failed (%s)", name, kind)
            log.debug("tool %s error: %s", name, e)
            return f"error: {e}"
