from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Iterable
from pathlib import Path

from sigbot.files import FileText, display_name
from sigbot.media import kind
from sigbot.models import Attachment, Preview
from sigbot.stickers import Stickers

SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    ts INTEGER NOT NULL,            -- Signal timestamp, ms
    chat TEXT NOT NULL,             -- group internal_id, or sender id for DMs
    sender TEXT NOT NULL,
    sender_name TEXT NOT NULL,
    text TEXT NOT NULL,             -- mentions already rendered as @Name
    attachments TEXT NOT NULL DEFAULT '[]',
    is_bot INTEGER NOT NULL DEFAULT 0,
    edited INTEGER NOT NULL DEFAULT 0,
    edit_ts INTEGER NOT NULL DEFAULT 0,
    previews TEXT NOT NULL DEFAULT '[]',
    PRIMARY KEY (ts, sender)
);
CREATE INDEX IF NOT EXISTS messages_chat_ts ON messages (chat, ts);

-- Old per-member facts; moved into memory files at startup (memory.migrate_db_memories).
CREATE TABLE IF NOT EXISTS memories (
    id INTEGER PRIMARY KEY,
    member TEXT NOT NULL,
    fact TEXT NOT NULL,
    created INTEGER NOT NULL,
    chat TEXT NOT NULL DEFAULT ''   -- chat it was told in; '' for facts saved before this was recorded
);

CREATE TABLE IF NOT EXISTS chat_folders (
    chat TEXT PRIMARY KEY,          -- chat key
    folder TEXT NOT NULL UNIQUE,    -- memory folder relative to memory_dir; never changes once set
    label TEXT NOT NULL             -- latest group or person name, for display
);

-- /link grants: this private chat may read that group's memory (read-only; membership is checked
-- live on every read, see sigbot/links.py). Only created and removed by commands typed by a human.
CREATE TABLE IF NOT EXISTS links (
    dm_chat TEXT NOT NULL,          -- private chat key (the person's UUID)
    group_chat TEXT NOT NULL,       -- group internal_id
    name TEXT NOT NULL,             -- group name when linked, for the prompt and /unlink
    created INTEGER NOT NULL,       -- unix seconds
    PRIMARY KEY (dm_chat, group_chat)
);

CREATE TABLE IF NOT EXISTS reminders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,  -- never reuse: a cancelled /cancel handle must stay dead
    creator TEXT NOT NULL,
    chat TEXT NOT NULL,
    due INTEGER NOT NULL,           -- unix seconds
    text TEXT NOT NULL,
    done INTEGER NOT NULL DEFAULT 0,  -- 1 sent, 2 gave up
    is_group INTEGER NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    repeat TEXT,                    -- JSON rule (sigbot/recurrence.py); NULL = one-off
    task INTEGER NOT NULL DEFAULT 0  -- 1: `text` is an instruction carried out when due (sigbot/tasks.py)
);

-- Every poll seen in a served chat, whoever created it (poll_results). `author` tells the bot's
-- own polls apart — only those may be closed; rows from before the column have "" and count as the bot's.
CREATE TABLE IF NOT EXISTS polls (
    chat TEXT NOT NULL,             -- chat key
    ts INTEGER NOT NULL,            -- poll message timestamp, ms
    question TEXT NOT NULL,
    closed INTEGER NOT NULL DEFAULT 0,
    options TEXT NOT NULL DEFAULT '[]',
    author TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (chat, ts)
);

CREATE TABLE IF NOT EXISTS reactions (
    chat TEXT NOT NULL,
    target_ts INTEGER NOT NULL,
    reactor TEXT NOT NULL,
    emoji TEXT NOT NULL,
    ts INTEGER NOT NULL,
    PRIMARY KEY (chat, target_ts, reactor)
);

CREATE TABLE IF NOT EXISTS poll_votes (
    chat TEXT NOT NULL,
    poll_ts INTEGER NOT NULL,
    voter TEXT NOT NULL,
    options_json TEXT NOT NULL,
    ts INTEGER NOT NULL,
    PRIMARY KEY (chat, poll_ts, voter)
);

CREATE TABLE IF NOT EXISTS captions (
    attachment_id TEXT PRIMARY KEY,
    caption TEXT NOT NULL,          -- one-line description from the vision model
    created INTEGER NOT NULL        -- unix seconds
);

CREATE TABLE IF NOT EXISTS transcripts (
    attachment_id TEXT PRIMARY KEY,
    text TEXT NOT NULL,             -- transcript from the audio model
    seconds REAL NOT NULL,
    model TEXT NOT NULL,
    created INTEGER NOT NULL        -- unix seconds
);

-- Text read from shared PDFs and text files (sigbot/files.py), for read_file and later requests.
CREATE TABLE IF NOT EXISTS file_texts (
    attachment_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,             -- file name when read
    text TEXT NOT NULL,             -- extracted text, ending with a note when cut
    pages INTEGER,                  -- PDF page count; NULL for text files
    truncated INTEGER NOT NULL DEFAULT 0,
    created INTEGER NOT NULL        -- unix seconds
);

-- Pages read through read_link (sigbot/tools/read_link.py), cached per URL for 24 h.
CREATE TABLE IF NOT EXISTS identities (
    uuid TEXT PRIMARY KEY,
    number TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS link_texts (
    url TEXT PRIMARY KEY,
    text TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    fetched INTEGER NOT NULL        -- unix seconds
);

-- Every version of an edited message, oldest first — Signal itself shows the full edit history
-- to every chat member, so the bot keeping the chain is parity, not extra exposure. Version 1 is
-- the pre-edit text, recorded lazily when the first edit arrives; unedited messages cost nothing.
-- Deleting the message deletes the whole chain: deletion is the erasure tool, editing is not.
CREATE TABLE IF NOT EXISTS message_versions (
    chat TEXT NOT NULL,
    message_ts INTEGER NOT NULL,    -- the message's original timestamp, ms
    version INTEGER NOT NULL,       -- 1 = original text, 2 = first edit, ...
    text TEXT NOT NULL,
    edit_ts INTEGER NOT NULL DEFAULT 0,  -- edit event timestamp, ms; 0 for the original version
    PRIMARY KEY (chat, message_ts, version)
);

-- Receipt lines for writes and endings nobody was there for: the journal's memory saves,
-- series that ended silently. Carried under the next reply in that chat, then deleted.
CREATE TABLE IF NOT EXISTS pending_receipts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat TEXT NOT NULL,
    line TEXT NOT NULL,             -- "mem:<path> +<added> −<removed>" merges; anything else renders as-is
    created INTEGER NOT NULL        -- unix seconds
);

-- Nightly consolidation backoff: memory files that
-- stayed over their target after a consolidation run, keyed by content hash. A hash that fails is not
-- retried for size reasons until the file changes or the backoff expires — a genuinely dense file must
-- not warn nightly. Cleared when the file comes back under target.
CREATE TABLE IF NOT EXISTS consolidation_failures (
    chat TEXT NOT NULL,
    rel TEXT NOT NULL,              -- memory file path inside the chat's folder
    hash TEXT NOT NULL,             -- content hash that failed to reach the target
    failures INTEGER NOT NULL DEFAULT 1,
    updated INTEGER NOT NULL,       -- unix seconds of the latest failure with this content
    PRIMARY KEY (chat, rel)
);

-- Usage metering: one row per model call or executed
-- search. Content-free by construction — tokens are counts, model and chat are identifiers, nothing
-- here carries message text. kind is reply, journal, caption, transcribe or search; searches carry
-- zero tokens. estimated = 1 when the provider returned no usage and the counts are chars/4 guesses.
CREATE TABLE IF NOT EXISTS usage_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts INTEGER NOT NULL,            -- unix seconds
    kind TEXT NOT NULL,             -- reply | journal | caption | transcribe | search
    model TEXT NOT NULL DEFAULT '', -- the id as configured, provider prefix included; "" for searches
    chat TEXT NOT NULL DEFAULT '',  -- chat key when the call belongs to one; "" otherwise
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    estimated INTEGER NOT NULL DEFAULT 0
);

