"""Per-chat model choices made with /model (see Bot.model_command).

Each kind has a list of what /model may pick: `models` (replies and photos), `think_models` (think_hard:
an id with a slash runs in-process — a configured provider's prefix goes to that provider, anything else to
LLM_BASE_URL — and a bare name goes to the thinker container when THINK_URL is set, else to LLM_BASE_URL)
and `voice_models` (voice replies). A choice only counts while its model is still on the list, so taking a
model off sends the chats that picked it back to the default.
"""
from __future__ import annotations

import re

from sigbot import model_catalogue
from sigbot.checks import model_sort_key
from sigbot.config import Config
from sigbot.store import Store

# Model names the thinker accepts (the same pattern as MODEL_NAME in thinker/server.py).
THINK_MODEL_NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")


def thinker_configured(settings) -> bool:
    """think_hard can run at all: a thinker container (THINK_URL) or think_models, which run in-process
    when there is no container."""
    return bool(getattr(settings, "think_url", "")) or bool(settings.get("think_models"))


def offered(cfg: Config, kind: str) -> list[str]:
    """What /model may pick for `kind`, in config order; an empty list means no choice. For "chat" the
    configured models come first, then eligible free OpenRouter models from the shared catalogue
    snapshot (newest snapshot wins ordering by model_sort_key; ids the operator configured always win
    over a colliding catalogue id)."""
    if kind == "chat":
        base = list(cfg.models)
        seen = {m.casefold() for m in base}
        extras = sorted(
            (e for e in model_catalogue.entries(cfg).values()
             if model_catalogue.eligible(cfg, e) and e.id.casefold() not in seen),
            key=model_sort_key)
        for e in extras:
            if e.id.casefold() not in seen:
                seen.add(e.id.casefold())
                base.append(e.id)
        return base
    if kind == "think":
        return list(cfg.think_models)
    return [m["model"] for m in cfg.voice_models]


def choice(cfg: Config, store: Store, chat: str | None, kind: str) -> str | None:
    """The model this chat picked for `kind`, if it's still offered."""
    picked = store.chat_models(chat).get(kind) if chat else None
    return picked if picked and picked in offered(cfg, kind) else None


def ignores_photos(cfg: Config, model: str) -> bool:
    """A chat that picks `model` ignores photos because of it: it's text-only, it isn't the default, and no
    vision_model is set (one would see the photos for it; "none" turns them off for every chat anyway).
    A discovered free model counts as text-only unless the catalogue explicitly says it sees images."""
    if model == cfg.model or cfg.vision_model:
        return False
    if model in cfg.text_only_models:
        return True
    if model in (cfg.models or []):
        return False
    entry = model_catalogue.entries(cfg).get(model)
    return entry is not None and entry.images is not True


def chat_models(cfg: Config, store: Store, chat: str | None) -> tuple[str, str]:
    """(model, vision_model) for a chat. A picked model keeps config's vision_model when one is set; else it
    handles photos itself (""), or drops them ("none") when it's text-only. Picking the default changes nothing."""
    picked = choice(cfg, store, chat, "chat")
    if not picked or picked == cfg.model:
        return cfg.model, cfg.vision_model
    return picked, cfg.vision_model or ("none" if ignores_photos(cfg, picked) else "")


def text_only_pick(cfg: Config, store: Store, chat: str | None) -> str | None:
    """The text-only model this chat picked, if it ignores photos because of it."""
    picked = choice(cfg, store, chat, "chat")
    return picked if picked and ignores_photos(cfg, picked) else None


def think_model(cfg: Config, store: Store, chat: str | None) -> str | None:
    """The think_hard model for a chat: its pick, else the first of think_models, else None (the thinker's
    own default)."""
    return choice(cfg, store, chat, "think") or next(iter(cfg.think_models), None)
