"""Signal feedback events (reactions, edits, deletions, polls) update the stored history."""
from sigbot.models import Deletion, Edit, Mention, PollEvent, Preview, Reaction
from sigbot.router import Router


def make_router(cfg, store, calls):
    async def handler(msg, chat, text):
        calls.append((msg, chat, text))
    return Router(cfg, store, handler)


def add_message(store, ts=100, text="hello", attachments=(), previews=()):
    store.add_message(ts=ts, chat="G==", sender="uuid-alice", sender_name="Alice", text=text,
                      attachments=attachments, previews=previews)


async def test_reaction_change_replacement_removal_and_history(cfg, store):
    add_message(store)
    router = make_router(cfg, store, [])
    await router.on_event(Reaction("G==", 100, "uuid-alice", "uuid-bob", "👍", False, 101))
    await router.on_event(Reaction("G==", 100, "uuid-alice", "uuid-bob", "❤️", False, 102))
    row = store.get_message(100)
    assert "❤️" in store.line_notes(row) and "👍" not in store.line_notes(row)
    await router.on_event(Reaction("G==", 100, "uuid-alice", "uuid-bob", "❤️", True, 103))
    assert "[reactions:" not in store.line_notes(store.get_message(100))


async def test_deletion_removes_message_and_derived_rows_only_for_author(cfg, store):
    from sigbot.models import Attachment
    att = Attachment("a1", "audio/wav", "voice.wav", is_voice_note=True)
    add_message(store, attachments=[att])
    store.set_transcript("a1", "secret", 1, "m")
    assert not store.delete_message("G==", 100, "uuid-bob")
    assert store.get_message(100) is not None
    router = make_router(cfg, store, [])
    await router.on_event(Deletion("G==", 100, "uuid-alice"))
    assert store.get_message(100) is None
    assert store.transcripts(["a1"]) == {}
    assert store.search("G==", "secret") == []


async def test_edit_updates_history_and_added_mention_replies_once(cfg, store):
    from sigbot.models import Message
    add_message(store, text="hello")
    calls=[]
    router = make_router(cfg, store, calls)
    edit = Message(105, "uuid-alice", "+1", "Alice", "￼ hi", group_id="G==",
                   mentions=(Mention("uuid-bot", "+15555550100", 0, 1),))
    await router.on_event(Edit("G==", 100, "uuid-alice", edit))
    assert store.get_message(100)["text"] == "@sigbot hi"
    assert store.get_message(100)["edited"] is True
    await router.workers.idle()
    assert len(calls) == 1 and calls[0][0].timestamp == 100 and calls[0][2] == "@sigbot hi"


async def test_edit_chain_keeps_every_version_and_history_shows_them(cfg, store):
    """User decision: the bot keeps the full edit chain — Signal exposes it to every chat member,
    so the bot interpreting the latest while knowing the evolution is parity with human memory."""
    from sigbot.models import Message
    add_message(store, text="let's meet at 7")
    router = make_router(cfg, store, [])
    first = Message(105, "uuid-alice", "+1", "Alice", "let's meet at 8", group_id="G==")
    second = Message(106, "uuid-alice", "+1", "Alice", "let's meet at 9", group_id="G==")
    await router.on_event(Edit("G==", 100, "uuid-alice", first))
    await router.on_event(Edit("G==", 100, "uuid-alice", second))
    row = store.get_message(100)
    assert row["text"] == "let's meet at 9"  # the latest version is what the bot interprets
    assert store.versions("G==", 100) == ["let's meet at 7", "let's meet at 8", "let's meet at 9"]
    notes = store.line_notes(row)
    assert '"let\'s meet at 7"' in notes and '"let\'s meet at 8"' in notes and "earlier" in notes


async def test_unedited_messages_have_no_chain(store):
    add_message(store)
    assert store.versions("G==", 100) == []
    assert "[edited" not in store.line_notes(store.get_message(100))


async def test_deletion_erases_the_whole_version_chain(cfg, store):
    from sigbot.models import Message
    add_message(store, text="first")
    router = make_router(cfg, store, [])
    await router.on_event(Edit("G==", 100, "uuid-alice",
                               Message(105, "uuid-alice", "+1", "Alice", "second", group_id="G==")))
    assert store.versions("G==", 100)
    await router.on_event(Deletion("G==", 100, "uuid-alice"))
    assert store.versions("G==", 100) == []  # deletion is the erasure tool: nothing survives it


