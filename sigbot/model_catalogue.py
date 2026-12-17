"""Auto-discovered free reply models for /model.

When the default endpoint is OpenRouter and `offer_free_models` is on (the default), the endpoint's
/models catalogue is fetched occasionally and free ordinary text models with tool calling are offered
in /model after the configured ones. The snapshot lives in the settings table (`_meta.reply_catalogue`)
so every process — bot and terminal console — sees the same list; it is scoped to a hash of
llm_base_url (endpoints and keys are never logged) and expires after one hour: an expired snapshot
authorizes nothing. Configured models (`models` in settings) are unaffected by all of this.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from hashlib import sha256

from sigbot.checks import Catalogue, CatalogueEntry
from sigbot.decisions import is_openrouter

log = logging.getLogger(__name__)

KEY = "_meta.reply_catalogue"
MAX_AGE = 3600  # seconds; the periodic refresh runs before this so picks keep working
SAFE_ID = re.compile(r"[A-Za-z0-9/_:.-]{1,180}")
FETCH_TIMEOUT = 5  # seconds; /model must never hang on the catalogue
FAILURE_COOLDOWN = 60  # seconds before a failed fetch is retried on demand
REFRESH_INTERVAL = 50 * 60  # re-fetch before the hour's expiry so active picks keep validating
RETRY_AFTER_FAILURE = 60

UNAVAILABLE = "the free-model list couldn't be refreshed just now; showing the configured models"


def enabled(cfg) -> bool:
    """Discovery only applies to OpenRouter's default endpoint, and the operator can turn it off.
    Legacy test doubles missing the fields count as off."""
    return bool(is_openrouter(getattr(cfg, "llm_base_url", "")) and getattr(cfg, "offer_free_models", False))


def _collides(providers: dict, model: str) -> bool:
    """A first segment naming a configured provider would route there, where the catalogue price and
    capabilities say nothing — such ids are never stored, not even for configured models."""
    name, _, rest = model.partition("/")
    return bool(rest) and name in (providers or {})


def eligible(cfg, e) -> bool:
    """A catalogue entry /model may offer on its own: explicitly free, explicit tool calling, and
    routed to the default endpoint."""
    return e.free is True and e.tools is True and not _collides(getattr(cfg, "providers", None), e.id)


def safe_id(model: str) -> bool:
    """Ids that are safe to store, display and accept: no whitespace or control characters, and never
    purely numeric (a numeric id would collide with /model's numbered picking)."""
    return bool(SAFE_ID.fullmatch(model)) and not model.isdigit()


def _endpoint_hash(base_url: str) -> str:
    return sha256((base_url or "").encode()).hexdigest()


def _compact(e: CatalogueEntry) -> dict:
    return {"id": e.id, "position": e.position, "free": e.free, "tools": e.tools, "images": e.images}


def _configured(cfg) -> set[str]:
    return {m for m in (getattr(cfg, "models", None) or [])} | ({cfg.model} if getattr(cfg, "model", "") else set())


def _snapshot(cfg, *, now: float | None = None) -> dict | None:
    """The stored snapshot if it is valid right now: enabled, same endpoint, younger than an hour.
    Anything else — missing, malformed, disabled, expired — is None, and authorizes nothing."""
    if not enabled(cfg):
        return None
    store = getattr(cfg, "store", None)
    if store is None:
        return None
    try:
        raw = store.read_setting(KEY)
        data = json.loads(raw) if raw else None
    except Exception:
        return None
    if not isinstance(data, dict) or data.get("endpoint") != _endpoint_hash(getattr(cfg, "llm_base_url", "")):
        return None
    try:
        age = (time.time() if now is None else now) - float(data.get("ts", 0))
    except (TypeError, ValueError):
        return None
    return data if 0 <= age < MAX_AGE else None


def entries(cfg, *, now: float | None = None) -> dict[str, CatalogueEntry]:
    """id -> entry from a valid snapshot, still configured or eligible under the live config (providers
    may have changed since the fetch)."""
    data = _snapshot(cfg, now=now)
    if data is None:
        return {}
    providers = getattr(cfg, "providers", None)  # read once: split() needs only this config fact
    configured = _configured(cfg)
    out = {}
    for item in data.get("entries") or []:
        try:
            e = CatalogueEntry(item["id"], int(item.get("position", 0)),
                               free=item.get("free"), tools=item.get("tools"), images=item.get("images"))
        except (KeyError, TypeError, ValueError):
            continue
        if not safe_id(e.id) or _collides(providers, e.id):
            continue
        if e.id in configured or (e.free is True and e.tools is True):
            out[e.id] = e
    return out


def remember(cfg, catalogue: Catalogue) -> bool:
    """Snapshot a successful fetch (even an empty list — that's a valid answer) for the other processes.
    Only configured or eligible entries without provider collisions are stored. False when nothing was
    written — the caller treats that like a fetch failure instead of hammering the database."""
    if catalogue.models is None or not enabled(cfg):
        return False
    try:
        providers = getattr(cfg, "providers", None)  # read once for the whole pass
        configured = _configured(cfg)
        kept = []
        for e in catalogue.entries():
            if not safe_id(e.id) or _collides(providers, e.id):
                continue
            if e.id in configured or (e.free is True and e.tools is True):
                kept.append(_compact(e))
        payload = {"endpoint": _endpoint_hash(getattr(cfg, "llm_base_url", "")),
                   "ts": time.time(), "entries": kept}
        cfg.store.write_setting(KEY, json.dumps(payload))
        return True
    except Exception as e:
        log.warning("couldn't store the free-model catalogue (%s)", type(e).__name__)
        return False


class RefreshState:
    """Per-process fetch coordination: one in-flight refresh at a time, failures back off instead of
    hammering the endpoint on every /model. Constructed once in main and shared with the bot."""

    def __init__(self):
        self.lock = asyncio.Lock()
        self.failed_at = float("-inf")  # monotonic; -inf = never failed


async def refresh(cfg, http, state: RefreshState | None = None, *, force: bool = False) -> str:
    """Fetch the catalogue into the shared snapshot. "" when the list is current (or discovery is off —
    nothing to do); a short operator-facing note when it couldn't be refreshed, never raw errors."""
    if not enabled(cfg):
        return ""
    state = state or RefreshState()
    async with state.lock:
        if not force:
            if _snapshot(cfg) is not None:
                return ""
            if time.monotonic() - state.failed_at < FAILURE_COOLDOWN:
                return UNAVAILABLE
        try:
            async with asyncio.timeout(FETCH_TIMEOUT):
                catalogue = await Catalogue.fetch(http, cfg.llm_base_url, getattr(cfg, "llm_api_key", "") or "")
        except Exception:
            catalogue = Catalogue(cfg.llm_base_url, None, "timeout")
        if catalogue.models is None or not remember(cfg, catalogue):
            state.failed_at = time.monotonic()
            if catalogue.models is None:
                log.warning("couldn't refresh the free-model catalogue")
            return UNAVAILABLE
        state.failed_at = float("-inf")
        return ""


def _snapshot_age(cfg) -> float | None:
    """Age of the stored snapshot in seconds, None when there is none (or it can't be read)."""
    store = getattr(cfg, "store", None)
    try:
        raw = store.read_setting(KEY) if store else None
        data = json.loads(raw) if raw else None
        if isinstance(data, dict) and data.get("endpoint") == _endpoint_hash(getattr(cfg, "llm_base_url", "")):
            return time.time() - float(data.get("ts", 0))
    except Exception:
        pass
    return None


async def refresh_loop(cfg, http, state: RefreshState, *, interval: float = REFRESH_INTERVAL,
                       retry: float = RETRY_AFTER_FAILURE, sleep=asyncio.sleep) -> None:
    """Keep the snapshot younger than its one-hour expiry so active picks keep validating. A still-fresh
    snapshot is only waited out; a failure is retried soon; if the snapshot still expires the offered
    list fails closed to configured models. Nothing here may ever crash the bot."""
    while True:
        try:
            age = _snapshot_age(cfg)
            if age is not None and age < interval:
                await sleep(interval - age)  # fresh enough: wake when it's time, no fetch at all
                continue
            note = await refresh(cfg, http, state, force=True)
            await sleep(retry if note else interval)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning("free-model refresh loop hit an unexpected error; retrying in a minute")
            await sleep(retry)
