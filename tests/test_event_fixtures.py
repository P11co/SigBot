"""Synthetic receive events shaped like signal-cli's: which ones parse, and into what."""
import json
from pathlib import Path

import pytest

from sigbot.models import Deletion, Edit, Message, PollEvent, Reaction, parse_envelope

FIXTURES = Path(__file__).parent / "fixtures" / "events"

PARSED_FILES = (
    "1700000000000-attachments.json",
    "1700000046031-attachments.json",
    "1700000129336-text.json",
    "1700000162962-attachments.json",
    "1700000844144-attachments.json",
    "1700000860339-attachments.json",
    "1700001595085-attachments.json",
    "1700001639347-attachments.json",
    "1700001659333-attachments.json",
    "1700001687312-attachments.json",
    "1700001749822-attachments.json",
    "1700001964047-attachments.json",
    "1700002276385-previews.json",
    "1700002393282-text.json",
    "1700002965871-text.json",
    "1700003005507-text.json",
    "1700003157893-attachments.json",
    "1700004864259-attachments.json",
    "1700004893962-attachments.json",
)

DROPPED_FILES = (
    "1700000055077-sticker.json",
    "1700000129082-other.json",
    "1700000185402-reaction.json",
    "1700002297884-other.json",
    "1700002309496-reaction.json",
    "1700002326716-reaction.json",
    "1700002348926-pollCreate.json",
    "1700002356874-pollVote.json",
    "1700002357574-pollVote.json",
    "1700002360308-pollVote.json",
    "1700002398178-editMessage.json",
    "1700002926418-remoteDelete.json",
    "1700002944899-reaction.json",
    "1700002946531-reaction.json",
    "1700002971371-editMessage.json",
    "1700002976537-other.json",
    "1700002989261-pollTerminate.json",
    "1700003012099-pollVote.json",
    "1700004836595-pollVote.json",
    "1700004837458-pollVote.json",
    "1700004904107-other.json",
)

ATTACHMENT_FILES = tuple(name for name in PARSED_FILES if name.endswith("-attachments.json"))
MENTION_TEXT_FILES = ("1700002965871-text.json", "1700003005507-text.json")

ATTACHMENT_NOTES = {
    "1700000000000-attachments.json": " [video]",
    "1700000046031-attachments.json": " [photo]",
    "1700000162962-attachments.json": " [file: <filename>]",
    "1700000844144-attachments.json": " [video] [video]",
    "1700000860339-attachments.json": " [photo]",
    "1700001595085-attachments.json": " [photo]",
    "1700001639347-attachments.json": " [file: <filename>]",
    "1700001659333-attachments.json": " [audio: <filename>]",
    "1700001687312-attachments.json": " [file: <filename> — can't open this type]",
    "1700001749822-attachments.json": " [file: <filename>]",
    "1700001964047-attachments.json": " [photo]",
    "1700003157893-attachments.json": " [file: <filename>]",
    "1700004864259-attachments.json": " [voice note]",
    "1700004893962-attachments.json": " [voice note]",
}


def load_event(name):
    return json.loads((FIXTURES / name).read_text())


def test_fixture_set_is_complete():
    files = sorted(path.name for path in FIXTURES.glob("*.json"))
    assert len(files) == 40
    assert files == sorted(PARSED_FILES + DROPPED_FILES)
    assert len(ATTACHMENT_FILES) == 14
    assert sum(name.endswith("-text.json") for name in PARSED_FILES) == 4
    assert "1700002276385-previews.json" in PARSED_FILES


