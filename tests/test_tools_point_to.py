import json
from dataclasses import replace
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from fakes import FakeSignal, make_cfg

import sigbot.tools.point_to as point_to
from sigbot.models import Attachment
from sigbot.tools import ToolContext, ToolRegistry
from sigbot.tools.point_to import point_to_tool

TZ = ZoneInfo("Asia/Seoul")
NOW = datetime(2026, 10, 30, 18, 0, tzinfo=TZ)
GROUP = ToolContext("G==", "uuid-alice", "Alice", NOW, is_group=True, recipient="group.Rz09",
                    msg_ts=10**13, msg_author="+15555550111")


def ms(day, hour=12):
    return int(datetime(2026, 10, day, hour, tzinfo=TZ).timestamp() * 1000)


def add(store, ts, text, sender="uuid-bob", name="Bob", chat="G==", attachments=(), is_bot=False):
    store.add_message(ts=ts, chat=chat, sender=sender, sender_name=name, text=text,
                      attachments=attachments, is_bot=is_bot)


@pytest.fixture
def signal():
    return FakeSignal()


def registry(store, signal, caption=None, transcriber=None, cfg=None):
    return ToolRegistry([point_to_tool(store, signal, cfg or make_cfg(), caption=caption, transcriber=transcriber)])


async def run(tools, ctx=None, **args):
    ctx = replace(ctx or GROUP, actions=[])
    return await tools.run("point_to_message", json.dumps(args), ctx), ctx


async def test_points_to_the_best_text_match_with_a_quote(store, signal):
    add(store, ms(28), "the cabin is booked for friday")
    add(store, ms(29), "pizza tonight?", sender="uuid-alice", name="Alice")
    out, ctx = await run(registry(store, signal), query="cabin booked")

    assert len(signal.sent) == 1
    recipient, text, quote, _ = signal.sent[0]
    assert recipient == "group.Rz09" and text == "this one 👆"
    assert (quote.timestamp, quote.sender_uuid, quote.text) == (ms(28), "uuid-bob", "the cabin is booked for friday")
    assert ctx.actions and "cabin is booked" in out
    logged = store.get_message(5_000_001)  # FakeSignal's timestamp for the first send
    assert logged["is_bot"] == 1 and logged["text"] == "this one 👆" and logged["sender"] == "uuid-bot"


async def test_quote_author_is_the_stored_number_or_the_bot(store, signal):
    add(store, ms(28), "train leaves at 9", sender="+15555550122")
    add(store, ms(29), "I said: bring snacks", sender="uuid-bot", name="sigbot", is_bot=True)
    tools = registry(store, signal)
    await run(tools, query="train")
    await run(tools, query="snacks", sender="sigbot")
    first, second = signal.sent[0][2], signal.sent[1][2]
    assert (first.sender_number, first.sender_uuid) == ("+15555550122", None)
    assert second.sender_uuid == "uuid-bot" and second.timestamp == ms(29)


async def test_finds_photos_by_caption(store, signal):
    add(store, ms(27), "", attachments=[Attachment("bike.jpg", "image/jpeg")])
    add(store, ms(28), "", attachments=[Attachment("beach.jpg", "image/jpeg")])
    store.set_caption("bike.jpg", "A red bicycle leaning on a wall")
    store.set_caption("beach.jpg", "Friends on a sandy beach at sunset")
    out, _ = await run(registry(store, signal), query="bicycle", photos_only=True)
    assert signal.sent[0][2].timestamp == ms(27)
    assert "[photo: A red bicycle" in out


async def test_sender_and_date_filters(store, signal):
    add(store, ms(27), "pizza place on main st", sender="uuid-alice", name="Alice")
    add(store, ms(28), "pizza place near the station")
    add(store, ms(29), "pizza place by the river")
    tools = registry(store, signal)
    await run(tools, query="pizza place", sender="alice")
    await run(tools, query="pizza place", sender="Bob", date="2026-10-28")
    assert [s[2].timestamp for s in signal.sent] == [ms(27), ms(28)]


async def test_bad_date_is_an_error(store, signal):
    add(store, ms(28), "pizza")
    out, ctx = await run(registry(store, signal), query="pizza", date="next friday")
    assert out.startswith("error:") and "YYYY-MM-DD" in out
    assert signal.sent == [] and ctx.actions == []


async def test_only_this_chat_and_never_the_request_itself(store, signal):
    add(store, ms(28), "secret pizza plan", chat="uuid-bob")  # Bob's private chat
    add(store, GROUP.msg_ts, "@sigbot find the secret pizza plan", sender="uuid-alice", name="Alice")
    out, ctx = await run(registry(store, signal), query="secret pizza plan")
    assert signal.sent == [] and ctx.actions == []
    assert "no matching message" in out


