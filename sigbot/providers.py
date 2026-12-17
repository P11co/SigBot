"""Models from more than one provider.

config.yaml's `providers` names extra OpenAI-compatible endpoints. The rule: a model id whose first
segment names a configured provider goes to that provider, without the prefix; every other id goes to
LLM_BASE_URL. The ids stay prefixed everywhere else (config, /model, the store). For example, with
    providers:
      nim: {base_url: "https://integrate.api.nvidia.com/v1", key_env: NVIDIA_API_KEY}
"nim/nvidia/nemotron-…" is sent to NVIDIA NIM as "nvidia/nemotron-…".

Endpoints differ in the request fields they accept, and every model call passes through here, so this is
where a request is adjusted for the endpoint it goes to (see `adapt`):
- `reasoning` in extra_body goes only to endpoints that understand it: OpenRouter, and NVIDIA NIM
  (verified against nemotron-3-ultra — without the toggle, reasoning models can burn a small token
  budget thinking and return no content at all). OpenAI rejects unknown fields outright. Some NIM
  models still 400 the field (step-5-preview does): a 400 carrying it gets one retry without it,
  and a model proven that way is sent without it from then on.
- OpenAI's reasoning models refuse `max_tokens` and want `max_completion_tokens`. OpenAI's own endpoints
  always get the new name; any other endpoint that asks for it in a 400 gets it on a retry, and from then
  on for that model.
"""
from __future__ import annotations

import logging
from collections.abc import Mapping
from urllib.parse import urlsplit
from types import SimpleNamespace

from openai import APIStatusError, AsyncOpenAI, BadRequestError

from sigbot.config import Config
from sigbot.decisions import is_openrouter

log = logging.getLogger(__name__)

REASONING_EXTRA = ("reasoning",)  # endpoint-specific extras, kept only where keeps_reasoning() holds


def is_openai(base_url: str) -> bool:
    """OpenAI's own API or Azure OpenAI: endpoints that take max_completion_tokens for every model."""
    host = (urlsplit(base_url or "").hostname or "").lower()
    return host == "api.openai.com" or host.endswith(".openai.azure.com")


def keeps_reasoning(base_url: str) -> bool:
    """Endpoints that understand the reasoning toggle in extra_body: OpenRouter, and NVIDIA NIM
    (nemotron-3-ultra honors {"reasoning": {"enabled": false}} — without it a reasoning model can
    spend a small token budget thinking and return no content)."""
    host = (urlsplit(base_url or "").hostname or "").lower()
    return is_openrouter(base_url) or host == "integrate.api.nvidia.com"


def adapt(base_url: str, kwargs: dict, completion_tokens: bool = False) -> dict:
    """The request fields `base_url`'s endpoint accepts. `completion_tokens` sends max_completion_tokens
    instead of max_tokens (always on OpenAI's own endpoints)."""
    out = dict(kwargs)
    extra = out.get("extra_body")
    if isinstance(extra, dict) and not keeps_reasoning(base_url):
        extra = {k: v for k, v in extra.items() if k not in REASONING_EXTRA}
        if extra:
            out["extra_body"] = extra
        else:
            out.pop("extra_body")
    if (completion_tokens or is_openai(base_url)) and "max_tokens" in out:
        out["max_completion_tokens"] = out.pop("max_tokens")
    return out


def wants_completion_tokens(e: APIStatusError) -> bool:
    """A 400 that refuses max_tokens and names max_completion_tokens instead."""
    return isinstance(e, BadRequestError) and "max_completion_tokens" in error_message(e)


def without_reasoning(kwargs: dict) -> dict:
    """The request with reasoning-related extras dropped — for endpoints that reject the field."""
    out = dict(kwargs)
    extra = out.get("extra_body")
    if isinstance(extra, dict) and "reasoning" in extra:
        extra = {k: v for k, v in extra.items() if k != "reasoning"}
        if extra:
            out["extra_body"] = extra
        else:
            out.pop("extra_body")
    return out


def error_message(e: APIStatusError) -> str:
    """The provider's short error message, capped for logs."""
    body = getattr(e, "body", None)
    message = ""
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict):
            message = str(error.get("message") or "")
        elif error:
            message = str(error)
    if not message:
        try:
            error = e.response.json().get("error")
            message = str(error.get("message") if isinstance(error, dict) else error or "")
        except Exception:
            message = str(e)
    return message[:200]


def split(cfg: Config, model: str) -> tuple[str | None, str]:
    """(provider name, the id that provider knows) — (None, model) for llm_base_url."""
    name, _, rest = model.partition("/")
    return (name, rest) if rest and name in cfg.providers else (None, model)


class ProviderLLM:
    """Stands in for AsyncOpenAI: chat.completions.create goes to the model's provider; audio (voice
    replies) stays on llm_base_url."""

    def __init__(self, cfg: Config, default, clients: Mapping[str, object]):
        self.cfg, self.default, self.clients = cfg, default, dict(clients)
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))
        self.audio = default.audio
        self._completion_tokens: set[tuple[str | None, str]] = set()  # (provider, model) that refused max_tokens
        self._no_reasoning: set[tuple[str | None, str]] = set()  # (provider, model) that 400s the reasoning field

    def base_url(self, name: str | None) -> str:
        return (self.cfg.providers.get(name) or {}).get("base_url", "") if name else self.cfg.llm_base_url

    async def _create(self, *, model: str, **kwargs):
        name, real = split(self.cfg, model)
        client = self.clients[name] if name else self.default
        url = self.base_url(name)
        if (name, real) in self._no_reasoning:
            kwargs = without_reasoning(kwargs)
        request = adapt(url, kwargs, (name, real) in self._completion_tokens)
        try:
            try:
                return await client.chat.completions.create(model=real, **request)
            except APIStatusError as e:
                if "max_tokens" in request and wants_completion_tokens(e):
                    log.info("llm %s: asks for max_completion_tokens; sending that from now on", real)
                    self._completion_tokens.add((name, real))
                    return await client.chat.completions.create(model=real, **adapt(url, kwargs, True))
                if (isinstance(e, BadRequestError) and not is_openrouter(url)
                        and "reasoning" in (request.get("extra_body") or {})):
                    log.info("llm %s: 400 with the reasoning field; retrying without it", real)
                    try:
                        out = await client.chat.completions.create(
                            model=real, **adapt(url, without_reasoning(kwargs),
                                                (name, real) in self._completion_tokens))
                    except APIStatusError:
                        raise e  # the reasoning field wasn't the problem — keep the first error
                    self._no_reasoning.add((name, real))  # proven: remember it for later calls
                    return out
                raise
        except APIStatusError as e:
            provider = name or urlsplit(self.cfg.llm_base_url).netloc or "default"
            log.warning("llm %s/%s failed (%d): %s", provider, real, e.status_code, error_message(e))
            raise


def build_llm(cfg: Config, env: Mapping[str, str], **client_args) -> ProviderLLM:
    """Clients for llm_base_url and every provider; a provider whose key isn't set is a config error."""
    clients = {}
    for name, p in cfg.providers.items():
        if not (key := env.get(p.get("key_env", ""))):
            raise ValueError(f"provider {name}: set {p.get('key_env') or 'key_env'} in .env")
        clients[name] = AsyncOpenAI(base_url=p["base_url"], api_key=key, **client_args)
    default = AsyncOpenAI(base_url=cfg.llm_base_url, api_key=cfg.llm_api_key, **client_args)
    return ProviderLLM(cfg, default, clients)