def test_parse_envelope_accepts_message_and_feedback_shapes():
    kinds = {}
    for path in sorted(FIXTURES.glob("*.json")):
        event = parse_envelope(json.loads(path.read_text()))
        kinds[path.name] = type(event).__name__ if event is not None else "dropped"

    assert kinds["1700000055077-sticker.json"] == "Message"
    assert kinds["1700002297884-other.json"] == "Message"
    assert kinds["1700000185402-reaction.json"] == "Reaction"
    assert kinds["1700002348926-pollCreate.json"] == "PollEvent"
    assert kinds["1700002356874-pollVote.json"] == "PollEvent"
    assert kinds["1700002398178-editMessage.json"] == "Edit"
    assert kinds["1700002926418-remoteDelete.json"] == "Deletion"
    assert kinds["1700002989261-pollTerminate.json"] == "PollEvent"
    assert sum(1 for kind in kinds.values() if kind == "Reaction") == 5
    assert sum(1 for kind in kinds.values() if kind == "PollEvent") == 8
    assert sum(1 for kind in kinds.values() if kind == "Edit") == 2
    assert sum(1 for kind in kinds.values() if kind == "dropped") == 3


@pytest.mark.parametrize("filename", ATTACHMENT_FILES)
def test_attachment_fixtures_keep_timestamps_counts_and_content_types(filename):
    raw = load_event(filename)
    data = raw["envelope"]["dataMessage"]
    msg = parse_envelope(raw)

    assert msg is not None
    assert msg.timestamp == data["timestamp"]
    assert len(msg.attachments) == len(data["attachments"])
    assert [a.id for a in msg.attachments] == [a["id"] for a in data["attachments"]]
    assert [a.content_type for a in msg.attachments] == [a.get("contentType", "") for a in data["attachments"]]


@pytest.mark.parametrize("filename", ATTACHMENT_FILES)
def test_every_attachment_fixture_gets_a_nonempty_note(store, filename):
    msg = parse_envelope(load_event(filename))

    assert msg is not None
    store.add_message(
        ts=msg.timestamp,
        chat="G==",
        sender="uuid-alice",
        sender_name="Alice",
        text=msg.text,
        attachments=msg.attachments,
    )
    notes = store.attachment_notes(store.get_message(msg.timestamp))
    assert notes == ATTACHMENT_NOTES[filename]
    assert notes.strip()


def test_voice_notes_parse_as_aac_attachments_with_the_voice_flag():
    group_raw = load_event("1700004864259-attachments.json")
    private_raw = load_event("1700004893962-attachments.json")
    group_msg = parse_envelope(group_raw)
    private_msg = parse_envelope(private_raw)
    mp3_msg = parse_envelope(load_event("1700001659333-attachments.json"))

    assert group_raw["envelope"]["dataMessage"]["attachments"][0]["isVoiceNote"] is True
    assert private_raw["envelope"]["dataMessage"]["attachments"][0]["isVoiceNote"] is True
    assert group_msg is not None
    assert private_msg is not None
    assert mp3_msg is not None
    assert len(group_msg.attachments) == len(private_msg.attachments) == 1
    assert group_msg.attachments[0].content_type == "audio/aac"
    assert private_msg.attachments[0].content_type == "audio/aac"
    assert group_msg.attachments[0].is_voice_note is True
    assert private_msg.attachments[0].is_voice_note is True
    assert mp3_msg.attachments[0].is_voice_note is False


def test_private_voice_note_and_at_least_one_group_attachment_membership():
    private_msg = parse_envelope(load_event("1700004893962-attachments.json"))

    assert private_msg is not None
    assert private_msg.group_id is None

    group_ids = []
    for filename in ATTACHMENT_FILES:
        msg = parse_envelope(load_event(filename))
        assert msg is not None
        group_ids.append(msg.group_id)
    assert "group-1" in group_ids


@pytest.mark.parametrize("filename", MENTION_TEXT_FILES)
def test_mention_text_fixtures_parse_one_mention(filename):
    raw = load_event(filename)
    data = raw["envelope"]["dataMessage"]
    msg = parse_envelope(raw)

    assert msg is not None
    assert len(data["mentions"]) == 1
    assert len(msg.mentions) == 1
    mention = data["mentions"][0]
    assert msg.mentions[0].uuid == mention.get("uuid")
    assert msg.mentions[0].number == mention.get("number")
    assert msg.mentions[0].start == mention.get("start", 0)
    assert msg.mentions[0].length == mention.get("length", 1)
