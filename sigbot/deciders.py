"""The machinery every judgment primitive runs on: a decider is a written question fixed in code, a
model with per-model thresholds plus a fallback that never inherits them, a date-counted daily cap,
and a mode (off / shadow / live) whose meaning each gate defines for itself. What a gate does with
the verdict — skip a reply, append a line — is the gate's own business.

Every knob is a runtime setting (decider.<name>.*), read per call, so /admin changes apply without
a restart. A decider is active only when its model is set, its mode isn't off, and the deployment
can reach OpenRouter's Decisions API (LLM_BASE_URL is OpenRouter). An inactive decider makes no
call, counts nothing against its cap and logs nothing: the gate behaves as unconfigured.
Fail-open meaning is per gate: the reply gate answers, the honesty check posts unchecked.
"""
from __future__ import annotations

import logging
from datetime import date

from sigbot.decisions import decisions_available

log = logging.getLogger(__name__)

NAMES = ("reply_gate", "honesty")  # every decider in the registry, by settings namespace


def configured(cfg, name: str) -> bool:
    """The operator asked for this decider: a model is set and the mode isn't off."""
    return bool(cfg.get(f"decider.{name}.model")) and cfg.get(f"decider.{name}.mode") != "off"


def decider_active(cfg, name: str) -> bool:
    """Configured AND the deployment can reach the Decisions API — what /privacy and the prompt use."""
    return configured(cfg, name) and decisions_available(cfg)


def startup_warning(cfg) -> str:
    """One warning when deciders are configured on an endpoint without the Decisions API, else ""."""
    if decisions_available(cfg):
        return ""
    names = [name for name in NAMES if configured(cfg, name)]
    if not names:
        return ""
    return (f"decider model configured for {', '.join(names)}, but deciders need OpenRouter's Decisions API "
            "and LLM_BASE_URL is not OpenRouter — no decision requests are sent; those gates act as unconfigured")


class Decider:
    name = ""       # the settings namespace suffix: decider.<name>.*
    log_label = ""  # the gate= label in decision lines — defaults to name; the reply gate's is "reply"
    question = ""   # fixed in code, {name} = the bot's configured name — editing it invalidates thresholds

    def __init__(self, client, cfg, timeout: float = 3.0):
        self.client, self.cfg, self.timeout = client, cfg, timeout
        self._count_date, self._count = date.today(), 0

    def setting(self, knob: str):
        return self.cfg.get(f"decider.{self.name}.{knob}")

    @property
    def bot_name(self) -> str:
        return getattr(self.cfg, "bot_name", "") or "the assistant"

    def question_text(self) -> str:
        return self.question.format(name=self.bot_name)

    def active(self) -> bool:
        """Model set, mode not off, and a client that can reach the Decisions API."""
        return configured(self.cfg, self.name) and self.client is not None \
            and getattr(self.client, "available", True)

    def threshold_for(self, model: str) -> float:
        return self.setting("thresholds").get(model, self.setting("threshold"))

    def over_cap(self) -> bool:
        """True when today's allowance is spent; a False answer has already counted one call."""
        today = date.today()
        if today != self._count_date:
            self._count_date, self._count = today, 0
        if self._count >= self.setting("daily_cap"):
            return True
        self._count += 1
        return False

    async def ask(self, state: list) -> tuple[str, float, float] | None:
        """(model, yes-probability, ms) from the first model that answers, fallback after failure —
        or None when every model failed, which the gate translates into its own fail-open meaning."""
        models = (self.setting("model"), self.setting("fallback_model"))
        for model in [m for m in models if m]:
            result = await self.client.noul(model, state, self.question_text(), timeout=self.timeout)
            if result is None:
                log.info("decision gate=%s model=%s action=retry-fallback reason=call-failed", self.log_label or self.name, model)
                continue
            p, ms = result
            return model, p, ms
        return None
