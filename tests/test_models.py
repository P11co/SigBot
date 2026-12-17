from sigbot.models import Mention, parse_envelope, render_mentions, utf16_len

GROUP_EVENT = {
    "envelope": {
        "source": "+15555550101",
        "sourceNumber": "+15555550101",
        "sourceUuid": "uuid-alice",
        "sourceName": "Alice",
        "timestamp": 1000,
        "dataMessage": {
            "timestamp": 1000,
            "message": "￼ what's this",
            "groupInfo": {"groupId": "G==", "type": "DELIVER"},
            "mentions": [
                {"name": "+15555550100", "number": "+15555550100", "uuid": "uuid-bot", "start": 0, "length": 1}
            ],
            "quote": {
                "id": 900,
                "author": "+15555550102",
                "authorNumber": "+15555550102",
                "authorUuid": "uuid-bob",
                "text": "pizza tonight?",
                "attachments": [],
            },
            "attachments": [
                {"contentType": "image/jpeg", "filename": "a.jpg", "id": "att1.jpg", "size": 10}
            ],
        },
    },
    "account": "+15555550100",
}


def test_parses_group_message():
    msg = parse_envelope(GROUP_EVENT)
    assert msg.sender == "uuid-alice"
    assert msg.sender_number == "+15555550101"
    assert msg.sender_name == "Alice"
    assert msg.group_id == "G=="
    assert msg.timestamp == 1000
    assert msg.mentions[0].uuid == "uuid-bot"
    assert msg.quote.timestamp == 900
    assert msg.quote.author_uuid == "uuid-bob"
    assert msg.quote.text == "pizza tonight?"
    assert msg.attachments[0].id == "att1.jpg"
    assert msg.attachments[0].is_image


def test_direct_message_has_no_group():
    event = {"envelope": {"sourceUuid": "uuid-alice", "dataMessage": {"timestamp": 5, "message": "hi"}}}
    msg = parse_envelope(event)
    assert msg.group_id is None
    assert msg.text == "hi"


def test_ignores_events_that_are_not_chat_messages():
    assert parse_envelope({"envelope": {"typingMessage": {"action": "STARTED"}}}) is None
    assert parse_envelope({"envelope": {"receiptMessage": {}}}) is None
    assert parse_envelope({"envelope": {"dataMessage": {"reaction": {"emoji": "👍"}}}}) is not None


def test_render_mentions_replaces_placeholder():
    out = render_mentions("￼ hi", (Mention("uuid-bot", None, 0, 1),), lambda m: "sigbot")
    assert out == "@sigbot hi"


def test_render_mentions_uses_utf16_offsets():
    # 😀 is two UTF-16 code units, so the placeholder starts at offset 3
    out = render_mentions("😀 ￼ hi", (Mention("u", None, 3, 1),), lambda m: "sigbot")
    assert out == "😀 @sigbot hi"


def test_utf16_len_counts_surrogate_pairs():
    assert utf16_len("@Bob") == 4
    assert utf16_len("😀") == 2


def test_numeric_string_quote_id_coerces_to_int():
    import copy

    event = copy.deepcopy(GROUP_EVENT)
    event["envelope"]["dataMessage"]["quote"]["id"] = "900"
    assert parse_envelope(event).quote.timestamp == 900
