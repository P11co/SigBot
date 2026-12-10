from sigbot.files import FileText
from sigbot.media import STICKER_MIME_TYPE
from sigbot.models import Attachment


def add(store, ts, text, chat="G==", sender="uuid-alice", name="Alice", **kw):
    store.add_message(ts=ts, chat=chat, sender=sender, sender_name=name, text=text, **kw)


def test_recent_is_oldest_first_and_respects_before(store):
    for ts in (1, 2, 3, 4):
        add(store, ts, f"m{ts}")
    add(store, 5, "other chat", chat="DM")
    assert [r["text"] for r in store.recent("G==", 2)] == ["m3", "m4"]
    assert [r["text"] for r in store.recent("G==", 10, before_ts=3)] == ["m1", "m2"]


def test_attachments_round_trip(store):
    add(store, 1, "look", attachments=[Attachment("a1", "image/png")])
    row = store.get_message(1)
    assert row["attachments"] == [Attachment("a1", "image/png")]
    assert store.get_message(999) is None


def test_voice_note_flag_round_trips_and_old_rows_default_to_false(store):
    voice = Attachment("v1", "audio/aac", "voice.m4a", is_voice_note=True)
    add(store, 1, "", attachments=[voice])
    assert store.get_message(1)["attachments"] == [voice]

    store.db.execute("""INSERT INTO messages (ts, chat, sender, sender_name, text, attachments, is_bot) VALUES (2, 'G==', 'u', 'U', '', '[{"id": "a", "content_type": "image/png"}]', 0)""")
    assert store.get_message(2)["attachments"][0].is_voice_note is False


def test_attachment_file_names_are_kept_and_old_rows_still_load(store):
    add(store, 1, "", attachments=[Attachment("f1", "application/pdf", "reservation.pdf")])
    assert store.get_message(1)["attachments"] == [Attachment("f1", "application/pdf", "reservation.pdf")]
    store.db.execute("""INSERT INTO messages (ts, chat, sender, sender_name, text, attachments, is_bot) VALUES (2, 'G==', 'u', 'U', '', '[{"id": "a", "content_type": "image/png"}]', 0)""")
    assert store.get_message(2)["attachments"] == [Attachment("a", "image/png", None)]


def test_duplicate_message_is_ignored(store):
    add(store, 1, "first")
    add(store, 1, "again")
    assert [r["text"] for r in store.recent("G==", 10)] == ["first"]


def test_search_and_prune(store):
    add(store, 1, "pizza on friday")
    add(store, 2, "no thanks")
    add(store, 3, "PIZZA again")
    assert [r["text"] for r in store.search("G==", "pizza")] == ["pizza on friday", "PIZZA again"]
    assert store.prune(before_ts=3) == 2
    assert [r["text"] for r in store.recent("G==", 10)] == ["PIZZA again"]


def old_memory(store, member, fact, chat=""):
    store.db.execute("INSERT INTO memories (member, fact, created, chat) VALUES (?, ?, 0, ?)", (member, fact, chat))
    store.db.commit()


def test_old_memories_can_be_listed_and_deleted(store):
    old_memory(store, "uuid-alice", "is vegetarian", "G==")
    old_memory(store, "uuid-bob", "hates cilantro")
    rows = store.old_memories()
    assert [(r["member"], r["fact"], r["chat"]) for r in rows] == [
        ("uuid-alice", "is vegetarian", "G=="), ("uuid-bob", "hates cilantro", ""),
    ]
    store.delete_memory(rows[0]["id"])
    assert [r["fact"] for r in store.old_memories()] == ["hates cilantro"]


def test_chat_folder_is_stored_once_and_only_the_label_changes(store):
    assert store.chat_folder("G==") is None
    store.save_chat_folder("G==", "groups/pals-abc123", "Pals")
    store.save_chat_folder("G==", "groups/other-abc123", "Renamed")
    assert store.chat_folder("G==") == {"folder": "groups/pals-abc123", "label": "Renamed"}


