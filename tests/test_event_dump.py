"""Raw-event capture: redaction, chat selection, kind guesses and the off-by-default switch."""
import json
import re

import sigbot.main as main
from sigbot.event_dump import EventDumper, chats_from_env, event_chat, event_kind, redact_event

PHONE_1 = "+15555550101"
PHONE_2 = "+15555550102"
UUID_1 = "11111111-2222-3333-4444-555555555555"
UUID_2 = "22222222-3333-4444-5555-666666666666"
UUID_3 = "33333333-4444-5555-6666-777777777777"
GROUP_ID = "aBcDeFgHiJkLmNoPqRsTuVwXyZ1234567890=="


def rich_event():
    return {
        "account": PHONE_1,
        "envelope": {
            "sourceNumber": PHONE_1,
            "sourceUuid": UUID_1,
            "sourceName": "Real Name",
            "timestamp": 1_760_000_000_000,
            "dataMessage": {
                "timestamp": 1_760_000_000_001,
                "message": "secret text",
                "groupInfo": {"groupId": GROUP_ID, "type": "DELIVER"},
                "mentions": [{"uuid": UUID_2, "number": PHONE_2, "start": 0, "length": 1}],
                "quote": {
                    "id": 1_759_999_999_999, "authorUuid": UUID_3, "authorNumber": PHONE_2, "text": "quoted secret",
                },
                "previews": [{
                    "url": "https://example.com/private-page",
                    "title": "Private title",
                    "description": "Private description",
                    "image": {"id": "preview-image-id", "contentType": "image/jpeg", "size": 123},
                }],
                "attachments": [{
                    "id": "attachment-id-123",
                    "contentType": "image/jpeg",
                    "filename": "secret-filename.jpg",
                    "size": 12345,
                    "isVoiceNote": False,
                }],
                "customUnknown": "kept",
            },
        },
    }


def digit_run_violations(value, path=()):
    if isinstance(value, dict):
        out = []
        for key, child in value.items():
            out += digit_run_violations(child, (*path, key))
        return out
    if isinstance(value, list):
        out = []
        for child in value:
            out += digit_run_violations(child, path)
        return out

    key = path[-1] if path else ""
    timestamp = key.lower().endswith("timestamp") or key == "ts" or (key == "id" and "quote" in path)
    if isinstance(value, int) and not timestamp and len(str(value)) >= 8:
        return [(path, str(value))]
    if isinstance(value, str) and not timestamp:
        return [(path, run) for run in re.findall(r"\d{8,}", value)]
    return []


def test_redactor_removes_private_values_and_keeps_the_event_shape():
    raw = rich_event()
    clean = redact_event(raw)

    env = clean["envelope"]
    data = env["dataMessage"]
    assert clean["account"] == env["sourceNumber"] == "<phone-1>"  # stable within the file
    assert data["mentions"][0]["number"] == data["quote"]["authorNumber"] == "<phone-2>"
    assert env["sourceUuid"] == "uuid-1"
    assert data["mentions"][0]["uuid"] == "uuid-2"
    assert data["quote"]["authorUuid"] == "uuid-3"
    assert data["groupInfo"]["groupId"] == "group-1"
    assert data["message"] == "<text 11 chars>"
    assert data["quote"]["text"] == "<text 13 chars>"
    assert env["sourceName"] == "<name>"

    preview = data["previews"][0]
    assert preview["url"] == preview["title"] == preview["description"] == "<redacted>"
    assert preview["image"]["id"] == "preview-image-id"  # attachment metadata is kept wherever it appears
    assert preview["image"]["contentType"] == "image/jpeg"
    attachment = data["attachments"][0]
    assert attachment["id"] == "attachment-id-123"
    assert attachment["contentType"] == "image/jpeg"
    assert attachment["size"] == 12345
    assert attachment["isVoiceNote"] is False
    assert attachment["filename"] == "<filename>"
    assert "customUnknown" in data  # unknown keys stay; unknown string values are redacted
    assert data["customUnknown"] == "<redacted>"
    assert data["timestamp"] == 1_760_000_000_001
    assert data["quote"]["id"] == 1_759_999_999_999

    serialized = json.dumps(clean, ensure_ascii=False)
    for original in (
        PHONE_1, PHONE_2, UUID_1, UUID_2, UUID_3, GROUP_ID, "secret text", "quoted secret",
        "https://example.com/private-page", "Private title", "Private description", "Real Name",
        "secret-filename.jpg",
    ):
        assert original not in serialized
    assert digit_run_violations(clean) == []
    assert raw["envelope"]["sourceUuid"] == UUID_1  # the input wasn't mutated


def test_empty_message_text_stays_empty_so_attachment_only_events_keep_their_shape():
    raw = {"envelope": {"dataMessage": {"message": "", "attachments": [{"id": "a1"}]}}}
    assert redact_event(raw)["envelope"]["dataMessage"]["message"] == ""


