"""The one client for OpenRouter's Decisions API (alpha). Every decision-model call in the system
goes through this module — the reply gate, the honesty check, future gates — so the alpha
endpoint's schema changes have exactly one home.

The Decisions API exists only on OpenRouter. On any other LLM_BASE_URL there is no decisions URL,
the client is unavailable, and no request is ever sent: the reply text and the bearer key never
leave for an endpoint that doesn't offer the API.

Nothing here logs message content: a decision is reported as gate, model, score, action,
milliseconds — never what was decided about.
"""
from __future__ import annotations

import time
from urllib.parse import urlsplit

import httpx

MAX_CHARS = 1000  # of any single text part in the state, as in the reply gate


def is_openrouter(llm_base_url: str) -> bool:
    """Whether the URL points at OpenRouter, the only provider with a Decisions API."""
    host = (urlsplit(llm_base_url or "").hostname or "").lower()
    return host == "openrouter.ai" or host.endswith(".openrouter.ai")


def decisions_url(llm_base_url: str) -> str:
    """OpenRouter's Decisions API sits next to /v1: https://openrouter.ai/api/v1 -> …/api/alpha/decisions.
    "" for any other endpoint: decisions are unavailable there."""
    if not is_openrouter(llm_base_url):
        return ""
    return llm_base_url.rstrip("/").removesuffix("/v1") + "/alpha/decisions"


def decisions_available(cfg) -> bool:
    """Whether this deployment can ask decision models at all (LLM_BASE_URL is OpenRouter)."""
    return is_openrouter(getattr(cfg, "llm_base_url", "") or "")


class DecisionClient:
    """One typed question at a time. Returns None on any failure — callers decide what a failure
    means for their gate (the reply gate fails open). With no URL the client is unavailable and
    never sends anything."""

    def __init__(self, http: httpx.AsyncClient, url: str, api_key: str):
        self.http, self.url, self.api_key = http, url, api_key

    @property
    def available(self) -> bool:
        return bool(self.url)

    async def noul(self, model: str, state: list, instructions: str, timeout: float = 3.0) -> tuple[float, float] | None:
        """(yes-probability, elapsed ms), or None when the call failed or decisions are unavailable.
        State texts are cut at MAX_CHARS."""
        if not self.available:
            return None
        cut = [s[:MAX_CHARS] if isinstance(s, str) else s for s in state]
        body = {"model": model, "state": cut,
                "questions": {"q": {"type": "noul", "instructions": instructions}}}
        started = time.monotonic()
        try:
            r = await self.http.post(self.url, json=body, timeout=timeout,
                                     headers={"Authorization": f"Bearer {self.api_key}"})
            r.raise_for_status()
            p = float(r.json()["answers"]["q"]["noul"])
        except Exception:
            return None
        return p, (time.monotonic() - started) * 1000
