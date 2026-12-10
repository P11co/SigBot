"""Should the bot answer a reply to one of its messages that doesn't @mention it? Asked of a decision
model on OpenRouter's Decisions API, which returns a yes-probability instead of text. @mentions never
come here; they're always answered.

Off unless configured: with no decider model, mode off, or an LLM_BASE_URL that isn't OpenRouter,
every reply is answered with no call at all.

Failure policy: fail open — someone who replied to the bot most likely meant it. A dead endpoint,
an exhausted daily cap or an unknown error all answer rather than skip. Thresholds are per model:
a fallback decider never inherits the primary's.
"""
from __future__ import annotations

import logging

from sigbot.decisions import MAX_CHARS
from sigbot.deciders import Decider

log = logging.getLogger(__name__)

QUESTION = (
    "Should {name} (the AI assistant in this group chat) answer this reply? Yes if it answers {name}'s question, "
    "asks {name} something, or asks it to do something. No if it's only a reaction (laughing, thanks, ok, emoji) "
    "or talks to other people in the group."
)


class ReplyGate(Decider):
    """The registry's first entry. Inactive (no model, mode off, no Decisions API) answers everything
    without a call; shadow measures and answers everything anyway; live acts on the verdict."""

    name = "reply_gate"
    log_label = "reply"
    question = QUESTION

    async def should_answer(self, bot_text: str, sender: str, reply: str) -> bool:
        if not self.active():
            return True  # no decider call at all — every reply to the bot gets an answer
        mode = self.setting("mode")
        if self.over_cap():
            log.info("decision gate=reply action=answer reason=over-daily-cap count=%d", self._count)
            return True
        state = [f'{self.bot_name} wrote: "{bot_text[:MAX_CHARS]}"',
                 f'{sender} replied to that message: "{reply[:MAX_CHARS]}"']
        result = await self.ask(state)
        if result is None:
            log.info("decision gate=reply action=answer reason=all-models-failed")
            return True
        model, p, ms = result
        verdict = p >= self.threshold_for(model)
        if mode == "shadow":
            log.info("decision gate=reply mode=shadow model=%s score=%.2f verdict=%s action=answer %.0fms",
                     model, p, "answer" if verdict else "skip", ms)
            return True  # measured but never acted on
        log.info("decision gate=reply model=%s score=%.2f action=%s %.0fms",
                 model, p, "answer" if verdict else "skip", ms)
        return verdict
