import asyncio
import sqlite3
import time

import pytest

from sigbot.console import ConsoleError, database_exists, resolve_identity
from sigbot.main import console_pump
from sigbot.models import Message
from sigbot.router import Router
from sigbot.signal_client import recipient_for
from sigbot.store import Store

from tests.fakes import make_cfg

NOW = int(time.time() * 1000)  # console rows the pump admits must be recent: older ones are dropped


async def run_pump_until(store, router, predicate, poll=0.01):
    task = asyncio.create_task(console_pump(store, router, poll=poll))
    try:
        for _ in range(100):
            if predicate():
                break
            await asyncio.sleep(0.01)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


def test_resolve_identity_prefers_operator_and_pairs_number():
    store = Store(":memory:")
    cfg = make_cfg(store=store, dm_allowlist=["+15555550111"])
    cfg.set("operator", "+15555550111")
    store.learn_identity("uuid-alice", "+15555550111")
    assert resolve_identity(store, cfg) == ("uuid-alice", "+15555550111", "uuid-alice")


def test_resolve_identity_single_allowlist_and_refuses_ambiguity():
    store = Store(":memory:")
    cfg = make_cfg(store=store, dm_allowlist=["uuid-alice"])
    assert resolve_identity(store, cfg) == ("uuid-alice", None, "uuid-alice")
    cfg.set("dm_allowlist", ["uuid-alice", "uuid-bob"])
    with pytest.raises(ConsoleError):
        resolve_identity(store, cfg)


def test_console_inbox_timestamps_are_strictly_increasing():
    store = Store(":memory:")
    ts1 = store.console_add("uuid-alice", None, "Alice", "one", ts=1000)
    ts2 = store.console_add("uuid-alice", None, "Alice", "two", ts=1000)
    assert ts2 == ts1 + 1
    assert [r["text"] for r in store.console_pending()] == ["one", "two"]
    store.console_delete(ts1)
    assert [r["text"] for r in store.console_pending()] == ["two"]


@pytest.mark.asyncio
async def test_console_pump_admits_only_the_valid_paired_row_with_its_timer():
    store = Store(":memory:")
    cfg = make_cfg(store=store, dm_allowlist=["uuid-alice"])
    handled = []

    async def handler(msg, chat, text):
        handled.append((msg, chat, text))

    router = Router(cfg, store, handler)
    store.learn_identity("uuid-alice", "+15555550111")
    store.set_timer_seconds("uuid-alice", 3600)
    disallowed_ts = store.console_add("uuid-mallory", None, "Mallory", "not allowed", ts=NOW)
    malformed_ts = store.console_add(None, None, "nobody", "malformed", ts=NOW + 1)
    valid_ts = store.console_add(None, "+15555550111", "Alice", "valid", ts=NOW + 2)
    await run_pump_until(store, router, lambda: bool(handled))
    assert len(handled) == 1
    msg, chat, text = handled[0]
    assert (chat, text) == ("uuid-alice", "valid")
    assert msg.timestamp == valid_ts and msg.sender_uuid == "uuid-alice" and msg.expires_in == 3600
    assert store.get_message(valid_ts, "uuid-alice")["text"] == "valid"
    assert store.get_message(disallowed_ts, "uuid-mallory") is None
    assert store.get_message(malformed_ts, "uuid-alice") is None
    assert store.chat_state("uuid-alice")["timer_seconds"] == 3600
    assert store.console_pending() == []


def test_console_pump_uses_real_router_allowlist():
    store = Store(":memory:")
    cfg = make_cfg(store=store, dm_allowlist=["uuid-bob"])
    router = Router(cfg, store, lambda *args: None)
    msg = Message(timestamp=1, sender_uuid="uuid-mallory", sender_number=None, sender_name="Mallory", text="hi")
    assert router.chat_for(msg) is None


def test_database_exists_rules(tmp_path):
    cfg = make_cfg().cfg
    cfg.db_path = str(tmp_path / "sigbot.db")
    assert not database_exists(cfg)
    Store(cfg.db_path)
    assert database_exists(cfg)


@pytest.mark.asyncio
async def test_console_pump_refuses_a_number_with_multiple_pairings():
    store = Store(":memory:")
    cfg = make_cfg(store=store, dm_allowlist=["uuid-alice"])
    handled = []

    async def handler(msg, chat, text):
        handled.append(text)

    router = Router(cfg, store, handler)
    store.learn_identity("uuid-alice", "+15555550111")
    store.learn_identity("uuid-alice-old", "+15555550111")
    ts = store.console_add(None, "+15555550111", "Alice", "ambiguous", ts=1000)
    await run_pump_until(store, router, lambda: not store.console_pending())
    assert handled == []
    assert store.get_message(ts, "uuid-alice") is None
    assert store.console_pending() == []

    cfg.set("dm_allowlist", ["uuid-alice"])
    cfg.set("operator", "uuid-alice")
    assert resolve_identity(store, cfg) == ("uuid-alice", None, "uuid-alice")