def test_contact_and_poll_text_is_redacted_even_under_keys_the_parser_does_not_know_yet():
    raw = {"envelope": {"dataMessage": {
        "contacts": [{
            "name": {"givenName": "Alice", "familyName": "Example"},
            "numbers": [{"type": "CELL", "number": PHONE_1}],
            "emails": [{"type": "HOME", "value": "alice@example.com"}],
            "organization": "Example Org",
        }],
        "pollCreate": {"question": "Lunch?", "options": ["a", "b"]},
    }}}
    data = redact_event(raw)["envelope"]["dataMessage"]

    contact = data["contacts"][0]
    assert contact["name"] == {"givenName": "<name>", "familyName": "<name>"}
    assert contact["numbers"][0] == {"type": "CELL", "number": "<phone-1>"}
    assert contact["emails"][0] == {"type": "HOME", "value": "<redacted>"}
    assert contact["organization"] == "<redacted>"
    assert data["pollCreate"] == {"question": "<text 6 chars>", "options": ["<redacted>", "<redacted>"]}


def test_event_kind_is_guessed_from_the_keys_present():
    def with_data(data):
        return {"envelope": {"dataMessage": data}}

    assert event_kind(with_data({"reaction": {"emoji": "👍"}})) == "reaction"
    assert event_kind(with_data({"remoteDelete": {"timestamp": 1}})) == "remoteDelete"
    assert event_kind({"envelope": {"editMessage": {"dataMessage": {"message": "new"}}}}) == "editMessage"
    assert event_kind(with_data({"sticker": {"packId": "p", "stickerId": 1}})) == "sticker"
    assert event_kind(with_data({"previews": [{"url": "https://example.com"}]})) == "previews"
    assert event_kind(with_data({"pollVote": {"vote": 1}})) == "pollVote"
    assert event_kind(with_data({"attachments": [{"id": "a1"}]})) == "attachments"
    assert event_kind(with_data({"message": "hello"})) == "text"
    assert event_kind(with_data({})) == "other"


def test_chats_from_env_is_a_comma_separated_list_and_unset_means_off():
    assert chats_from_env(None) == set()
    assert chats_from_env("") == set()
    assert chats_from_env(" G== , uuid-alice,, ") == {"G==", "uuid-alice"}


def reaction_event(group, ts, sender="uuid-alice"):
    data = {
        "timestamp": ts,
        "reaction": {"emoji": "👍", "targetAuthorUuid": "uuid-bob", "targetSentTimestamp": ts - 10},
    }
    if group:
        data["groupInfo"] = {"groupId": group}
    return {
        "envelope": {
            "sourceUuid": sender,
            "sourceNumber": PHONE_1,
            "sourceName": "Alice",
            "timestamp": ts,
            "dataMessage": data,
        },
    }


class RouterSink:
    async def on_message(self, msg):
        pass


async def test_pump_dumps_only_selected_chats_before_parsing(tmp_path):
    class Source:
        async def receive(self):
            yield reaction_event("G==", 1_760_000_000_000)
            yield reaction_event("H==", 1_760_000_000_100)
            yield reaction_event(None, 1_760_000_000_200, sender="uuid-alice")
            yield reaction_event(None, 1_760_000_000_300, sender="uuid-stranger")

    dumper = EventDumper({"G==", "uuid-alice"}, tmp_path)
    await main.pump(Source(), RouterSink(), event_dumper=dumper)

    assert sorted(path.name for path in tmp_path.glob("*.json")) == [
        "1760000000000-reaction.json",
        "1760000000200-reaction.json",
    ]
    dumped = json.loads((tmp_path / "1760000000000-reaction.json").read_text())
    assert dumped["envelope"]["sourceUuid"] == "uuid-1"
    assert dumped["envelope"]["dataMessage"]["groupInfo"]["groupId"] == "group-1"
    assert dumped["envelope"]["dataMessage"]["reaction"]["targetSentTimestamp"] == 1_759_999_999_990


async def test_pump_reads_the_dump_chat_list_from_the_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("SIGBOT_DUMP_EVENTS", "G==")
    monkeypatch.chdir(tmp_path)

    class Source:
        async def receive(self):
            yield reaction_event("G==", 1_760_000_000_000)

    await main.pump(Source(), RouterSink())
    assert (tmp_path / "data" / "events" / "1760000000000-reaction.json").is_file()


async def test_dump_is_off_by_default(tmp_path, monkeypatch):
    monkeypatch.delenv("SIGBOT_DUMP_EVENTS", raising=False)
    monkeypatch.chdir(tmp_path)

    class Source:
        async def receive(self):
            yield reaction_event("G==", 1_760_000_000_000)

    await main.pump(Source(), RouterSink())
    assert not (tmp_path / "data" / "events").exists()


def test_event_chat_reads_typing_message_group_ids():
    """Typing events carry typingMessage.groupId, not groupInfo.groupId — without reading it the
    chat falls back to the sender and typing in an unlisted friends' group can be dumped."""
    event = {"envelope": {"sourceUuid": UUID_1, "typingMessage": {"groupId": GROUP_ID, "action": "STARTED"}}}
    assert event_chat(event) == GROUP_ID
    dm_event = {"envelope": {"sourceUuid": UUID_1, "typingMessage": {"action": "STARTED"}}}
    assert event_chat(dm_event) == UUID_1  # no group: the private chat fallback is correct


def test_event_chat_finds_group_ids_inside_edit_events():
    raw = {
        "envelope": {
            "sourceUuid": "uuid-alice",
            "editMessage": {"dataMessage": {"groupInfo": {"groupId": "G=="}}},
        },
    }
    assert event_chat(raw) == "G=="