-- Runtime settings: values are JSON. Deployment-wide
-- rows in settings; per-chat flavor in chat_settings. Writes go through sigbot/settings.py, never raw SQL.
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL             -- JSON-encoded
);

CREATE TABLE IF NOT EXISTS chat_settings (
    chat TEXT NOT NULL,
    key TEXT NOT NULL,
    value TEXT NOT NULL,            -- JSON-encoded
    PRIMARY KEY (chat, key)
);

-- Chat lifecycle: content-free state per
-- group chat. Times are unix seconds, 0 = not happened. state: active, removed (in grace),
-- erasing, gone (fully erased — the row itself is the tombstone that stops re-notification).
CREATE TABLE IF NOT EXISTS chat_state (
    chat TEXT PRIMARY KEY,
    first_seen_at INTEGER NOT NULL DEFAULT 0,
    removed_at INTEGER NOT NULL DEFAULT 0,
    removed_seen_count INTEGER NOT NULL DEFAULT 0,
    notice_sent_at INTEGER NOT NULL DEFAULT 0,
    archived_at INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'active',
    timer_notified_at INTEGER NOT NULL DEFAULT 0,
    timer_seconds INTEGER NOT NULL DEFAULT 0
);

-- Terminal-console input: rows exist only while waiting for the production bot's console pump.
-- They are deleted as admitted so typed text does not outlive the delivery window outside history.
CREATE TABLE IF NOT EXISTS console_inbox (
    ts INTEGER PRIMARY KEY,        -- ms when typed, strictly increasing
    sender_uuid TEXT,
    sender_number TEXT,
    sender_name TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL
);

-- Monotonic clock for console_inbox timestamps. Only a number lives here: allocation survives
-- draining the queue and concurrent consoles, and no typed content is retained by the clock.
CREATE TABLE IF NOT EXISTS console_clock (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    ts INTEGER NOT NULL
);

-- Liveness of the bot's console pump: the last time (ms) a running bot read console_inbox. A bot
-- without a console pump (stopped, or a version older than the console) never writes it, and the
-- console refuses to queue text nobody will read.
CREATE TABLE IF NOT EXISTS console_pump (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    beat INTEGER NOT NULL
);

-- Operator-DM diagnostics for the terminal console. detail is JSON and may carry reply drafts,
-- so retention is bounded and pruning follows the message history it explains.
CREATE TABLE IF NOT EXISTS console_trace (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat TEXT NOT NULL,
    msg_ts INTEGER NOT NULL,
    ts INTEGER NOT NULL,
    kind TEXT NOT NULL,             -- turn | cap_drop | send_failure | progress (a reply in flight)
    detail TEXT NOT NULL            -- JSON
);
CREATE INDEX IF NOT EXISTS console_trace_chat_ts ON console_trace (chat, ts);

-- Schema migrations: one row, the version the database has reached. Numbered migrations run at
-- startup inside transactions; ADDED_COLUMNS below stays for the columns it already shipped,
-- but nothing new uses it.
CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER NOT NULL
);
"""

# Columns added after the first release; older databases get them via ALTER TABLE.
ADDED_COLUMNS = {
    "messages": {"edited": "INTEGER NOT NULL DEFAULT 0", "edit_ts": "INTEGER NOT NULL DEFAULT 0",
                 "previews": "TEXT NOT NULL DEFAULT '[]'"},
    "polls": {"options": "TEXT NOT NULL DEFAULT '[]'", "author": "TEXT NOT NULL DEFAULT ''"},
    "memories": {"chat": "TEXT NOT NULL DEFAULT ''"},
    "reminders": {"is_group": "INTEGER NOT NULL DEFAULT 0", "attempts": "INTEGER NOT NULL DEFAULT 0", "repeat": "TEXT",
                  "task": "INTEGER NOT NULL DEFAULT 0"},
}


def _migration_1(db: sqlite3.Connection) -> None:
    """Move /model picks from chat_models into chat_settings as model.<kind> keys; drop the old table."""
    exists = db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='chat_models'").fetchone()
    if not exists:
        return  # databases created after the table left SCHEMA never had it
    for r in db.execute("SELECT chat, kind, model FROM chat_models").fetchall():
        db.execute("INSERT OR IGNORE INTO chat_settings VALUES (?, ?, ?)",
                   (r["chat"], f"model.{r['kind']}", json.dumps(r["model"])))
    db.execute("DROP TABLE chat_models")


def _migration_2(db: sqlite3.Connection) -> None:
    """A cancel deletes the row, and a plain INTEGER PRIMARY KEY hands the number out again — the
    chat then holds two receipts for the same id and an old /cancel hits a different reminder.
    AUTOINCREMENT never reuses. SQLite can't alter a key in place, so the table is rebuilt."""
    row = db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='reminders'").fetchone()
    if row is None or "AUTOINCREMENT" in (row["sql"] or "").upper():
        return  # fresh databases already have it from SCHEMA
    cols = "id, creator, chat, due, text, done, is_group, attempts, repeat, task"
    db.execute("""CREATE TABLE reminders_new (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        creator TEXT NOT NULL, chat TEXT NOT NULL, due INTEGER NOT NULL, text TEXT NOT NULL,
        done INTEGER NOT NULL DEFAULT 0, is_group INTEGER NOT NULL DEFAULT 0,
        attempts INTEGER NOT NULL DEFAULT 0, repeat TEXT, task INTEGER NOT NULL DEFAULT 0)""")
    db.execute(f"INSERT INTO reminders_new SELECT {cols} FROM reminders")
    db.execute("DROP TABLE reminders")
    db.execute("ALTER TABLE reminders_new RENAME TO reminders")


def _migration_3(db: sqlite3.Connection) -> None:
    """The chat_state table. Backfill: chats that already have messages count as previously seen
    (so a group the bot was kicked from before this table existed is removal-suspect, not 'never
    seen') and as notified (so existing groups never get a stock join notice they could not have
    customised first)."""
    db.execute("""CREATE TABLE IF NOT EXISTS chat_state (
        chat TEXT PRIMARY KEY,
        first_seen_at INTEGER NOT NULL DEFAULT 0,
        removed_at INTEGER NOT NULL DEFAULT 0,
        removed_seen_count INTEGER NOT NULL DEFAULT 0,
        notice_sent_at INTEGER NOT NULL DEFAULT 0,
        archived_at INTEGER NOT NULL DEFAULT 0,
        state TEXT NOT NULL DEFAULT 'active',
        timer_notified_at INTEGER NOT NULL DEFAULT 0,
        timer_seconds INTEGER NOT NULL DEFAULT 0)""")
    now = int(time.time())
    db.execute(
        "INSERT OR IGNORE INTO chat_state (chat, first_seen_at, notice_sent_at)"
        " SELECT DISTINCT chat, ?, ? FROM messages", (now, now))


MIGRATIONS = [(1, _migration_1), (2, _migration_2), (3, _migration_3)]


