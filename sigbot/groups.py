"""The group directory and removal lifecycle: exact membership
reconciliation and removal detection, as one testable unit outside main.py's wiring.

Reconciliation reads the local signal-cli group list — free, no network cost beyond localhost —
and treats only successful reads as authoritative. Removal is never a single observation:
two consecutive consistent sightings are required, and an empty group list is not authoritative
when the bot was known to be in groups before (signal-api still loading after a watchdog restart
looks exactly like "kicked from everywhere").
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)


@dataclass
class ReconcileOutcome:
    seen: list[str] = field(default_factory=list)       # first time ever confirmed in this group
    returned: list[str] = field(default_factory=list)   # removal cancelled — bot is back
    reborn: list[str] = field(default_factory=list)     # re-added after full erasure: new lifecycle
    removals: list[str] = field(default_factory=list)   # newly confirmed removals (operator must hear)
    pending: list[str] = field(default_factory=list)    # first absence sighting, unconfirmed
    never_seen: list[str] = field(default_factory=list) # configured but the bot isn't in them


def handle_of(chat: str) -> str:
    """The six-character digest already used in memory folder names — the operator-facing handle."""
    import hashlib
    return hashlib.sha256(chat.encode()).hexdigest()[:6]


async def reconcile(cfg, store, signal, now: int, learn_names: bool = True) -> ReconcileOutcome | None:
    """Exact reconciliation of every served group. None when the API read failed or is not
    authoritative — failures and loading states change nothing."""
    try:
        groups = {g["internal_id"]: g for g in await signal.groups()}
    except Exception as e:
        log.warning("group reconciliation failed (%s); state unchanged", type(e).__name__)
        return None
    served = list(cfg.group_ids)
    if not groups and any(store.chat_state(g)["first_seen_at"] for g in served):
        log.warning("groups list is empty but the bot was in groups before; treating as not authoritative")
        return None

    number_to_uuid = store.identity_map()
    out = ReconcileOutcome()
    for gid in served:
        group = groups.get(gid)
        members = [number_to_uuid.get(m, m) for m in (group or {}).get("members", []) or []]
        present = group is not None and (not members or any(cfg.is_bot(m) for m in members))
        if present:
            if group.get("name"):
                cfg.group_names[gid] = group["name"]
            cfg.group_members[gid] = [m for m in members if not cfg.is_bot(m)]
            if learn_names:
                try:
                    for member_id, (given, last) in (await signal.group_member_names(gid)).items():
                        if not cfg.is_bot(member_id):
                            cfg.add_member(member_id, given, last)
                except Exception:
                    log.debug("couldn't read member names for one group", exc_info=True)
            what = store.note_present(gid, now)
            bucket = {"seen": out.seen, "returned": out.returned, "reborn": out.reborn}.get(what)
            if bucket is not None:
                bucket.append(gid)
            continue
        st = store.chat_state(gid)
        if st["state"] in ("erasing", "gone"):
            continue
        if not st["first_seen_at"]:
            out.never_seen.append(gid)
            continue
        if store.note_absent(gid, now):
            out.removals.append(gid)
        else:
            out.pending.append(gid)
    return out


GRACE_SECONDS = 7 * 86400

# Tables carrying a `chat` column whose rows die with the chat. links is handled separately
# (its group column is named group_chat); chat_state and chat_folders are the markers that die
# last so an interrupted erasure can be retried. The guard test compares this against sqlite_master.
ERASE_CHAT_TABLES = [
    "messages", "message_versions", "reactions", "polls", "poll_votes", "reminders",
    "pending_receipts", "chat_settings", "consolidation_failures", "usage_events", "memories", "console_trace",
]
# Derived content keyed by attachment id rather than chat: collected from the chat's messages first.
DERIVED_TABLES = ["captions", "transcripts", "file_texts"]


def _message_attachments(store, chat: str) -> list[str]:
    """Every attachment id ever seen in this chat's messages — the keys of its derived rows
    and the names of its files in signal-cli's attachment store."""
    import json as _json
    ids = []
    for row in store.db.execute("SELECT attachments FROM messages WHERE chat = ?", (chat,)):
        ids.extend(a.get("id", "") for a in _json.loads(row["attachments"]))
    return [i for i in ids if i]


def dump_rows(store, chat: str) -> dict:
    """Every chat-scoped row as plain data, for the archive's JSON dump."""
    out = {}
    for table in ERASE_CHAT_TABLES + ["chat_folders"]:
        rows = [dict(r) for r in store.db.execute(f"SELECT * FROM {table} WHERE chat = ?", (chat,))]
        if rows:
            out[table] = rows
    links = [dict(r) for r in store.db.execute("SELECT * FROM links WHERE group_chat = ?", (chat,))]
    if links:
        out["links"] = links
    ids = _message_attachments(store, chat)
    for table in DERIVED_TABLES:
        if ids:
            marks = ",".join("?" * len(ids))
            rows = [dict(r) for r in store.db.execute(
                f"SELECT * FROM {table} WHERE attachment_id IN ({marks})", ids)]
            if rows:
                out[table] = rows
    return out