async def test_prune_removes_versions_with_their_messages(cfg, store):
    from sigbot.models import Message
    add_message(store, ts=50, text="old")
    router = make_router(cfg, store, [])
    await router.on_event(Edit("G==", 50, "uuid-alice",
                               Message(60, "uuid-alice", "+1", "Alice", "old edited", group_id="G==")))
    assert store.versions("G==", 50)
    store.prune(1000)
    assert store.versions("G==", 50) == []


def test_get_message_scoped_to_chat_cannot_cross_chats(store):
    """A quote/reaction lookup carrying another chat's timestamp must not surface that chat's
    message — timestamps are only millisecond-grain, so scoping is the isolation, not luck."""
    add_message(store, ts=100, text="chat g's secret")
    store.add_message(ts=100, chat="OTHER", sender="uuid-mallory", sender_name="Mallory", text="other chat")
    assert store.get_message(100, "G==")["text"] == "chat g's secret"
    assert store.get_message(100, "UNRELATED") is None


async def test_reaction_targeting_the_edit_timestamp_attaches_to_the_message(cfg, store):
    """If Signal targets the edit event's timestamp (verified for deletions), reactions to an
    edited message must still land on it rather than being silently lost."""
    from sigbot.models import Message
    add_message(store, text="hello")
    router = make_router(cfg, store, [])
    await router.on_event(Edit("G==", 100, "uuid-alice",
                               Message(105, "uuid-alice", "+1", "Alice", "hello again", group_id="G==")))
    await router.on_event(Reaction("G==", 105, "uuid-alice", "uuid-bob", "👍", False, 106))
    assert "👍" in store.line_notes(store.get_message(100))


async def test_second_edit_targeting_the_edit_timestamp_applies(cfg, store):
    """A second edit may target the first edit's timestamp; it must version the message either way."""
    from sigbot.models import Message
    add_message(store, text="one")
    router = make_router(cfg, store, [])
    await router.on_event(Edit("G==", 100, "uuid-alice",
                               Message(105, "uuid-alice", "+1", "Alice", "two", group_id="G==")))
    await router.on_event(Edit("G==", 105, "uuid-alice",
                               Message(106, "uuid-alice", "+1", "Alice", "three", group_id="G==")))
    assert store.get_message(100)["text"] == "three"
    assert store.versions("G==", 100) == ["one", "two", "three"]


async def test_edit_without_new_mention_does_not_reply(cfg, store):
    from sigbot.models import Message
    add_message(store, text="hello")
    calls=[]
    router = make_router(cfg, store, calls)
    edit = Message(105, "uuid-alice", "+1", "Alice", "hello again", group_id="G==")
    await router.on_event(Edit("G==", 100, "uuid-alice", edit))
    assert store.get_message(100)["text"] == "hello again"
    assert calls == []


async def test_poll_votes_results_and_close(cfg, store):
    router = make_router(cfg, store, [])
    await router.on_event(PollEvent("create", "G==", 200, "uuid-alice", 200, "Lunch?", ("pizza", "sushi")))
    await router.on_event(PollEvent("vote", "G==", 200, "uuid-alice", 201, votes=(0,)))
    await router.on_event(PollEvent("vote", "G==", 200, "uuid-bob", 202, votes=(1,)))
    await router.on_event(PollEvent("vote", "G==", 200, "uuid-bob", 203, votes=(0, 1)))
    poll = store.poll("G==", 200)
    assert poll["votes"][1]["options"] == [0, 1]
    assert store.get_message(200)["text"] == "[poll] Lunch? — pizza / sushi"
    await router.on_event(PollEvent("end", "G==", 200, "uuid-alice", 204))
    assert store.poll("G==", 200)["closed"] is True


async def test_only_the_author_can_close_a_poll_and_votes_after_close_are_rejected(cfg, store):
    router = make_router(cfg, store, [])
    await router.on_event(PollEvent("create", "G==", 200, "uuid-alice", 200, "Lunch?", ("pizza", "sushi")))
    await router.on_event(PollEvent("end", "G==", 200, "uuid-bob", 210))  # not the author
    assert store.poll("G==", 200)["closed"] is False
    await router.on_event(PollEvent("end", "G==", 200, "uuid-alice", 211))
    assert store.poll("G==", 200)["closed"] is True
    await router.on_event(PollEvent("vote", "G==", 200, "uuid-bob", 212, votes=(0,)))
    assert store.poll("G==", 200)["votes"] == []  # the results are final once closed


