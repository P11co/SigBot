"""Chat citizenship: exact membership, the removal lifecycle, archive-before-erasure, and the schema guard that keeps erasure complete
as the schema grows. All people and groups are invented."""
import asyncio
import sqlite3
import time

import pytest

from sigbot import groups as gl
from sigbot.groups import reconcile
from sigbot.store import Store


class FakeSignal:
    def __init__(self, groups):
        self._groups = groups

    async def groups(self):
        return self._groups

    async def group_member_names(self, gid):
        return {}


def cfg(store, group_ids=("G1", "G2")):
    from fakes import make_cfg
    return make_cfg(store, group_id="", group_ids=list(group_ids))  # bot is uuid-bot/+15555550100 in every fake


def run(coro):
    return asyncio.run(coro)


# --- exact membership and removal detection ---

def test_reconcile_learns_and_replaces_membership_exactly(store):
    c = cfg(store)
    sig = FakeSignal([
        {"internal_id": "G1", "name": "One", "members": ["uuid-bot", "u1", "u2"]},
        {"internal_id": "G2", "name": "Two", "members": ["+15555550100", "u3"]},
    ])
    out = run(reconcile(c, store, sig, 1000))
    assert sorted(out.seen) == ["G1", "G2"]
    assert store.chat_state("G1")["first_seen_at"] == 1000
    # u2 leaves: the exact list replaces, never just grows
    sig._groups[0]["members"] = ["uuid-bot", "u1"]
    run(reconcile(c, store, sig, 2000))
    assert c.group_members["G1"] == ["u1"]


def test_member_numbers_normalise_to_uuids(store):
    c = cfg(store)
    store.learn_identity("uuid-ada", "+810000")
    sig = FakeSignal([{"internal_id": "G1", "name": "One",
                       "members": ["+15555550100", "+810000"]}])  # both listed by number
    run(reconcile(c, store, sig, 1000))
    assert c.group_members["G1"] == ["uuid-ada"]  # the uuid reminders already store


def test_removal_needs_two_consecutive_sightings(store):
    c = cfg(store)
    sig = FakeSignal([{"internal_id": "G1", "name": "One", "members": ["uuid-bot"]}])
    run(reconcile(c, store, sig, 1000))
    sig._groups = []
    # empty list is never authoritative once groups were known
    assert run(reconcile(c, store, sig, 2000)) is None
    assert store.chat_state("G1")["state"] == "active"


def test_one_flapping_sighting_then_absence_confirms(store):
    c = cfg(store, group_ids=("G1",))
    sig = FakeSignal([{"internal_id": "G1", "name": "One", "members": ["uuid-bot"]},
                      {"internal_id": "other", "name": "x", "members": ["uuid-bot"]}])
    run(reconcile(c, store, sig, 1000))
    sig._groups = [{"internal_id": "other", "name": "x", "members": ["uuid-bot"]}]
    out = run(reconcile(c, store, sig, 2000))
    assert out.pending == ["G1"] and not out.removals
    # one re-sighting resets the count — a partial read can't stamp removal
    sig._groups.append({"internal_id": "G1", "name": "One", "members": ["uuid-bot"]})
    run(reconcile(c, store, sig, 2500))
    sig._groups = [{"internal_id": "other", "name": "x", "members": ["uuid-bot"]}]
    assert run(reconcile(c, store, sig, 3000)).pending == ["G1"]
    assert run(reconcile(c, store, sig, 4000)).removals == ["G1"]
    st = store.chat_state("G1")
    assert st["state"] == "removed" and st["removed_at"] == 4000


def test_never_seen_group_is_not_a_removal(store):
    c = cfg(store, group_ids=("G1",))
    sig = FakeSignal([{"internal_id": "other", "name": "x", "members": ["uuid-bot"]}])
    out = run(reconcile(c, store, sig, 1000))
    assert out.never_seen == ["G1"] and not out.removals and not out.pending


def test_return_cancels_and_reborn_resets(store):
    c = cfg(store, group_ids=("G1",))
    sig = FakeSignal([{"internal_id": "G1", "name": "One", "members": ["uuid-bot"]}])
    run(reconcile(c, store, sig, 1000))
    sig._groups = [{"internal_id": "other", "name": "x", "members": ["uuid-bot"]}]
    run(reconcile(c, store, sig, 2000))
    run(reconcile(c, store, sig, 3000))
    assert store.chat_state("G1")["state"] == "removed"
    sig._groups.append({"internal_id": "G1", "name": "One", "members": ["uuid-bot"]})
    assert run(reconcile(c, store, sig, 4000)).returned == ["G1"]
    assert store.chat_state("G1")["state"] == "active"
    # after gone, re-adding starts a genuinely new lifecycle
    store.mark_erasing("G1")
    store.mark_gone("G1")
    assert run(reconcile(c, store, sig, 5000)).reborn == ["G1"]
    st = store.chat_state("G1")
    assert st["state"] == "active" and st["first_seen_at"] == 5000 and st["notice_sent_at"] == 0


# --- erasure completeness ---