async def test_several_close_matches_get_up_to_three_quoted_replies(store, signal):
    for day in (25, 26, 27, 28):
        add(store, ms(day), f"karaoke on day {day}")
    await run(registry(store, signal), query="karaoke")
    assert [s[1] for s in signal.sent] == ["this one?", "or this?", "or this?"]
    assert [s[2].timestamp for s in signal.sent] == [ms(28), ms(27), ms(26)]  # newest first on a tie


async def test_a_clearly_better_match_is_sent_alone(store, signal):
    add(store, ms(27), "karaoke friday")
    add(store, ms(28), "karaoke saturday at the new place downtown")
    add(store, ms(29), "karaoke?")
    await run(registry(store, signal), query="karaoke new place downtown")
    assert [s[2].timestamp for s in signal.sent] == [ms(28)]


async def test_finds_files_by_name(store, signal):
    add(store, ms(28), "here you go", attachments=[Attachment("f1", "application/pdf", "reservation.pdf")])
    add(store, ms(29), "thanks")
    await run(registry(store, signal), query="reservation")
    assert signal.sent[0][2].timestamp == ms(28)


async def test_searches_only_the_latest_messages(store, signal):
    add(store, ms(20), "the old ferry schedule")
    for day in (25, 26, 27):
        add(store, ms(day), "something else")
    out, _ = await run(registry(store, signal, cfg=make_cfg(point_to_scan_limit=3)), query="ferry")
    assert signal.sent == [] and "no matching message" in out


async def test_uncaptioned_photos_are_captioned_on_demand_newest_first_capped(store, signal):
    for i in range(8):
        add(store, ms(20 + i), "", attachments=[Attachment(f"p{i}.jpg", "image/jpeg")])
    asked = []

    async def caption(attachments):
        asked.append([a.id for a in attachments])
        for a in attachments:
            store.set_caption(a.id, "a dog in the snow" if a.id == "p6.jpg" else "a plate of food")

    out, _ = await run(registry(store, signal, caption), query="dog snow", photos_only=True)
    assert asked == [["p7.jpg", "p6.jpg", "p5.jpg", "p4.jpg", "p3.jpg"]]
    assert signal.sent[0][2].timestamp == ms(26)


async def test_no_captioning_when_text_already_matches(store, signal):
    add(store, ms(27), "", attachments=[Attachment("p.jpg", "image/jpeg")])
    add(store, ms(28), "dinner at 7 at the dumpling place")
    asked = []

    async def caption(attachments):
        asked.append(attachments)

    await run(registry(store, signal, caption), query="dumpling")
    assert asked == [] and signal.sent[0][2].timestamp == ms(28)


async def test_needs_something_to_look_for(store, signal):
    add(store, ms(28), "hi")
    out, _ = await run(registry(store, signal), query="  ")
    assert out.startswith("error:") and signal.sent == []


async def test_filters_alone_point_to_the_newest_matches(store, signal):
    add(store, ms(27), "", attachments=[Attachment("a.jpg", "image/jpeg")])
    add(store, ms(28), "no photo here")
    await run(registry(store, signal), query="", photos_only=True)
    assert [s[2].timestamp for s in signal.sent] == [ms(27)]


def test_english_filler_words_are_dropped_from_queries():
    from sigbot.tools.point_to import keywords
    assert keywords("find the photo of a red bicycle") == ["red", "bicycle"]
    assert keywords("cafe 카페 latte") == ["cafe", "카페", "latte"]  # any script is a keyword


def test_operator_stop_words_are_dropped_too():
    from sigbot.tools.point_to import keywords
    assert keywords("zeig mir das Foto vom Strand") == ["zeig", "mir", "das", "foto", "vom", "strand"]
    assert keywords("zeig mir das Foto vom Strand", ["Zeig", "mir", "das", "foto", "vom"]) == ["strand"]


async def test_search_stop_words_setting_applies_live(store, signal):
    cfg = make_cfg()
    add(store, ms(27), "der Strand war schön")
    add(store, ms(28), "Foto kommt gleich")
    tools = registry(store, signal, cfg=cfg)
    await run(tools, query="Foto Strand")
    assert len(signal.sent) == 2  # "foto" counts as a word: no clear winner, both quoted
    cfg.set("search_stop_words", ["foto"])
    signal.sent.clear()
    await run(tools, query="Foto Strand")
    assert [s[2].timestamp for s in signal.sent] == [ms(27)]


def test_query_description_asks_for_english_keywords_too():
    from sigbot.tools.point_to import point_to_tool
    import inspect
    assert "English" in inspect.getsource(point_to_tool)


async def test_finds_voice_notes_by_transcript(store, signal):
    add(store, ms(28), "", attachments=[Attachment("vn", "audio/aac", is_voice_note=True)])
    store.set_transcript("vn", "the picnic is at the river", 8, "hearing")
    out, _ = await run(registry(store, signal), query="picnic river")
    assert signal.sent[0][2].timestamp == ms(28)
    assert 'voice note 0:08: "the picnic is at the river"' in out