class Store:
    def __init__(self, path: str | Path, sticker_dir: str | Path = ""):
        self.stickers = Stickers(sticker_dir) if sticker_dir else None
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        for table, columns in ADDED_COLUMNS.items():
            have = {r["name"] for r in self.db.execute(f"PRAGMA table_info({table})")}
            for name, decl in columns.items():
                if name not in have:
                    self.db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
        self.db.commit()
        self._migrate()

    CURRENT_SCHEMA = 3

    def _migrate(self) -> None:
        """Numbered schema migrations, in order, each in a transaction. A database with no version row
        starts at version 0 — migrations are written idempotent, so running them over a freshly created
        schema is a harmless no-op and legacy detection needs no heuristic. Migration 1 moves /model
        picks into chat_settings."""
        row = self.db.execute("SELECT version FROM schema_version").fetchone()
        if row is None:
            # No version row means the database predates the machinery — every migration runs. They are
            # idempotent, so a fresh database pays a handful of no-ops and nothing else; there is no
            # fresh/legacy heuristic to get wrong.
            version = 0
            self.db.execute("INSERT INTO schema_version VALUES (?)", (version,))
            self.db.commit()
        else:
            version = row["version"]
        for step, migrate in MIGRATIONS:
            if version < step:
                with self.db:
                    migrate(self.db)
                    self.db.execute("UPDATE schema_version SET version = ?", (step,))
                version = step

    # --- messages ---

    def add_message(
        self,
        *,
        ts: int,
        chat: str,
        sender: str,
        sender_name: str,
        text: str,
        attachments: Iterable[Attachment] = (),
        previews: Iterable[Preview] = (),
        is_bot: bool = False,
    ) -> None:
        atts = json.dumps([
            {
                "id": a.id,
                "content_type": a.content_type,
                "filename": a.filename,
                "is_voice_note": a.is_voice_note,
            }
            for a in attachments
        ])
        preview_rows = json.dumps([
            {"url": p.url, "title": p.title, "description": p.description} for p in previews
        ])
        self.db.execute(
            "INSERT OR IGNORE INTO messages (ts, chat, sender, sender_name, text, attachments, is_bot, previews)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (ts, chat, sender, sender_name, text, atts, int(is_bot), preview_rows),
        )
        self.db.commit()

    def recent(self, chat: str, limit: int, before_ts: int | None = None) -> list[dict]:
        rows = self.db.execute(
            "SELECT * FROM messages WHERE chat = ? AND ts < ? ORDER BY ts DESC LIMIT ?",
            (chat, before_ts if before_ts is not None else 2**62, limit),
        ).fetchall()
        return [self._message(r) for r in reversed(rows)]

    def search(self, chat: str, query: str, limit: int = 50) -> list[dict]:
        # Transcripts are in their own table; attachments LIKE the id only as a join approximation,
        # but attachment ids are long random strings, so accidental matches are not a practical concern.
        rows = self.db.execute(
            """SELECT DISTINCT messages.* FROM messages
               LEFT JOIN transcripts ON messages.attachments LIKE '%' || transcripts.attachment_id || '%'
               WHERE messages.chat = ? AND (messages.text LIKE ? OR transcripts.text LIKE ?)
               ORDER BY messages.ts DESC LIMIT ?""",
            (chat, f"%{query}%", f"%{query}%", limit),
        ).fetchall()
        return [self._message(r) for r in reversed(rows)]

    def messages_between(
        self, chat: str, start_ts: int, end_ts: int, limit: int, exclude_senders: Iterable[str] = ()
    ) -> list[dict]:
        """The latest `limit` messages of a chat with start_ts <= ts < end_ts, oldest first,
        leaving out those sent by `exclude_senders`."""
        where, params = self._range(chat, start_ts, end_ts, exclude_senders)
        rows = self.db.execute(
            f"SELECT * FROM messages WHERE {where} ORDER BY ts DESC LIMIT ?", (*params, limit)
        ).fetchall()
        return [self._message(r) for r in reversed(rows)]

    def count_between(
        self, chat: str, start_ts: int, end_ts: int, exclude_senders: Iterable[str] = (), containing: str | None = None
    ) -> int:
        """How many messages messages_between would see without a limit; with `containing`, only
        those whose text contains it (case-insensitive for ASCII letters, like SQLite's LIKE)."""
        where, params = self._range(chat, start_ts, end_ts, exclude_senders)
        if containing is not None:
            escaped = containing.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            where += " AND text LIKE ? ESCAPE '\\'"
            params.append(f"%{escaped}%")
        return self.db.execute(f"SELECT COUNT(*) FROM messages WHERE {where}", params).fetchone()[0]

    def texts_containing(
        self, chat: str, start_ts: int, end_ts: int, exclude_senders: Iterable[str], containing: str
    ) -> list[str]:
        """Texts of the messages count_between(..., containing) counts, for a stricter check in Python."""
        where, params = self._range(chat, start_ts, end_ts, exclude_senders)
        escaped = containing.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        rows = self.db.execute(
            f"SELECT text FROM messages WHERE {where} AND text LIKE ? ESCAPE '\\'", [*params, f"%{escaped}%"]
        )
        return [r["text"] for r in rows]

    def last_human_ts(self, chat: str, exclude_senders: Iterable[str], before_ts: int) -> int | None:
        """Timestamp of the latest non-bot message in a chat before `before_ts` by anyone not in `exclude_senders`."""
        exclude = list(exclude_senders)
        not_in = f" AND sender NOT IN ({', '.join('?' * len(exclude))})" if exclude else ""
        row = self.db.execute(
            f"SELECT MAX(ts) FROM messages WHERE chat = ? AND ts < ? AND is_bot = 0{not_in}", (chat, before_ts, *exclude)
        ).fetchone()
        return row[0]

    def last_message_ts(self, chat: str, senders: Iterable[str], before_ts: int) -> int | None:
        """Timestamp of the latest message in a chat by any of `senders` before `before_ts`."""
        senders = list(senders)
        if not senders:
            return None
        row = self.db.execute(
            f"SELECT MAX(ts) FROM messages WHERE chat = ? AND ts < ? AND sender IN ({', '.join('?' * len(senders))})",
            (chat, before_ts, *senders),
        ).fetchone()
        return row[0]

    @staticmethod
    def _range(chat: str, start_ts: int, end_ts: int, exclude_senders: Iterable[str]) -> tuple[str, list]:
        exclude = list(exclude_senders)
        where = "chat = ? AND ts >= ? AND ts < ?"
        if exclude:
            where += f" AND sender NOT IN ({', '.join('?' * len(exclude))})"
        return where, [chat, start_ts, end_ts, *exclude]

    def has_human_messages(self, chat: str, start_ts: int, end_ts: int) -> bool:
        row = self.db.execute(
            "SELECT 1 FROM messages WHERE chat = ? AND ts >= ? AND ts < ? AND is_bot = 0 LIMIT 1",
            (chat, start_ts, end_ts),
        ).fetchone()
        return row is not None

    def learn_identity(self, uuid: str, number: str) -> None:
        """Remember uuid <-> number when an envelope carries both; feedback events carry only the UUID."""
        if uuid and number:
            with self.db:
                self.db.execute("INSERT OR REPLACE INTO identities (uuid, number) VALUES (?, ?)", (uuid, number))

    def identity_map(self) -> dict[str, str]:
        """Phone number -> UUID for every learned pairing; group API member lists mix the two forms."""
        return {r["number"]: r["uuid"] for r in self.db.execute("SELECT uuid, number FROM identities")}

    def number_for(self, uuid: str) -> str | None:
        row = self.db.execute("SELECT number FROM identities WHERE uuid = ?", (uuid,)).fetchone()
        return row[0] if row else None

    def uuids_for_number(self, number: str) -> list[str]:
        """Every UUID learned for one phone number (normally one; two means the pairing is ambiguous)."""
        return [r["uuid"] for r in self.db.execute("SELECT uuid FROM identities WHERE number = ? LIMIT 2", (number,))]

    # --- terminal console inbox ---

    def console_add(self, sender_uuid: str | None, sender_number: str | None,
                    sender_name: str, text: str, ts: int | None = None) -> int:
        """Queue one console-typed message and return its strictly increasing millisecond timestamp.

        The clock row and the inbox row commit together: timestamps stay unique across consoles and
        never move backward after the queue is drained. Already queued rows seed the clock, so an
        upgraded database does not reuse a live timestamp either.
        """
        now = int(time.time() * 1000) if ts is None else ts
        with self.db:
            ts = self.db.execute(
                """INSERT INTO console_clock (id, ts)
                   VALUES (1, MAX(?, COALESCE((SELECT MAX(ts) FROM console_inbox), 0) + 1))
                   ON CONFLICT(id) DO UPDATE SET ts = MAX(excluded.ts, console_clock.ts + 1)
                   RETURNING ts""",
                (now,)).fetchone()[0]
            self.db.execute(
                "INSERT INTO console_inbox (ts, sender_uuid, sender_number, sender_name, text) VALUES (?, ?, ?, ?, ?)",
                (ts, sender_uuid, sender_number, sender_name, text))
        return ts

    def console_pending(self) -> list[dict]:
        """Console messages still waiting for the production bot, oldest first."""
        return [dict(r) for r in self.db.execute(
            "SELECT ts, sender_uuid, sender_number, sender_name, text FROM console_inbox ORDER BY ts")]

    def console_delete(self, ts: int) -> bool:
        """Delete one queued row; True only for the single pump that actually claimed it."""
        with self.db:
            return self.db.execute("DELETE FROM console_inbox WHERE ts = ?", (ts,)).rowcount == 1

    def console_pump_beat(self, ts: int | None = None) -> None:
        """Record that a running bot's console pump is reading console_inbox (ms; now by default)."""
        ts = int(time.time() * 1000) if ts is None else ts
        with self.db:
            self.db.execute("INSERT INTO console_pump (id, beat) VALUES (1, ?)"
                            " ON CONFLICT(id) DO UPDATE SET beat = excluded.beat", (ts,))

    def console_pump_seen(self) -> int | None:
        """When a bot's console pump last read console_inbox (ms); None if no bot ever has."""
        row = self.db.execute("SELECT beat FROM console_pump WHERE id = 1").fetchone()
        return row["beat"] if row else None

    # --- terminal console traces ---

    def trace_add(self, chat: str, msg_ts: int, kind: str, detail: dict, ts: int | None = None,
                  keep: int = 50, keep_progress: int = 20) -> None:
        """Write one operator-console trace row and keep only the newest `keep` rows per chat.

        `progress` rows are a reply in flight and live outside that ring, so they never push a
        finished turn out: only the message being answered keeps any (its newest `keep_progress`),
        and any other row for that message replaces them."""
        ts = int(time.time() * 1000) if ts is None else ts
        with self.db:
            inserted = self.db.execute(
                '''INSERT INTO console_trace (chat, msg_ts, ts, kind, detail)
                   SELECT ?, ?, ?, ?, ?
                   WHERE EXISTS (SELECT 1 FROM messages WHERE chat = ? AND ts = ? AND is_bot = 0)''',
                (chat, msg_ts, ts, kind, json.dumps(detail, ensure_ascii=False), chat, msg_ts))
            if not inserted.rowcount:
                return
            if kind == "progress":
                # A message whose reply never finished (the bot died mid-turn) leaves nothing behind.
                self.db.execute(
                    """DELETE FROM console_trace WHERE chat = ? AND kind = 'progress' AND (msg_ts != ? OR id NOT IN (
                           SELECT id FROM console_trace WHERE chat = ? AND msg_ts = ? AND kind = 'progress'
                           ORDER BY ts DESC, id DESC LIMIT ?))""",
                    (chat, msg_ts, chat, msg_ts, keep_progress))
                return
            self.db.execute("DELETE FROM console_trace WHERE chat = ? AND msg_ts = ? AND kind = 'progress'",
                            (chat, msg_ts))
            self.db.execute(
                """DELETE FROM console_trace WHERE chat = ? AND kind != 'progress' AND id NOT IN (
                       SELECT id FROM console_trace WHERE chat = ? AND kind != 'progress'
                       ORDER BY ts DESC, id DESC LIMIT ?)""",
                (chat, chat, keep))

    def trace_link_reply(self, chat: str, msg_ts: int, reply_ts: int) -> None:
        """Attach the exact stored bot timestamp to the newest turn trace for one operator message."""
        with self.db:
            self.db.execute(
                """UPDATE console_trace SET detail = json_set(detail, '$.reply_ts', ?)
                   WHERE id = (SELECT id FROM console_trace WHERE chat = ? AND msg_ts = ? AND kind = 'turn'
                               ORDER BY id DESC LIMIT 1)""",
                (reply_ts, chat, msg_ts))

    def traces(self, chat: str, msg_ts: int | None = None) -> list[dict]:
        """Trace rows for one operator chat, oldest first, optionally for one triggering message."""
        if msg_ts is None:
            rows = self.db.execute(
                "SELECT id, chat, msg_ts, ts, kind, detail FROM console_trace WHERE chat = ? ORDER BY ts, id", (chat,))
        else:
            rows = self.db.execute(
                "SELECT id, chat, msg_ts, ts, kind, detail FROM console_trace WHERE chat = ? AND msg_ts = ? ORDER BY ts, id",
                (chat, msg_ts))
        out = []
        for row in rows:
            item = dict(row)
            item["detail"] = json.loads(item["detail"])
            out.append(item)
        return out

    def get_message(self, ts: int, chat: str | None = None) -> dict | None:
        """One message by timestamp, scoped to its chat when given. Without the scope a quote carrying
        another chat's timestamp could surface that chat's message — every chat's data stays isolated."""
        if chat is not None:
            ts = self.resolve_ts(chat, ts)  # wire quotes may target the edit event, not the original message
            row = self.db.execute("SELECT * FROM messages WHERE ts = ? AND chat = ?", (ts, chat)).fetchone()
        else:
            row = self.db.execute("SELECT * FROM messages WHERE ts = ?", (ts,)).fetchone()
        return self._message(row) if row else None

    def resolve_ts(self, chat: str, target_ts: int) -> int:
        """The canonical message timestamp for a feedback target. Signal sometimes targets the edit
        event's timestamp rather than the original message's (verified for deletions); reactions and
        further edits get the same resolution so they can't be silently lost either way."""
        row = self.db.execute("SELECT ts FROM messages WHERE chat = ? AND ts = ?", (chat, target_ts)).fetchone()
        if row:
            return target_ts
        row = self.db.execute(
            "SELECT ts FROM messages WHERE chat = ? AND edit_ts = ? AND edit_ts != 0", (chat, target_ts)
        ).fetchone()
        return row["ts"] if row else target_ts

    def prune(self, before_ts: int) -> int:
        cur = self.db.execute("DELETE FROM messages WHERE ts < ?", (before_ts,))
        self.db.execute("DELETE FROM message_versions WHERE message_ts < ?", (before_ts,))
        self.db.execute("DELETE FROM console_trace WHERE msg_ts < ?", (before_ts,))
        # A photo is captioned after it's posted, so older captions belong to pruned messages.
        self.db.execute("DELETE FROM captions WHERE created < ?", (before_ts // 1000,))
        self.db.execute("DELETE FROM file_texts WHERE created < ?", (before_ts // 1000,))  # same for files
        self.db.execute("DELETE FROM transcripts WHERE created < ?", (before_ts // 1000,))  # and voice/audio
        # Feedback tables too: reactions/polls carry the same history, and votes/links outlive nothing.
        self.db.execute("DELETE FROM reactions WHERE target_ts < ?", (before_ts,))
        self.db.execute("DELETE FROM polls WHERE ts < ?", (before_ts,))
        self.db.execute("DELETE FROM poll_votes WHERE ts < ?", (before_ts,))
        self.db.execute(
            "DELETE FROM poll_votes WHERE (chat, poll_ts) NOT IN (SELECT chat, ts FROM polls)")
        self.db.execute("DELETE FROM link_texts WHERE fetched < ?", (before_ts // 1000,))
        self.db.commit()
        return cur.rowcount

    # --- message feedback: reactions, edits, deletions ---

    def set_reaction(self, chat: str, target_ts: int, reactor: str, emoji: str, ts: int, removed: bool = False) -> None:
        target_ts = self.resolve_ts(chat, target_ts)
        if removed:
            self.db.execute(
                "DELETE FROM reactions WHERE chat = ? AND target_ts = ? AND reactor = ?", (chat, target_ts, reactor)
            )
        else:
            self.db.execute(
                "INSERT OR REPLACE INTO reactions VALUES (?, ?, ?, ?, ?)", (chat, target_ts, reactor, emoji, ts)
            )
        self.db.commit()

    def reaction_counts_on_bot_messages(self) -> dict[str, int]:
        """Current reactions on the bot's own messages, by emoji — the feedback pulse for ops logs."""
        rows = self.db.execute(
            """
            SELECT r.emoji, COUNT(*) AS n FROM reactions r
            JOIN messages m ON m.chat = r.chat AND m.ts = r.target_ts
            WHERE m.is_bot = 1
            GROUP BY r.emoji
            """
        ).fetchall()
        return {row["emoji"]: row["n"] for row in rows}

    def reactions_for(self, chat: str, target_ts: int) -> list[dict]:
        rows = self.db.execute(
            "SELECT * FROM reactions WHERE chat = ? AND target_ts = ? ORDER BY ts", (chat, target_ts)
        )
        return [dict(r) for r in rows]

    def apply_edit(
        self, chat: str, target_ts: int, author: str, text: str,
        attachments: Iterable[Attachment] = (), previews: Iterable[Preview] = (), edit_ts: int = 0
    ) -> bool:
        atts = json.dumps([
            {"id": a.id, "content_type": a.content_type, "filename": a.filename, "is_voice_note": a.is_voice_note}
            for a in attachments
        ])
        preview_rows = json.dumps([
            {"url": p.url, "title": p.title, "description": p.description} for p in previews
        ])
        target_ts = self.resolve_ts(chat, target_ts)
        row = self.db.execute(
            "SELECT text FROM messages WHERE chat = ? AND ts = ? AND sender = ?", (chat, target_ts, author)
        ).fetchone()
        if row is None:
            return False
        versions = self.db.execute(
            "SELECT MAX(version) AS v FROM message_versions WHERE chat = ? AND message_ts = ?",
            (chat, target_ts),
        ).fetchone()["v"]
        if versions is None:
            # First edit: the text being replaced becomes version 1 — the chain starts here.
            self.db.execute(
                "INSERT INTO message_versions VALUES (?, ?, 1, ?, 0)", (chat, target_ts, row["text"])
            )
            versions = 1
        self.db.execute(
            "INSERT INTO message_versions VALUES (?, ?, ?, ?, ?)", (chat, target_ts, versions + 1, text, edit_ts)
        )
        self.db.execute(
            "UPDATE messages SET text = ?, attachments = ?, previews = ?, edited = 1, edit_ts = ?"
            " WHERE chat = ? AND ts = ? AND sender = ?",
            (text, atts, preview_rows, edit_ts, chat, target_ts, author),
        )
        self.db.commit()
        return True

    def versions(self, chat: str, message_ts: int) -> list[str]:
        """Every recorded version of an edited message, oldest first; empty for unedited messages."""
        rows = self.db.execute(
            "SELECT text FROM message_versions WHERE chat = ? AND message_ts = ? ORDER BY version",
            (chat, message_ts),
        )
        return [r["text"] for r in rows]

    def delete_message(self, chat: str, target_ts: int, author: str) -> bool:
        row = self.db.execute("SELECT * FROM messages WHERE chat = ? AND ts = ?", (chat, target_ts)).fetchone()
        if row is None:
            # Signal targets the edit event's timestamp when an edited message is deleted.
            row = self.db.execute(
                "SELECT * FROM messages WHERE chat = ? AND edit_ts = ? AND edit_ts != 0", (chat, target_ts)
            ).fetchone()
        if row is None or row["sender"] != author:
            return False
        message_ts = row["ts"]
        attachment_ids = [a.id for a in self._message(row)["attachments"]]
        self.db.execute("DELETE FROM messages WHERE chat = ? AND ts = ?", (chat, message_ts))
        if row["is_bot"]:
            self.db.execute(
                '''DELETE FROM console_trace WHERE chat = ? AND kind = 'turn'
                   AND json_extract(detail, '$.reply_ts') = ?''', (chat, message_ts))
        else:
            self.db.execute("DELETE FROM console_trace WHERE chat = ? AND msg_ts = ?", (chat, message_ts))
        # Erasure is total: the version chain goes with the message.
        self.db.execute("DELETE FROM message_versions WHERE chat = ? AND message_ts = ?", (chat, message_ts))
        self.db.execute("DELETE FROM reactions WHERE chat = ? AND target_ts = ?", (chat, message_ts))
        # A poll lives in its creation message: when that goes, results and votes must not stay queryable.
        self.db.execute("DELETE FROM polls WHERE chat = ? AND ts = ?", (chat, message_ts))
        self.db.execute("DELETE FROM poll_votes WHERE chat = ? AND poll_ts = ?", (chat, message_ts))
        for attachment_id in attachment_ids:
            self.db.execute("DELETE FROM captions WHERE attachment_id = ?", (attachment_id,))
            self.db.execute("DELETE FROM file_texts WHERE attachment_id = ?", (attachment_id,))
            self.db.execute("DELETE FROM transcripts WHERE attachment_id = ?", (attachment_id,))
        # Cached link pages die with the last message that posted them.
        from sigbot.tools.read_link import extract_urls
        for url in extract_urls(row["text"]):
            still = self.db.execute(
                "SELECT 1 FROM messages WHERE text LIKE ? LIMIT 1", (f"%{url}%",)).fetchone()
            if not still:
                self.db.execute("DELETE FROM link_texts WHERE url = ?", (url,))
        self.db.commit()
        return True

    def line_notes(self, row: dict, name_of=lambda x: x) -> str:
        """Attachment, preview, edit and reaction notes shown after a history line."""
        notes = self.attachment_notes(row)
        for preview in row.get("previews", ()):
            label = preview.title or preview.url
            if preview.description:
                label += f" — {preview.description}"
            notes += f" [link: {label}]"
        if row.get("edited"):
            chain = self.versions(row["chat"], row["ts"])[:-1]  # the latest version is the line itself
            if chain:
                earlier = " → ".join(
                    f'"{v[:100] + "…" if len(v) > 100 else v}"' for v in chain
                )
                notes += f" [edited — earlier: {earlier}]"
            else:
                notes += " [edited]"
        reactions = self.reactions_for(row["chat"], row["ts"])
        if reactions:
            grouped = {}
            for reaction in reactions:
                grouped.setdefault(reaction["emoji"], []).append(name_of(reaction["reactor"]) or reaction["reactor"])
            notes += " [reactions: " + " · ".join(
                f"{emoji} {', '.join(names)}" for emoji, names in grouped.items()
            ) + "]"
        return notes

    # --- photo captions ---

    def set_caption(self, attachment_id: str, caption: str, now: float | None = None) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO captions VALUES (?, ?, ?)",
            (attachment_id, caption, int(time.time() if now is None else now)),
        )
        self.db.commit()

    def captions(self, attachment_ids: Iterable[str]) -> dict[str, str]:
        ids = list(attachment_ids)
        if not ids:
            return {}
        rows = self.db.execute(
            f"SELECT attachment_id, caption FROM captions WHERE attachment_id IN ({','.join('?' * len(ids))})", ids
        )
        return {r["attachment_id"]: r["caption"] for r in rows}

    def attachment_notes(self, row: dict) -> str:
        """One bracketed note per attachment, in the order Signal sent them."""
        attachments = row["attachments"]
        captioned = [a for a in attachments if kind(a) in ("image", "sticker")]
        captions = self.captions(a.id for a in captioned)
        transcripts = self.transcripts(a.id for a in attachments if a.is_voice_note or kind(a) == "audio")
        return "".join(self._attachment_note(a, captions, transcripts) for a in attachments)

    def _attachment_note(self, a: Attachment, captions: dict[str, str], transcripts: dict[str, dict]) -> str:
        if a.is_voice_note:
            return f" [{self._voice_note_text(a, transcripts.get(a.id))}]"
        media = kind(a)
        if media == "image":
            return self._captioned_note("photo", a, captions)
        if media == "audio":
            label = f"audio: {display_name(a)}"
            if tr := transcripts.get(a.id):
                label += f' {self._duration(tr["seconds"])}: "{tr["text"]}"'
            return f" [{label}]"
        if media == "video":
            return " [video]"
        if media == "sticker":
            if a.id in captions:
                return f" [sticker: {captions[a.id]}]"
            return f" [{self._sticker_text(a)}]"
        if media == "document":
            return f" [file: {display_name(a)}]"
        return f" [file: {display_name(a)} — can't open this type]"

    def _sticker_text(self, a: Attachment) -> str:
        # Sticker attachment ids are "sticker:<packId>:<stickerId>" (see models.py); the emoji hint
        # and pack title come from the pack manifest signal-cli downloads (see stickers.py).
        if self.stickers is not None:
            parts = a.id.split(":", 2)
            if len(parts) == 3 and (hint := self.stickers.hint(parts[1], parts[2])):
                emoji, title = hint
                label = f"sticker {emoji}".rstrip()
                if title:
                    label += f' "{title}"'
                return label
        return "sticker"

    @staticmethod
    def _captioned_note(label: str, a: Attachment, captions: dict[str, str]) -> str:
        return f" [{label}: {captions[a.id]}]" if a.id in captions else f" [{label}]"

    def _voice_note_text(self, a: Attachment, transcript: dict | None = None) -> str:
        if transcript is None:
            return "voice note"
        return f'voice note {self._duration(transcript["seconds"])}: "{transcript["text"]}"'

    @staticmethod
    def _duration(seconds: float) -> str:
        seconds = int(round(seconds))
        if seconds >= 3600:
            return f"{seconds // 3600}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"
        return f"{seconds // 60}:{seconds % 60:02d}"

    # --- audio transcripts ---

    def set_transcript(
        self, attachment_id: str, text: str, seconds: float, model: str, now: float | None = None
    ) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO transcripts VALUES (?, ?, ?, ?, ?)",
            (attachment_id, text, seconds, model, int(time.time() if now is None else now)),
        )
        self.db.commit()

    def transcripts(self, attachment_ids: Iterable[str]) -> dict[str, dict]:
        ids = list(attachment_ids)
        if not ids:
            return {}
        rows = self.db.execute(
            f"SELECT * FROM transcripts WHERE attachment_id IN ({','.join('?' * len(ids))})", ids
        )
        return {r["attachment_id"]: dict(r) for r in rows}

    # --- file texts ---

    def set_file_text(self, attachment_id: str, name: str, ft: FileText, now: float | None = None) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO file_texts VALUES (?, ?, ?, ?, ?, ?)",
            (attachment_id, name, ft.text, ft.pages, int(ft.truncated), int(time.time() if now is None else now)),
        )
        self.db.commit()

    def file_text(self, attachment_id: str) -> dict | None:
        row = self.db.execute(
            "SELECT name, text, pages, truncated FROM file_texts WHERE attachment_id = ?", (attachment_id,)
        ).fetchone()
        return {**dict(row), "truncated": bool(row["truncated"])} if row else None

    def messages_with_attachments(self, chat: str, limit: int) -> list[dict]:
        """The latest `limit` messages of a chat that have attachments, newest first."""
        rows = self.db.execute(
            "SELECT * FROM messages WHERE chat = ? AND attachments != '[]' ORDER BY ts DESC LIMIT ?", (chat, limit)
        )
        return [self._message(r) for r in rows]

    def human_texts(self, chat: str, limit: int) -> list[str]:
        """The latest `limit` human message texts of a chat, newest first (bot messages don't count)."""
        rows = self.db.execute(
            "SELECT text FROM messages WHERE chat = ? AND is_bot = 0 ORDER BY ts DESC LIMIT ?", (chat, limit)
        )
        return [r["text"] for r in rows]

    # --- link texts ---

    def set_link_text(self, url: str, text: str, title: str = "", now: float | None = None) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO link_texts VALUES (?, ?, ?, ?)",
            (url, text, title, int(time.time() if now is None else now)),
        )
        self.db.commit()

    def link_text(self, url: str, max_age: int = 86400, now: float | None = None) -> dict | None:
        row = self.db.execute("SELECT * FROM link_texts WHERE url = ?", (url,)).fetchone()
        if row is None:
            return None
        if (time.time() if now is None else now) - row["fetched"] >= max_age:
            return None
        return dict(row)

    @staticmethod
    def _message(row: sqlite3.Row) -> dict:
        d = dict(row)
        d["previews"] = [
            Preview(p.get("url", ""), p.get("title", ""), p.get("description", ""))
            for p in json.loads(d.get("previews") or "[]")
        ]
        d["edited"] = bool(d.get("edited", 0))
        d["attachments"] = [
            Attachment(
                a["id"],
                a["content_type"],
                a.get("filename"),
                is_voice_note=bool(a.get("is_voice_note", False)),
            )
            for a in json.loads(d["attachments"])
        ]
        return d

    # --- memory folders ---

    def chat_folder(self, chat: str) -> dict | None:
        row = self.db.execute("SELECT folder, label FROM chat_folders WHERE chat = ?", (chat,)).fetchone()
        return dict(row) if row else None

    def folder_chats(self) -> list[str]:
        """Chat keys that have a memory folder."""
        return [r["chat"] for r in self.db.execute("SELECT chat FROM chat_folders ORDER BY folder")]

    def save_chat_folder(self, chat: str, folder: str, label: str) -> None:
        """Record a chat's memory folder; for a chat that already has one only the label is updated."""
        self.db.execute(
            "INSERT INTO chat_folders VALUES (?, ?, ?) ON CONFLICT (chat) DO UPDATE SET label = excluded.label",
            (chat, folder, label),
        )
        self.db.commit()

    # --- /link grants ---

    def add_link(self, dm_chat: str, group_chat: str, name: str) -> None:
        """Grant a private chat read access to a group's memory; linking again refreshes the name."""
        self.db.execute(
            "INSERT INTO links VALUES (?, ?, ?, ?) ON CONFLICT (dm_chat, group_chat) DO UPDATE SET name = excluded.name",
            (dm_chat, group_chat, name, int(time.time())),
        )
        self.db.commit()

    def links(self, dm_chat: str) -> list[dict]:
        rows = self.db.execute(
            "SELECT group_chat, name FROM links WHERE dm_chat = ? ORDER BY name COLLATE NOCASE", (dm_chat,)
        )
        return [dict(r) for r in rows]

    def remove_link(self, dm_chat: str, group_chat: str) -> bool:
        cur = self.db.execute("DELETE FROM links WHERE dm_chat = ? AND group_chat = ?", (dm_chat, group_chat))
        self.db.commit()
        return cur.rowcount == 1

    # --- /model choices: shims over chat_settings rows (model.<kind>); the settings layer owns the semantics ---

    def set_chat_model(self, chat: str, kind: str, model: str) -> None:
        self.write_chat_setting(chat, f"model.{kind}", json.dumps(model))

    def chat_models(self, chat: str) -> dict[str, str]:
        """{kind: model} chosen with /model in this chat."""
        rows = self.db.execute("SELECT key, value FROM chat_settings WHERE chat = ?", (chat,))
        return {r["key"].removeprefix("model."): json.loads(r["value"])
                for r in rows if r["key"].startswith("model.")}

    def clear_chat_models(self, chat: str, kind: str | None = None) -> None:
        """Drop this chat's /model picks (only `kind`'s, if given)."""
        if kind is None:
            self.db.execute("DELETE FROM chat_settings WHERE chat = ? AND key LIKE 'model.%'", (chat,))
            self.db.commit()
        else:
            self.delete_chat_setting(chat, f"model.{kind}")

    # --- settings rows (raw access only; semantics and validation live in sigbot/settings.py) ---

    def all_settings(self) -> dict[str, str]:
        return {r["key"]: r["value"] for r in self.db.execute("SELECT key, value FROM settings")}

    def read_setting(self, key: str) -> str | None:
        row = self.db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None

    def read_chat_setting(self, chat: str, key: str) -> str | None:
        row = self.db.execute("SELECT value FROM chat_settings WHERE chat = ? AND key = ?",
                              (chat, key)).fetchone()
        return row["value"] if row else None

    def write_setting(self, key: str, value: str) -> None:
        self.db.execute(
            "INSERT INTO settings VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value",
            (key, value))
        self.db.commit()

    def delete_setting(self, key: str) -> None:
        self.db.execute("DELETE FROM settings WHERE key = ?", (key,))
        self.db.commit()

    def all_chat_settings(self) -> list[dict]:
        return [dict(r) for r in self.db.execute("SELECT chat, key, value FROM chat_settings")]

    def write_chat_setting(self, chat: str, key: str, value: str) -> None:
        self.db.execute(
            "INSERT INTO chat_settings VALUES (?, ?, ?) ON CONFLICT (chat, key) DO UPDATE SET value = excluded.value",
            (chat, key, value))
        self.db.commit()

    def delete_chat_setting(self, chat: str, key: str) -> None:
        self.db.execute("DELETE FROM chat_settings WHERE chat = ? AND key = ?", (chat, key))
        self.db.commit()

    # --- chat lifecycle state ---

    @staticmethod
    def _state(row: sqlite3.Row | None, chat: str) -> dict:
        base = {"chat": chat, "first_seen_at": 0, "removed_at": 0, "removed_seen_count": 0,
                "notice_sent_at": 0, "archived_at": 0, "state": "active", "timer_notified_at": 0,
                "timer_seconds": 0}
        return {**base, **dict(row)} if row else base

    def chat_state(self, chat: str) -> dict:
        row = self.db.execute("SELECT * FROM chat_state WHERE chat = ?", (chat,)).fetchone()
        return self._state(row, chat)

    def chat_states(self) -> list[dict]:
        """Every group with a lifecycle row — the sweep's and /admin removed's input."""
        return [self._state(r, r["chat"]) for r in self.db.execute("SELECT * FROM chat_state")]

    def _write_state(self, chat: str, **fields) -> None:
        cols = "chat, first_seen_at, removed_at, removed_seen_count, notice_sent_at, archived_at, state, timer_notified_at, timer_seconds"
        self.db.execute(f"INSERT OR IGNORE INTO chat_state ({cols}) VALUES (?, 0, 0, 0, 0, 0, 'active', 0, 0)", (chat,))
        for key, value in fields.items():
            self.db.execute(f"UPDATE chat_state SET {key} = ? WHERE chat = ?", (value, chat))
        self.db.commit()

    def mark_first_seen(self, chat: str, now: int) -> None:
        """The bot is confirmed a member of this group; only the first sighting counts."""
        if not self.chat_state(chat)["first_seen_at"]:
            self._write_state(chat, first_seen_at=now)

    def mark_notice_sent(self, chat: str, now: int) -> None:
        self._write_state(chat, notice_sent_at=now)

    def mark_timer_notified(self, chat: str, now: int) -> None:
        self._write_state(chat, timer_notified_at=now)

    def set_timer_seconds(self, chat: str, seconds: int) -> None:
        if self.chat_state(chat)["timer_seconds"] != seconds:
            self._write_state(chat, timer_seconds=seconds)

    def note_absent(self, chat: str, now: int) -> bool:
        """One more authoritative sighting of the bot missing from a group it was seen in.
        True only on the transition into removed state (the second consecutive sighting),
        so the operator notice fires exactly once."""
        st = self.chat_state(chat)
        if st["state"] in ("erasing", "gone"):
            return False
        count = st["removed_seen_count"] + 1
        if count >= 2 and st["state"] != "removed":
            self._write_state(chat, removed_seen_count=count, removed_at=now, state="removed")
            return True
        self._write_state(chat, removed_seen_count=count)
        return False

    def note_present(self, chat: str, now: int) -> str:
        """The bot is seen in the group. Returns what happened: 'seen' (first ever), 'returned'
        (removal cancelled), 'reborn' (re-added after erasure — a genuinely new lifecycle),
        or '' (nothing changed). Erasing is left alone: partial erasure cannot be undone."""
        st = self.chat_state(chat)
        if st["state"] == "erasing":
            return ""
        if st["state"] == "gone":
            self._write_state(chat, first_seen_at=now, removed_at=0, removed_seen_count=0,
                              notice_sent_at=0, archived_at=0, state="active", timer_notified_at=0)
            return "reborn"
        out = ""
        if not st["first_seen_at"]:
            out = "seen"
        if st["state"] == "removed" or st["removed_seen_count"]:
            self._write_state(chat, first_seen_at=st["first_seen_at"] or now, removed_at=0,
                              removed_seen_count=0, state="active")
            return "returned" if st["state"] == "removed" else (out or "present")
        if out:
            self.mark_first_seen(chat, now)
        return out

    def mark_erasing(self, chat: str) -> None:
        self._write_state(chat, state="erasing")

    def mark_archived(self, chat: str, now: int) -> None:
        """Cold copy verified — the live data's deletion may proceed."""
        self._write_state(chat, archived_at=now, state="erasing")

    def mark_gone(self, chat: str) -> None:
        """Erasure complete. The row stays as the tombstone that stops re-notification loops."""
        self._write_state(chat, state="gone")

    def delete_chat_state(self, chat: str) -> None:
        self.db.execute("DELETE FROM chat_state WHERE chat = ?", (chat,))
        self.db.commit()

    # --- old memories (only read by the one-time move into memory files) ---

    def old_memories(self) -> list[dict]:
        return [dict(r) for r in self.db.execute("SELECT id, member, fact, chat FROM memories ORDER BY id")]

    def delete_memory(self, memory_id: int) -> None:
        self.db.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
        self.db.commit()

    # --- polls ---

    def add_poll(self, chat: str, ts: int, question: str, options: Iterable[str] = (), author: str = "") -> None:
        self.db.execute(
            "INSERT OR IGNORE INTO polls (chat, ts, question, options, author) VALUES (?, ?, ?, ?, ?)",
            (chat, ts, question, json.dumps(list(options)), author),
        )
        self.db.commit()

    def open_polls(self, chat: str, author: str = "") -> list[dict]:
        """The author's open polls in this chat, latest first; legacy rows (author "") count as the bot's."""
        rows = self.db.execute(
            "SELECT * FROM polls WHERE chat = ? AND closed = 0 AND author IN (?, '') ORDER BY ts DESC", (chat, author)
        )
        return [dict(r) for r in rows]

    def close_poll(self, chat: str, ts: int, actor: str | None = None) -> bool:
        # Only the poll's author may close it — Signal clients enforce this, but nothing stops a
        # modified client from broadcasting end events for other people's polls. Rows from before
        # the author column ("" — the bot's own early polls) stay closeable by anyone.
        if actor is not None:
            row = self.db.execute("SELECT author FROM polls WHERE chat = ? AND ts = ?", (chat, ts)).fetchone()
            if row and row["author"] and row["author"] != actor:
                return False
        cur = self.db.execute("UPDATE polls SET closed = 1 WHERE chat = ? AND ts = ? AND closed = 0", (chat, ts))
        self.db.commit()
        return cur.rowcount == 1

    def set_poll_vote(self, chat: str, poll_ts: int, voter: str, options: Iterable[int], ts: int) -> None:
        row = self.db.execute("SELECT closed FROM polls WHERE chat = ? AND ts = ?", (chat, poll_ts)).fetchone()
        if row and row["closed"]:
            return  # a closed poll's results are final — late votes must not rewrite them
        self.db.execute(
            "INSERT OR REPLACE INTO poll_votes VALUES (?, ?, ?, ?, ?)",
            (chat, poll_ts, voter, json.dumps(list(options)), ts),
        )
        self.db.commit()

    def poll(self, chat: str, ts: int) -> dict | None:
        row = self.db.execute("SELECT * FROM polls WHERE chat = ? AND ts = ?", (chat, ts)).fetchone()
        if row is None:
            return None
        poll = dict(row)
        poll["closed"] = bool(poll["closed"])
        poll["options"] = json.loads(poll.get("options") or "[]")
        rows = self.db.execute("SELECT * FROM poll_votes WHERE chat = ? AND poll_ts = ?", (chat, ts))
        poll["votes"] = [{**dict(r), "options": json.loads(r["options_json"])} for r in rows]
        return poll

    # --- reminders ---

    def add_reminder(
        self, *, creator: str, chat: str, due: int, text: str, is_group: bool = False, repeat: dict | None = None,
        task: bool = False,
    ) -> int:
        cur = self.db.execute(
            "INSERT INTO reminders (creator, chat, due, text, is_group, repeat, task) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (creator, chat, due, text, int(is_group), json.dumps(repeat) if repeat else None, int(task)),
        )
        self.db.commit()
        return cur.lastrowid

    def due_reminders(self, now: float) -> list[dict]:
        rows = self.db.execute("SELECT * FROM reminders WHERE done = 0 AND due <= ? ORDER BY due", (now,))
        return [self._reminder(r) for r in rows]

    def add_pending_receipt(self, chat: str, line: str, created: int) -> None:
        self.db.execute("INSERT INTO pending_receipts (chat, line, created) VALUES (?, ?, ?)",
                        (chat, line, created))
        self.db.commit()

    def pending_receipts(self, chat: str) -> list[dict]:
        rows = self.db.execute(
            "SELECT id, line, created FROM pending_receipts WHERE chat = ? ORDER BY id", (chat,)
        )
        return [dict(r) for r in rows]

    def delete_pending_receipts(self, ids: list[int]) -> None:
        """Only after the send carrying them succeeded: a failed send keeps the rows for next time."""
        if ids:
            self.db.execute(f"DELETE FROM pending_receipts WHERE id IN ({','.join('?' * len(ids))})", ids)
            self.db.commit()

    def record_consolidation_failure(self, chat: str, rel: str, hash: str, now: int) -> bool:
        """One more consolidation run that left this file over target. True when this content hash
        wasn't the recorded one — the failure shape the operator hasn't been warned about yet."""
        row = self.db.execute(
            "SELECT hash FROM consolidation_failures WHERE chat = ? AND rel = ?", (chat, rel)
        ).fetchone()
        first = row is None or row["hash"] != hash
        if first:
            self.db.execute(
                "INSERT INTO consolidation_failures VALUES (?, ?, ?, 1, ?) "
                "ON CONFLICT (chat, rel) DO UPDATE SET hash = excluded.hash, failures = 1, updated = excluded.updated",
                (chat, rel, hash, now),
            )
        else:
            self.db.execute(
                "UPDATE consolidation_failures SET failures = failures + 1, updated = ? WHERE chat = ? AND rel = ?",
                (now, chat, rel),
            )
        self.db.commit()
        return first

    def consolidation_failure(self, chat: str, rel: str) -> dict | None:
        row = self.db.execute(
            "SELECT hash, failures, updated FROM consolidation_failures WHERE chat = ? AND rel = ?", (chat, rel)
        ).fetchone()
        return dict(row) if row else None

    def clear_consolidation_failure(self, chat: str, rel: str) -> None:
        """The file is back under target: the backoff is meaningless and the next failure is new."""
        self.db.execute("DELETE FROM consolidation_failures WHERE chat = ? AND rel = ?", (chat, rel))
        self.db.commit()

    def record_usage(self, kind: str, model: str, chat: str, prompt_tokens: int,
                     completion_tokens: int, estimated: bool, ts: int) -> None:
        """One metered call. Never raises out of the caller's control flow expectations beyond
        sqlite itself: callers isolate it so metering can degrade but never break a reply."""
        self.db.execute(
            "INSERT INTO usage_events (ts, kind, model, chat, prompt_tokens, completion_tokens, estimated)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (ts, kind, model, chat, prompt_tokens, completion_tokens, 1 if estimated else 0),
        )
        self.db.commit()

    def monthly_usage(self, month_start: int, month_end: int) -> dict:
        """Token and search totals for [month_start, month_end), content-free counts only."""
        row = self.db.execute(
            "SELECT COALESCE(SUM(prompt_tokens), 0) AS prompt, COALESCE(SUM(completion_tokens), 0) AS completion"
            " FROM usage_events WHERE ts >= ? AND ts < ? AND kind != 'search'",
            (month_start, month_end),
        ).fetchone()
        searches = self.db.execute(
            "SELECT COUNT(*) AS n FROM usage_events WHERE ts >= ? AND ts < ? AND kind = 'search'",
            (month_start, month_end),
        ).fetchone()["n"]
        return {"prompt": row["prompt"], "completion": row["completion"], "searches": searches}

    def last_reply_usage(self, chat: str) -> dict | None:
        """The newest reply-kind row for the chat: how many tokens its rolling conversation cost
        the last time the model actually saw it. Journal rows are maintenance, not the conversation."""
        row = self.db.execute(
            "SELECT model, prompt_tokens, completion_tokens, estimated, ts FROM usage_events"
            " WHERE chat = ? AND kind = 'reply' ORDER BY id DESC LIMIT 1",
            (chat,),
        ).fetchone()
        return dict(row) if row else None

    def pending_reminders(self, chat: str) -> list[dict]:
        rows = self.db.execute("SELECT * FROM reminders WHERE done = 0 AND chat = ? ORDER BY due", (chat,))
        return [self._reminder(r) for r in rows]

    def reminder_pending(self, reminder_id: int, due: int) -> bool:
        """Whether this occurrence is still waiting to go out: False once it was cancelled meanwhile."""
        row = self.db.execute(
            "SELECT 1 FROM reminders WHERE id = ? AND due = ? AND done = 0", (reminder_id, due)
        ).fetchone()
        return row is not None

    @staticmethod
    def _reminder(row: sqlite3.Row) -> dict:
        r = dict(row)
        r["repeat"] = json.loads(r["repeat"]) if r["repeat"] else None
        return r

    def reschedule(self, reminder_id: int, due: int) -> None:
        """Move a repeating reminder on to its next occurrence (with a fresh count of failed sends)."""
        self.db.execute("UPDATE reminders SET due = ?, attempts = 0 WHERE id = ?", (due, reminder_id))
        self.db.commit()

    def mark_done(self, reminder_id: int, failed: bool = False) -> None:
        self.db.execute("UPDATE reminders SET done = ? WHERE id = ?", (2 if failed else 1, reminder_id))
        self.db.commit()

    def reminder_failed(self, reminder_id: int) -> int:
        """Count a failed send; returns the number of attempts so far."""
        self.db.execute("UPDATE reminders SET attempts = attempts + 1 WHERE id = ?", (reminder_id,))
        self.db.commit()
        return self.db.execute("SELECT attempts FROM reminders WHERE id = ?", (reminder_id,)).fetchone()[0]

    def cancel_reminder(self, reminder_id: int, chat: str) -> bool:
        cur = self.db.execute(
            "DELETE FROM reminders WHERE id = ? AND chat = ? AND done = 0", (reminder_id, chat)
        )
        self.db.commit()
        return cur.rowcount == 1