def test_reminders(store):
    r1 = store.add_reminder(creator="uuid-alice", chat="G==", due=100, text="book table")
    r2 = store.add_reminder(creator="uuid-bob", chat="G==", due=200, text="call mom")
    assert [r["id"] for r in store.due_reminders(now=150)] == [r1]
    store.mark_done(r1)
    assert store.due_reminders(now=150) == []
    assert [r["id"] for r in store.pending_reminders("G==")] == [r2]
    assert store.cancel_reminder(r2, chat="other") is False
    assert store.cancel_reminder(r2, chat="G==") is True
    assert store.pending_reminders("G==") == []


def test_failed_reminders_count_attempts_and_can_be_marked_failed(store):
    rid = store.add_reminder(creator="uuid-alice", chat="G==", due=1, text="x", is_group=True)
    assert store.due_reminders(now=2)[0]["is_group"] == 1
    assert store.reminder_failed(rid) == 1
    assert store.reminder_failed(rid) == 2
    store.mark_done(rid, failed=True)
    assert store.due_reminders(now=2) == []


def test_old_database_is_migrated(tmp_path):
    import sqlite3

    from sigbot.store import Store

    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE memories (id INTEGER PRIMARY KEY, member TEXT NOT NULL, fact TEXT NOT NULL, created INTEGER NOT NULL);
        CREATE TABLE reminders (id INTEGER PRIMARY KEY, creator TEXT NOT NULL, chat TEXT NOT NULL,
                                due INTEGER NOT NULL, text TEXT NOT NULL, done INTEGER NOT NULL DEFAULT 0);
        INSERT INTO memories (member, fact, created) VALUES ('uuid-alice', 'old fact', 0);
    """)
    db.commit()
    db.close()
    store = Store(path)
    old_memory(store, "uuid-alice", "new", chat="G==")
    rid = store.add_reminder(creator="uuid-alice", chat="G==", due=1, text="x", is_group=True)
    assert store.reminder_failed(rid) == 1
    store.add_reminder(creator="uuid-alice", chat="G==", due=1, text="y", repeat={"freq": "daily", "interval": 1})
    assert store.due_reminders(now=2)[1]["repeat"] == {"freq": "daily", "interval": 1}
    store.add_reminder(creator="uuid-alice", chat="G==", due=1, text="look it up", task=True)
    assert [r["task"] for r in store.due_reminders(now=2)] == [0, 0, 1]
    assert [(r["fact"], r["chat"]) for r in store.old_memories()] == [("old fact", ""), ("new", "G==")]


def test_captions_and_attachment_notes(store):
    store.set_caption("p1.jpg", "a red bicycle", now=100)
    assert store.captions(["p1.jpg", "p2.jpg"]) == {"p1.jpg": "a red bicycle"}
    row = {"attachments": [Attachment("p1.jpg", "image/jpeg"), Attachment("p2.png", "image/png"),
                           Attachment("doc.pdf", "application/pdf")]}
    assert store.attachment_notes(row) == " [photo: a red bicycle] [photo] [file: unnamed file]"
    assert store.attachment_notes({"attachments": []}) == ""


def test_attachment_notes_cover_every_kind_in_attachment_order(store):
    store.set_caption("p1.jpg", "a red bicycle", now=100)
    store.set_caption("s1", "a waving cat", now=100)
    row = {"attachments": [
        Attachment("p1.jpg", "image/jpeg"),
        Attachment("p2.png", "image/png"),
        Attachment("v1", "audio/aac", "voice.m4a", is_voice_note=True),
        Attachment("a1", "audio/mpeg", "song.mp3"),
        Attachment("vid", "video/mp4", "clip.mp4"),
        Attachment("s1", STICKER_MIME_TYPE),
        Attachment("s2", STICKER_MIME_TYPE),
        Attachment("f", "application/pdf", "notes.pdf"),
        Attachment("d", "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "report.docx"),
        Attachment("u", "application/x-unknown"),
    ]}

    assert store.attachment_notes(row) == (
        " [photo: a red bicycle] [photo] [voice note] [audio: song.mp3] [video]"
        " [sticker: a waving cat] [sticker] [file: notes.pdf]"
        " [file: report.docx] [file: unnamed file — can't open this type]"
    )


def test_prune_also_drops_old_captions(store):
    store.set_caption("old.jpg", "x", now=1)
    store.set_caption("new.jpg", "y", now=5)
    store.prune(before_ts=3000)  # ms; captions use seconds
    assert store.captions(["old.jpg", "new.jpg"]) == {"new.jpg": "y"}


def test_links_are_per_private_chat_and_can_be_renamed_and_removed(store):
    store.add_link("uuid-alice", "G==", "Pals")
    store.add_link("uuid-alice", "B==", "Book Club")
    store.add_link("uuid-bob", "G==", "Pals")
    store.add_link("uuid-alice", "G==", "Pals 2")  # linking again only refreshes the name
    assert store.links("uuid-alice") == [{"group_chat": "B==", "name": "Book Club"},
                                         {"group_chat": "G==", "name": "Pals 2"}]
    assert store.remove_link("uuid-alice", "G==") is True
    assert store.remove_link("uuid-alice", "G==") is False
    assert store.links("uuid-alice") == [{"group_chat": "B==", "name": "Book Club"}]
    assert store.links("uuid-bob") == [{"group_chat": "G==", "name": "Pals"}]


def test_polls_open_latest_first_per_chat_and_close(store):
    store.add_poll("G==", 100, "pizza or sushi?")
    store.add_poll("G==", 200, "when?")
    store.add_poll("OTHER", 300, "elsewhere?")
    assert [p["question"] for p in store.open_polls("G==")] == ["when?", "pizza or sushi?"]
    assert store.close_poll("G==", 200) is True
    assert store.close_poll("G==", 200) is False
    assert store.close_poll("G==", 300) is False  # another chat's poll
    assert [p["ts"] for p in store.open_polls("G==")] == [100]
    assert [p["ts"] for p in store.open_polls("OTHER")] == [300]


def test_range_queries_for_catch_up(store):
    add(store, 1, "hi @Al_x", sender="uuid-bob", name="Bob")
    add(store, 2, "mine", sender="+15555550111")
    add(store, 3, "@ALXX 100%", sender="uuid-bob", name="Bob")
    add(store, 4, "later", sender="uuid-alice")
    add(store, 5, "elsewhere", chat="DM", sender="uuid-alice")
    own = ("uuid-alice", "+15555550111")
    assert [r["text"] for r in store.messages_between("G==", 1, 5, 10, own)] == ["hi @Al_x", "@ALXX 100%"]
    assert store.count_between("G==", 1, 5, own) == 2
    assert store.count_between("G==", 1, 5, own, containing="@al_x") == 1  # _ and % are literal
    assert store.count_between("G==", 1, 5, (), containing="0%") == 1
    assert store.last_message_ts("G==", own, 5) == 4
    assert store.last_message_ts("G==", own, 4) == 2
    assert store.last_message_ts("G==", ("uuid-carol",), 9) is None


def test_repeating_reminders_store_their_rule_and_can_be_rescheduled(store):
    once = store.add_reminder(creator="uuid-alice", chat="G==", due=100, text="once")
    rid = store.add_reminder(creator="uuid-alice", chat="G==", due=100, text="daily", repeat={"freq": "daily", "interval": 1})
    assert [r["repeat"] for r in store.pending_reminders("G==")] == [None, {"freq": "daily", "interval": 1}]
    store.reminder_failed(rid)
    store.reschedule(rid, 200)
    row = next(r for r in store.due_reminders(now=300) if r["id"] == rid)
    assert (row["due"], row["attempts"], row["done"]) == (200, 0, 0)
    assert [r["id"] for r in store.due_reminders(now=150)] == [once]


def test_file_notes_and_file_texts(store):
    add(store, 1, "menus", attachments=[Attachment("f", "application/pdf", "menu.pdf"),
                                        Attachment("n", "application/octet-stream", "notes.md"),
                                        Attachment("v", "video/mp4", "clip.mp4"),
                                        Attachment("u", "text/plain")])
    assert store.attachment_notes(store.get_message(1)) == (
        " [file: menu.pdf] [file: notes.md] [video] [file: unnamed file]"
    )

    from sigbot.files import FileText

    store.set_file_text("f", "menu.pdf", FileText("soup", pages=2, truncated=True), now=1000)
    assert store.file_text("f") == {"name": "menu.pdf", "text": "soup", "pages": 2, "truncated": True}
    assert store.file_text("missing") is None
    store.prune(before_ts=2000 * 1000)  # older file texts go with their messages
    assert store.file_text("f") is None


def test_messages_with_attachments_newest_first_this_chat_only(store):
    add(store, 1, "a", attachments=[Attachment("x", "text/plain", "a.txt")])
    add(store, 2, "no attachment")
    add(store, 3, "b", attachments=[Attachment("y", "text/plain", "b.txt")])
    add(store, 4, "c", chat="DM", attachments=[Attachment("z", "text/plain", "c.txt")])
    assert [r["ts"] for r in store.messages_with_attachments("G==", 10)] == [3, 1]
    assert [r["ts"] for r in store.messages_with_attachments("G==", 1)] == [3]


def test_chat_models_are_per_chat(store):
    store.set_chat_model("G==", "chat", "a/model")
    store.set_chat_model("G==", "chat", "b/model")  # replaces
    store.set_chat_model("G==", "vision", "none")
    store.set_chat_model("uuid-alice", "chat", "c/model")
    assert store.chat_models("G==") == {"chat": "b/model", "vision": "none"}
    assert store.chat_models("other") == {}
    store.clear_chat_models("G==")
    assert store.chat_models("G==") == {}
    assert store.chat_models("uuid-alice") == {"chat": "c/model"}


def test_deleting_a_poll_message_removes_results_and_votes(store):
    add(store, 100, "[poll] pizza or sushi? — pizza / sushi", sender="uuid-alice")
    store.add_poll("G==", 100, "pizza or sushi?", ["pizza", "sushi"], author="uuid-alice")
    store.set_poll_vote("G==", 100, "uuid-bob", [0], 110)
    assert store.poll("G==", 100) is not None
    assert store.delete_message("G==", 100, "uuid-alice") is True
    assert store.poll("G==", 100) is None
    assert store.db.execute("SELECT COUNT(*) FROM poll_votes").fetchone()[0] == 0


def test_deleting_a_message_erases_its_reactions(store):
    add(store, 100, "hello", sender="uuid-alice")
    store.set_reaction("G==", 100, "uuid-bob", "👍", 110)
    store.set_reaction("G==", 100, "uuid-carol", "❤️", 111)
    assert store.reactions_for("G==", 100) != []
    assert store.delete_message("G==", 100, "uuid-alice") is True
    assert store.reactions_for("G==", 100) == []


def test_deleting_a_message_erases_attachment_captions_file_texts_and_transcripts(store):
    image = Attachment("img1", "image/png")
    voice = Attachment("aud1", "audio/aac", "note.m4a", is_voice_note=True)
    doc = Attachment("doc1", "application/pdf", "report.pdf")
    add(store, 100, "here you go", attachments=[image, voice, doc], sender="uuid-alice")
    store.set_caption("img1", "a caption")
    store.set_transcript("aud1", "spoken words", 1.5, "m")
    store.set_file_text("doc1", "report.pdf", FileText(text="file body", pages=1, truncated=False))
    assert store.delete_message("G==", 100, "uuid-alice") is True
    assert store.db.execute("SELECT COUNT(*) FROM captions").fetchone()[0] == 0
    assert store.db.execute("SELECT COUNT(*) FROM transcripts").fetchone()[0] == 0
    assert store.db.execute("SELECT COUNT(*) FROM file_texts").fetchone()[0] == 0


def test_deleting_a_message_erases_its_edit_history(store):
    add(store, 100, "original", sender="uuid-alice")
    store.apply_edit("G==", 100, "uuid-alice", "edited", edit_ts=200)
    assert store.db.execute("SELECT COUNT(*) FROM message_versions").fetchone()[0] > 0
    assert store.delete_message("G==", 100, "uuid-alice") is True
    assert store.db.execute("SELECT COUNT(*) FROM message_versions").fetchone()[0] == 0


def test_deletion_targeting_ts_zero_cannot_match_an_unedited_message(store):
    # edit_ts defaults to 0: a deletion event parsed with target_ts 0 must never hit the fallback lookup.
    add(store, 100, "original", sender="uuid-alice")
    assert store.delete_message("G==", 0, "uuid-alice") is False
    assert store.get_message(100, chat="G==") is not None


def test_deleting_an_ordinary_message_leaves_polls_alone(store):
    add(store, 100, "[poll] pizza or sushi? — pizza / sushi", sender="uuid-alice")
    store.add_poll("G==", 100, "pizza or sushi?", ["pizza", "sushi"], author="uuid-alice")
    add(store, 200, "unrelated", sender="uuid-alice")
    assert store.delete_message("G==", 200, "uuid-alice") is True
    assert store.poll("G==", 100) is not None


def test_prune_cleans_feedback_tables_and_link_cache(store):
    add(store, 1000, "old")
    add(store, 9999999, "new")
    store.set_reaction("G==", 1000, "uuid-bob", "👍", 1001)
    store.add_poll("G==", 1000, "old poll?", author="uuid-alice")
    store.set_poll_vote("G==", 1000, "uuid-bob", [0], 1002)
    store.set_link_text("https://example.com", "text", now=1)
    store.set_link_text("https://new.example.com", "text", now=99999)
    store.prune(before_ts=2000)
    assert store.db.execute("SELECT COUNT(*) FROM reactions").fetchone()[0] == 0
    assert store.db.execute("SELECT COUNT(*) FROM polls").fetchone()[0] == 0
    assert store.db.execute("SELECT COUNT(*) FROM poll_votes").fetchone()[0] == 0
    assert store.link_text("https://example.com", now=99999) is None
    assert store.link_text("https://new.example.com", now=99999) is not None


def test_reaction_counts_on_bot_messages(store):
    """The ops pulse derives from the table — replacements, removals and other people's messages."""
    store.add_message(ts=100, chat="G==", sender="uuid-bot", sender_name="sigbot", text="hi", is_bot=True)
    store.add_message(ts=101, chat="G==", sender="uuid-alice", sender_name="Alice", text="hey")
    store.set_reaction("G==", 100, "uuid-alice", "👍", 102)
    store.set_reaction("G==", 100, "uuid-bob", "👍", 103)
    store.set_reaction("G==", 101, "uuid-bob", "😂", 104)  # not a bot message: excluded
    assert store.reaction_counts_on_bot_messages() == {"👍": 2}
    store.set_reaction("G==", 100, "uuid-alice", "❤️", 105)  # replacement moves the count
    assert store.reaction_counts_on_bot_messages() == {"👍": 1, "❤️": 1}
    store.set_reaction("G==", 100, "uuid-bob", "👍", 106, removed=True)
    assert store.reaction_counts_on_bot_messages() == {"❤️": 1}