def test_every_chat_column_table_is_in_the_erase_list(store):
    """The schema-growth guard: a new table carrying chat-scoped content must join
    ERASE_CHAT_TABLES (or this test is updated with the reason it is exempt)."""
    exempt = {"chat_state", "chat_folders",  # the markers: they die last, in finish_erasure
              "links",                        # its group column is group_chat, erased separately
              "settings", "schema_version",   # deployment-global, never chat content
              "sqlite_sequence"}
    tables = {r[0] for r in store.db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    for table in tables:
        cols = {r[1] for r in store.db.execute(f"PRAGMA table_info({table})")}
        if "chat" in cols:
            assert table in gl.ERASE_CHAT_TABLES or table in exempt, \
                f"{table} has a chat column but is neither erased nor exempt"


def test_erasure_reaches_everything(store, memory, tmp_path):
    chat = "G1"
    store.add_message(ts=1, chat=chat, sender="u1", sender_name="Ada", text="hi")
    store.add_reminder(creator="u1", chat=chat, due=1, text="water the plants")
    memory.folder(chat, label="test group")
    memory.write(chat, "MEMORY.md", "invented note")
    store.mark_first_seen(chat, 100)
    counts = gl.erase_chat_data(store, chat)
    assert counts["messages"] == 1 and counts["reminders"] == 1
    assert store.get_message(1, chat) is None
    removed = gl.erase_chat_files(store, memory.root, chat)
    assert removed["memory_folder"] is True
    assert not memory.has_folder(chat)


def test_archive_is_verified_before_anything_dies(store, memory, tmp_path):
    chat = "G1"
    store.add_message(ts=1, chat=chat, sender="u1", sender_name="Ada", text="hi")
    memory.folder(chat, label="test group")
    memory.write(chat, "MEMORY.md", "invented note")
    store.mark_first_seen(chat, 100)
    dest = gl.archive_chat(store, memory.root, chat, tmp_path / "archive", 200)
    import json
    meta = json.loads((dest / "meta.json").read_text())
    assert meta["archive_schema"] == 1 and meta["memory_files"] >= 1
    dump = json.loads((dest / "dump.json").read_text())
    assert dump["messages"][0]["text"] == "hi"
    assert "invented note" in (dest / "memory" / "MEMORY.md").read_text()
    # nothing was erased by archiving — only the operator's erase or the sweep may do that
    assert store.get_message(1, chat) is not None


def test_a_failed_archive_erases_nothing(store, memory, tmp_path):
    chat = "G1"
    store.add_message(ts=1, chat=chat, sender="u1", sender_name="Ada", text="hi")
    store.mark_first_seen(chat, 100)
    blocked = tmp_path / "blocked"
    blocked.write_text("a file, not a directory")  # mkdir inside it must fail
    with pytest.raises(Exception):
        gl.archive_chat(store, memory.root, chat, blocked / "archive", 200)
    assert store.get_message(1, chat) is not None  # the live copy survives a failed copy


# --- the sweep ---

def test_sweep_erases_after_grace_and_never_before(store, memory, tmp_path):
    chat = "G1"
    store.add_message(ts=1, chat=chat, sender="u1", sender_name="Ada", text="hi")
    memory.folder(chat, label="test group")
    store.mark_first_seen(chat, 100)
    store.note_absent(chat, 200)
    store.note_absent(chat, 300)  # removed at 300
    assert gl.due_for_erasure(store, 300 + gl.GRACE_SECONDS - 1) == []
    assert gl.due_for_erasure(store, 300 + gl.GRACE_SECONDS) == [chat]
    gl.finish_erasure(store, memory.root, chat)
    assert store.chat_state(chat)["state"] == "gone"
    assert store.get_message(1, chat) is None
    assert gl.due_for_erasure(store, 300 + gl.GRACE_SECONDS + 1) == []  # gone is never re-finished


def test_interrupted_erasure_is_finished_by_the_sweep(store, memory):
    chat = "G1"
    store.add_message(ts=1, chat=chat, sender="u1", sender_name="Ada", text="hi")
    memory.folder(chat, label="test group")
    store.mark_first_seen(chat, 100)
    store.note_absent(chat, 200)
    store.note_absent(chat, 300)
    store.mark_erasing(chat)  # crash window: state stuck mid-erasure, no deadline applies
    assert gl.due_for_erasure(store, 400) == [chat]  # erasing is always due, grace irrelevant


# --- migration ---

def test_migration_backfills_existing_groups_as_seen_and_notified(tmp_path):
    db_path = tmp_path / "sigbot.db"
    db = sqlite3.connect(db_path)
    db.execute("""CREATE TABLE messages (ts INTEGER, chat TEXT, sender TEXT, sender_name TEXT,
                   text TEXT, is_bot INTEGER, attachments TEXT, previews TEXT, deleted INTEGER)""")
    db.execute("INSERT INTO messages VALUES (1, 'G1', 'u1', 'Ada', 'hi', 0, '[]', '[]', 0)")
    db.execute("CREATE TABLE schema_version (version INTEGER)")
    db.execute("INSERT INTO schema_version VALUES (1)")
    db.commit()
    db.close()
    store = Store(db_path)  # migrations run here
    st = store.chat_state("G1")
    assert st["first_seen_at"] > 0 and st["notice_sent_at"] > 0  # no stock notice to existing groups


def test_removal_notice_leaves_backup_copies_to_the_operators_own_retention():
    from sigbot.groups import removal_notice
    from sigbot.store import Store

    text = removal_notice(Store(":memory:"), "G==", 0, 7 * 86400)
    assert text.endswith("What it cannot reach: copies in any backups you keep — those stay until "
                         "your own retention removes them.")