async def test_deletion_clears_cached_link_pages_nothing_else_posts(cfg, store):
    add_message(store, text="look at https://example.com/page")
    store.db.execute("INSERT INTO link_texts VALUES (?, ?, ?, ?)", ("https://example.com/page", "content", "t", 1))
    store.db.commit()
    router = make_router(cfg, store, [])
    await router.on_event(Deletion("G==", 100, "uuid-alice"))
    assert store.db.execute("SELECT COUNT(*) AS n FROM link_texts").fetchone()["n"] == 0


async def test_deletion_keeps_cached_link_pages_another_message_posts(cfg, store):
    add_message(store, text="look at https://example.com/page")
    store.add_message(ts=200, chat="G==", sender="uuid-bob", sender_name="Bob",
                      text="yes https://example.com/page is great")
    store.db.execute("INSERT INTO link_texts VALUES (?, ?, ?, ?)", ("https://example.com/page", "content", "t", 1))
    store.db.commit()
    router = make_router(cfg, store, [])
    await router.on_event(Deletion("G==", 100, "uuid-alice"))
    assert store.db.execute("SELECT COUNT(*) AS n FROM link_texts").fetchone()["n"] == 1


def test_previews_appear_in_history_notes(store):
    add_message(store, previews=[Preview("https://example.com", "Example", "A page")])
    assert "[link: Example — A page]" in store.line_notes(store.get_message(100))


async def test_feedback_from_unserved_chats_is_ignored(cfg, store):
    router = make_router(cfg, store, [])
    await router.on_event(PollEvent("create", "OTHER", 200, "uuid-alice", 200, "Lunch?", ("a", "b")))
    assert store.poll("OTHER", 200) is None


async def test_deleting_an_edited_message_uses_the_edit_event_timestamp(cfg, store):
    from sigbot.models import Message
    add_message(store, text="hello")
    calls=[]
    router = make_router(cfg, store, calls)
    edit = Message(105, "uuid-alice", "+1", "Alice", "hello again", group_id="G==")
    await router.on_event(Edit("G==", 100, "uuid-alice", edit))
    await router.on_event(Deletion("G==", 105, "uuid-alice"))
    assert store.get_message(100) is None


def test_contact_card_and_sticker_are_messages():
    import json
    from sigbot.models import parse_envelope
    contact = parse_envelope(json.load(open("tests/fixtures/events/1700002297884-other.json")))
    sticker = parse_envelope(json.load(open("tests/fixtures/events/1700000055077-sticker.json")))
    assert contact is not None and contact.text == "[contact card]"
    assert sticker is not None and sticker.attachments[0].content_type == "application/x-signal-sticker"


def test_poll_vote_actor_is_the_envelope_source_not_the_poll_author():
    import json
    from sigbot.models import parse_envelope
    vote = parse_envelope(json.load(open("tests/fixtures/events/1700003012099-pollVote.json")))
    assert vote.actor == "uuid-1"


def test_learn_identity_and_number_for(store):
    store.learn_identity("uuid-1", "+15555550101")
    assert store.number_for("uuid-1") == "+15555550101"
    store.learn_identity("", "+15555550102")  # incomplete pairs are not stored
    store.learn_identity("uuid-2", "")
    assert store.number_for("uuid-2") is None
    store.learn_identity("uuid-1", "+15555550102")  # re-registered number: last writer wins
    assert store.number_for("uuid-1") == "+15555550102"


async def test_private_deletion_applies_when_allowlist_has_number_not_uuid(cfg, store):
    """The message path accepts uuid-or-number, but feedback events carry only the UUID;
    without resolution, deletions/edits/reactions in private chats are silently dropped."""
    from sigbot.models import Message
    cfg.dm_allowlist = ["+15555550101"]
    router = make_router(cfg, store, [])
    await router.on_message(Message(1000, "uuid-alice", "+15555550101", "Alice", "secret", group_id=None))
    assert store.get_message(1000) is not None
    await router.on_event(Deletion("uuid-alice", 1000, "uuid-alice"))
    assert store.get_message(1000) is None


async def test_private_deletion_from_unknown_uuid_is_dropped(cfg, store):
    """Control: resolution must not widen the allowlist — unknown people stay unserved."""
    cfg.dm_allowlist = ["+15555550101"]
    router = make_router(cfg, store, [])
    add_message(store)
    await router.on_event(Deletion("uuid-stranger", 100, "uuid-stranger"))
    # the chat key doesn't even match, but the point is no exception and no cross-chat effect
    assert store.get_message(100) is not None