# --- usage metering store ---

def test_monthly_usage_aggregates_inside_the_window_only(store):
    # December 2026 in Asia/Seoul: month boundary rows sit just outside and inside the window
    from datetime import datetime
    from zoneinfo import ZoneInfo
    tz = ZoneInfo("Asia/Seoul")
    start = int(datetime(2026, 12, 1, tzinfo=tz).timestamp())
    end = int(datetime(2027, 1, 1, tzinfo=tz).timestamp())
    store.record_usage("reply", "m", "c", 100, 10, False, start - 1)       # November: out
    store.record_usage("reply", "m", "c", 200, 20, False, start)           # the first second: in
    store.record_usage("journal", "m", "c", 400, 40, False, start + 100)   # journal tokens count too
    store.record_usage("reply", "m", "c", 800, 80, False, end)             # January: out
    store.record_usage("search", "", "c", 0, 0, False, start + 200)
    store.record_usage("search", "", "c", 0, 0, False, end + 1)            # next month's search: out
    totals = store.monthly_usage(start, end)
    assert totals == {"prompt": 600, "completion": 60, "searches": 1}


def test_last_reply_usage_picks_newest_reply_row(store):
    store.record_usage("reply", "m/old", "c", 100, 10, False, 1000)
    store.record_usage("journal", "m", "c", 9000, 900, False, 1001)   # maintenance: not the conversation
    store.record_usage("reply", "m/new", "c", 200, 20, True, 1002)
    store.record_usage("reply", "m/other", "other-chat", 300, 30, False, 1003)
    row = store.last_reply_usage("c")
    assert row["model"] == "m/new" and row["prompt_tokens"] == 200 and row["estimated"] == 1
    assert store.last_reply_usage("never") is None