def archive_chat(store, memory_root, chat: str, archive_root, now: int) -> Path:
    """Cold-copy everything stored for the chat into archive_root/<ts>-<handle>/ and verify it.
    Raises before touching anything live when the copy cannot be completed; the caller only
    erases after this returns. The dump is private data: archive_root must live outside the repo."""
    import json as _json
    import shutil as _shutil
    root = Path(archive_root)
    dest = root / f"{now}-{handle_of(chat)}"
    if dest.exists():
        raise FileExistsError(f"archive destination already exists: {dest}")
    dest.mkdir(parents=True)
    try:
        state = store.chat_state(chat)
        folder_row = store.chat_folder(chat)
        copied_files = 0
        if folder_row:
            src = Path(memory_root) / folder_row["folder"]
            if src.is_dir() and not src.is_symlink():
                _shutil.copytree(src, dest / "memory")
                copied_files = sum(1 for _ in (dest / "memory").rglob("*") if _.is_file())
        rows = dump_rows(store, chat)
        (dest / "dump.json").write_text(_json.dumps(rows, ensure_ascii=False, indent=1))
        meta = {
            "archive_schema": 1,
            "archived_at": now,
            "chat_handle": handle_of(chat),
            "label": (folder_row or {}).get("label", ""),
            "first_seen_at": state["first_seen_at"],
            "removed_at": state["removed_at"],
            "memory_files": copied_files,
            "tables": {table: len(r) for table, r in rows.items()},
        }
        (dest / "meta.json").write_text(_json.dumps(meta, ensure_ascii=False, indent=1))
        # verification: the copy must read back with the same shape before anything live may die
        back = _json.loads((dest / "dump.json").read_text())
        if set(back) != set(rows) or any(len(back[tb]) != len(rows[tb]) for tb in rows):
            raise IOError("archive verification failed: dump row counts differ")
        if folder_row and copied_files != sum(1 for _ in src.rglob("*") if _.is_file()):
            raise IOError("archive verification failed: memory file counts differ")
    except Exception:
        import shutil as _shutil
        _shutil.rmtree(dest, ignore_errors=True)
        raise
    return dest


def erase_chat_data(store, chat: str) -> dict:
    """Phase one of erasure: every chat-scoped database row except the two markers
    (chat_folders, chat_state) needed to retry an interrupted erasure. Idempotent."""
    counts = {}
    ids = _message_attachments(store, chat)
    for table in ERASE_CHAT_TABLES:
        cur = store.db.execute(f"DELETE FROM {table} WHERE chat = ?", (chat,))
        counts[table] = cur.rowcount
    cur = store.db.execute("DELETE FROM links WHERE group_chat = ?", (chat,))
    counts["links"] = cur.rowcount
    for table in DERIVED_TABLES:
        if ids:
            marks = ",".join("?" * len(ids))
            cur = store.db.execute(f"DELETE FROM {table} WHERE attachment_id IN ({marks})", ids)
            counts[table] = cur.rowcount
    # cached link pages die when no remaining message in any chat references them
    urls = set()
    from sigbot.tools.read_link import extract_urls
    for row in store.db.execute("SELECT text FROM messages WHERE chat = ?", (chat,)):
        urls.update(extract_urls(row["text"]))
    for url in urls:
        still = store.db.execute("SELECT 1 FROM messages WHERE text LIKE ? LIMIT 1", (f"%{url}%",)).fetchone()
        if not still:
            store.db.execute("DELETE FROM link_texts WHERE url = ?", (url,))
    store.db.commit()
    return counts


def erase_chat_files(store, memory_root, chat: str, attachments_dir=None, events_dir=None) -> dict:
    """Phase two: the memory folder (symlink-checked), then attachment files and event dumps
    when their directories are reachable. Idempotent; returns what it removed."""
    import shutil as _shutil
    removed = {"memory_folder": False, "attachments": 0, "event_dumps": 0}
    row = store.chat_folder(chat)
    if row:
        base = Path(memory_root).resolve()
        path = (Path(memory_root) / row["folder"])
        if path.exists():
            if path.is_symlink() or not path.resolve().is_relative_to(base):
                log.warning("refusing to erase memory folder outside the memory root for one chat")
            else:
                _shutil.rmtree(path)
                removed["memory_folder"] = True
        store.db.execute("DELETE FROM chat_folders WHERE chat = ?", (chat,))
        store.db.commit()
    if attachments_dir:
        adir = Path(attachments_dir)
        if adir.is_dir():
            for attachment_id in _message_attachments(store, chat):
                for candidate in adir.glob(f"{attachment_id}*"):
                    if candidate.is_file() and not candidate.is_symlink():
                        candidate.unlink()
                        removed["attachments"] += 1
    if events_dir:
        edir = Path(events_dir)
        if edir.is_dir():
            for candidate in edir.glob("*.json"):
                try:
                    if chat in candidate.read_text():
                        candidate.unlink()
                        removed["event_dumps"] += 1
                except OSError:
                    continue
    return removed


