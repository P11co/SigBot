"""Pure core for the terminal operator console: identity resolution and database opening rules."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from sigbot.store import Store


# The bot's console pump records a heartbeat at most every PUMP_BEAT_SECONDS (one small write; the Pi's
# SD card need not take one a second). The console treats a heartbeat older than PUMP_STALE_SECONDS as
# no bot reading, and a queued row older than CONSOLE_MAX_AGE seconds is dropped, never answered late.
PUMP_BEAT_SECONDS = 5
PUMP_STALE_SECONDS = 20
CONSOLE_MAX_AGE = 600


def pump_alive(store: Store, now_ms: float) -> bool:
    """Whether a running bot's console pump has read console_inbox recently."""
    seen = store.console_pump_seen()
    return seen is not None and now_ms - seen <= PUMP_STALE_SECONDS * 1000


class ConsoleError(RuntimeError):
    """The console cannot decide which operator DM it is linked to."""


def database_busy(exc: sqlite3.OperationalError) -> bool:
    """Whether one SQLite operational failure is ordinary lock contention worth retrying."""
    return (getattr(exc, "sqlite_errorcode", 0) & 0xFF) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


def _looks_like_number(value: str) -> bool:
    return value.startswith("+") or value.isdigit()


def resolve_sender(store: Store, uuid: str | None, number: str | None) -> tuple[str | None, str | None]:
    """Resolve one sender identity without guessing between multiple UUIDs for the same number."""
    if uuid:
        # A queued phone number is a snapshot; never let it supersede a learned pairing.
        current = store.number_for(uuid)
        return uuid, current if current and store.uuids_for_number(current) == [uuid] else None
    if not number:
        raise ConsoleError("no console sender identity")
    matches = store.uuids_for_number(number)
    if len(matches) > 1:
        raise ConsoleError("multiple Signal UUIDs are known for the console number; set operator to the UUID")
    return (matches[0] if matches else None), number


def resolve_identity(store: Store, cfg) -> tuple[str | None, str | None, str]:
    """Resolve the operator DM as (sender_uuid, sender_number, chat_key).

    The operator setting wins when it is on dm_allowlist; otherwise exactly one allowlist entry is
    used. A phone number resolves to its learned UUID when exactly one pairing exists, so console
    messages land in the same UUID-keyed thread as phone messages. Without a pairing the thread is
    keyed by the number until the operator DMs the bot once from their phone.
    """
    allowlist = list(cfg.get("dm_allowlist") if hasattr(cfg, "get") else getattr(cfg, "dm_allowlist", []))
    operator = cfg.get("operator") if hasattr(cfg, "get") else getattr(cfg, "operator", "")
    hint = operator if operator in allowlist else (allowlist[0] if len(allowlist) == 1 else "")
    if not hint:
        raise ConsoleError("set the operator setting (or configure exactly one dm_allowlist entry)")
    uuid, number = resolve_sender(store, None, hint) if _looks_like_number(hint) else resolve_sender(store, hint, None)
    chat = uuid or number
    assert chat is not None
    return uuid, number, chat


def database_exists(cfg) -> bool:
    """Whether the configured database file exists; `:memory:` is only for tests and counts as existing."""
    return cfg.db_path == ":memory:" or Path(cfg.db_path).is_file()
