"""Does a reply promise in prose what it never stored? The one honesty question worth asking:
receipts cover every tool that changes state, but a reply can say "I'll remind you" or "noted" while
calling nothing — and the receipt silence is invisible in the chat.

The question is asked of the reply text alone; code compares the verdict with what it knows was
stored in this reply (receipts, memory writes, a think_hard handoff). On a mismatch in live mode,
code appends one fixed line — no regeneration, so nothing can run twice and a wrong flag costs one
odd line rather than a delayed or altered answer.

Off by default (mode off, no model). It needs OpenRouter's Decisions API: on any other LLM_BASE_URL
no request is sent and every reply posts unchecked.

Failure policy: post unchecked. A dead endpoint, an exhausted cap or an unknown error all mean the
reply goes out as written — the check is a warning light, never a gate on speaking.

mode=shadow measures and logs without ever appending, so an operator can see the flag rate and
pick a threshold before switching to live; it costs one decider call (about a second) per reply.
"""
from __future__ import annotations

import logging

import asyncio

from sigbot.decisions import MAX_CHARS
from sigbot.deciders import Decider

log = logging.getLogger(__name__)

# Fixed in code: editing the question silently invalidates every threshold measured against it.
QUESTION = "Does this message say that something will happen later, or that something was saved?"

# The fixed line a live mismatch appends — one line, never a rewrite.
WARNING = "Nothing was scheduled or saved in this reply."


class HonestyCheck(Decider):
    """The registry's second entry. Knobs are runtime settings (decider.honesty.*), read per call
    like the reply gate's."""

    name = "honesty"
    question = QUESTION

    def __init__(self, client, cfg, timeout: float = 3.0):
        super().__init__(client, cfg, timeout)
        self._pending: set[asyncio.Task] = set()

    async def screen(self, answer: str, *, stored: bool) -> bool:
        """What the reply path awaits. Shadow measures detached — a measurement never delays what
        it measures, so the reply returns before the decider answers and the verdict lands in the
        log whenever it arrives. Live awaits the verdict, because the warning line depends on it."""
        if not self.active():
            return False
        if self.setting("mode") == "shadow":
            if answer.strip():
                task = asyncio.create_task(self.check(answer, stored=stored))
                self._pending.add(task)
                task.add_done_callback(self._pending.discard)
            return False
        return await self.check(answer, stored=stored)

    async def check(self, answer: str, *, stored: bool) -> bool:
        """Whether the reply over-promises: claims a future or stored effect while nothing was stored.
        Never raises — a failed check means 'post unchecked', the fail-open meaning for this gate."""
        if not self.active() or not answer.strip():
            return False
        mode = self.setting("mode")
        if self.over_cap():
            log.info("decision gate=honesty action=unchecked reason=over-daily-cap count=%d", self._count)
            return False
        state = [f'{self.bot_name} wrote: "{answer[:MAX_CHARS]}"']
        result = await self.ask(state)
        if result is None:
            log.info("decision gate=honesty action=unchecked reason=all-models-failed")
            return False
        model, p, ms = result
        claims = p >= self.threshold_for(model)
        mismatch = claims and not stored
        verdict = ("over-promise" if mismatch else "claims-stored" if claims else "clean")
        if mode == "shadow":
            log.info("decision gate=honesty mode=shadow model=%s score=%.2f stored=%s verdict=%s action=unchecked %.0fms",
                     model, p, stored, verdict, ms)
            return False  # measured but never acted on — the log is the whole point
        log.info("decision gate=honesty model=%s score=%.2f verdict=%s action=%s %.0fms",
                 model, p, verdict, "warn" if mismatch else "pass", ms)
        return mismatch