def test_console_clock_survives_draining_and_a_second_store_on_the_same_file(tmp_path):
    path = tmp_path / "sigbot.db"
    first = Store(path)
    ts = first.console_add("uuid-alice", None, "Alice", "one", ts=1000)
    assert first.console_delete(ts)
    first.db.close()
    second = Store(path)
    backward = second.console_add("uuid-alice", None, "Alice", "two", ts=1)
    assert backward > ts
    same = second.console_add("uuid-alice", None, "Alice", "three", ts=ts)
    assert same > backward
    assert [row["text"] for row in second.console_pending()] == ["two", "three"]


@pytest.mark.asyncio
async def test_uuid_phone_snapshot_uses_current_learning_not_stale_queued_number():
    store = Store(":memory:")
    cfg = make_cfg(store=store, dm_allowlist=["uuid-alice"])
    handled = []

    async def handler(msg, chat, text):
        handled.append((msg, chat, text))

    router = Router(cfg, store, handler)
    store.learn_identity("uuid-alice", "+15555550111")
    store.console_add("uuid-alice", "+15555550111", "Alice", "snapshot", ts=NOW)
    store.learn_identity("uuid-alice", "+15555550112")
    await run_pump_until(store, router, lambda: bool(handled))
    assert len(handled) == 1
    msg, chat, text = handled[0]
    assert chat == "uuid-alice" and text == "snapshot"
    assert recipient_for(msg, chat) == "+15555550112"
    assert store.number_for("uuid-alice") == "+15555550112"
    assert store.console_pending() == []


@pytest.mark.asyncio
async def test_console_pump_retries_sqlite_busy_without_losing_order_or_rows(tmp_path, caplog):
    path = tmp_path / "sigbot.db"
    store = Store(path)
    store.db.execute("PRAGMA busy_timeout=0")
    cfg = make_cfg(store=store, dm_allowlist=["uuid-alice"])
    handled = []

    async def handler(msg, chat, text):
        handled.append(text)

    router = Router(cfg, store, handler)
    store.console_add("uuid-alice", None, "Alice", "queued while locked", ts=NOW)
    blocker = sqlite3.connect(path)
    blocker.execute("PRAGMA busy_timeout=0")
    blocker.execute("BEGIN IMMEDIATE")
    caplog.set_level("WARNING", logger="sigbot")
    task = asyncio.create_task(console_pump(store, router, poll=0.01))
    try:
        for _ in range(100):
            if "console inbox is busy; retrying" in caplog.text:
                break
            await asyncio.sleep(0.01)
        assert "console inbox is busy; retrying" in caplog.text
        assert task.done() is False
        assert handled == []
        assert [row["text"] for row in store.console_pending()] == ["queued while locked"]
        blocker.rollback()
        for _ in range(100):
            if handled:
                break
            await asyncio.sleep(0.01)
        assert handled == ["queued while locked"]
        assert store.console_pending() == []
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        blocker.close()
        store.db.close()


@pytest.mark.asyncio
async def test_console_command_row_uses_instant_lane_without_model_call():
    from sigbot.bot import Bot
    from tests.fakes import FakeSignal

    store = Store(":memory:")
    cfg = make_cfg(store=store, dm_allowlist=["uuid-alice"])
    signal = FakeSignal()
    calls = []

    async def responder(msg, chat, text):
        calls.append((msg, chat, text))
        return "model answer"

    router = Router(cfg, store, Bot(cfg, store, signal, responder).handle)
    store.console_add("uuid-alice", None, "Alice", "/help", ts=NOW)
    task = asyncio.create_task(console_pump(store, router, poll=0.01))
    try:
        for _ in range(100):
            if signal.sent:
                break
            await asyncio.sleep(0.01)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert signal.sent and not calls


@pytest.mark.asyncio
async def test_pump_records_a_heartbeat_the_console_reads_as_alive():
    from sigbot.console import PUMP_STALE_SECONDS, pump_alive

    store = Store(":memory:")
    cfg = make_cfg(store=store, dm_allowlist=["uuid-alice"])
    router = Router(cfg, store, lambda *a: None)
    now = time.time() * 1000
    assert store.console_pump_seen() is None and not pump_alive(store, now)  # an old bot never beats
    await run_pump_until(store, router, lambda: store.console_pump_seen() is not None)
    assert pump_alive(store, time.time() * 1000)
    assert not pump_alive(store, time.time() * 1000 + (PUMP_STALE_SECONDS + 1) * 1000)  # a stopped bot goes stale


@pytest.mark.asyncio
async def test_pump_drops_rows_typed_while_no_bot_was_reading(caplog):
    from sigbot.console import CONSOLE_MAX_AGE

    store = Store(":memory:")
    cfg = make_cfg(store=store, dm_allowlist=["uuid-alice"])
    handled = []

    async def handler(msg, chat, text):
        handled.append(text)

    router = Router(cfg, store, handler)
    store.console_add("uuid-alice", None, "Alice", "typed an hour ago", ts=NOW - (CONSOLE_MAX_AGE + 60) * 1000)
    store.console_add("uuid-alice", None, "Alice", "typed just now", ts=NOW)
    caplog.set_level("WARNING", logger="sigbot")
    await run_pump_until(store, router, lambda: bool(handled))
    assert handled == ["typed just now"]
    assert store.console_pending() == []
    assert "dropped a console message typed 11 min ago" in caplog.text
    assert "typed an hour ago" not in caplog.text  # the log never carries typed text