def finish_erasure(store, memory_root, chat: str, attachments_dir=None, events_dir=None) -> None:
    """The complete, retryable erasure: data rows, files, then the markers — state dies last
    as the 'gone' tombstone so a crash anywhere is finished by the next sweep."""
    erase_chat_data(store, chat)
    erase_chat_files(store, memory_root, chat, attachments_dir, events_dir)
    store.mark_gone(chat)


def due_for_erasure(store, now: int) -> list[str]:
    """Chats the sweep must finish: removed and past grace with no archive decision,
    or erasing and unfinished (archive done, crash recovery, or erase-on-demand retry)."""
    out = []
    for st in store.chat_states():
        if st["state"] == "erasing":
            out.append(st["chat"])
        elif st["state"] == "removed" and st["removed_at"] and now - st["removed_at"] >= GRACE_SECONDS:
            out.append(st["chat"])
    return out


def group_label(store, chat: str) -> str:
    row = store.chat_folder(chat)
    return (row or {}).get("label") or handle_of(chat)


def removal_notice(store, chat: str, now: int, deadline_ts: int) -> str:
    """The operator DM when removal is confirmed. Says what stopped, when erasure happens,
    what the choices are, and — truthfully — what erasure cannot reach."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    label, handle = group_label(store, chat), handle_of(chat)
    day = datetime.fromtimestamp(deadline_ts, ZoneInfo("UTC")).strftime("%Y-%m-%d %H:%M UTC")
    return (f"Removed from “{label}” ({handle}) — the seven-day rule has started.\n\n"
            f"All work for this group has stopped: reminders, tasks and journals are frozen in place, "
            f"not deleted.\n\n"
            f"Everything I store for it will be erased on {day} unless you choose otherwise:\n"
            f"• /admin archive {handle} — copy everything into cold storage, then erase\n"
            f"• /admin erase {handle} — erase immediately\n"
            f"• re-adding me to the group cancels the countdown\n\n"
            f"What erasure reaches: message history, memory files, journals, tasks, attachments, "
            f"event dumps. What it cannot reach: copies in any backups you keep — those stay until "
            f"your own retention removes them.")


def return_notice(store, chat: str) -> str:
    return (f"Back in “{group_label(store, chat)}” ({handle_of(chat)}) — countdown cancelled, "
            f"work resumed where it was frozen.")


async def dm_operator(cfg, store, signal, settings, text: str) -> bool:
    """Proactive DM to the configured operator — the one justified use of the bot initiating
    a private conversation. False (with a loud log) when no operator is configured."""
    operator = (settings.get("operator") or "").strip()
    if not operator:
        log.warning("operator notice not delivered — the operator setting is empty. Set it with /admin settings set operator <your-signal-id>")
        return False
    from sigbot.bot import post
    try:
        await post(signal, store, cfg, operator, operator, text)
        return True
    except Exception:
        log.exception("operator notice failed to send")
        return False


def resolve_handle(store, handle: str) -> str | None:
    """Handle or exact chat id -> chat id, for the /admin verbs. None when nothing matches."""
    for st in store.chat_states():
        if st["chat"] == handle or handle_of(st["chat"]) == handle:
            return st["chat"]
    return None


async def sweep(cfg, store, memory, signal, settings, now: int, attachments_dir=None,
                events_dir=None, archive_dir=None) -> list[str]:
    """Finish whatever is due: past-grace removals, archived chats, interrupted erasures.
    Erasure never starts before its archive (when one was chosen) is verified. Returns handles
    of the chats erased this pass."""
    done = []
    for chat in due_for_erasure(store, now):
        try:
            finish_erasure(store, memory.root, chat, attachments_dir, events_dir)
            done.append(handle_of(chat))
            log.warning("group erased after removal (handle %s)", handle_of(chat))
        except Exception:
            log.exception("erasure of one removed group failed; retried by the next sweep")
    return done


async def archive_then_erase(store, memory, chat: str, now: int, archive_dir,
                             attachments_dir=None, events_dir=None) -> Path:
    """The operator's archive choice: verified cold copy first, live data erased only after.
    The copy failing means nothing is deleted — archive is the only copy's reason to exist."""
    if not archive_dir:
        raise ValueError("no archive directory configured — set archive_dir in config.yaml")
    store.mark_erasing(chat)  # work stays frozen; a crash here is finished by the sweep
    dest = archive_chat(store, memory.root, chat, archive_dir, now)
    store.mark_archived(chat, now)
    finish_erasure(store, memory.root, chat, attachments_dir, events_dir)
    return dest
