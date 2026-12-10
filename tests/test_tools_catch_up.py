import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from fakes import FakeLLM

from sigbot.models import Attachment
from sigbot.tools import ToolContext, ToolRegistry
from sigbot.tools.catch_up import catch_up_tool

SEOUL = ZoneInfo("Asia/Seoul")
NOW = datetime(2026, 10, 30, 18, 0, tzinfo=SEOUL)  # a Friday


def ms(when: datetime) -> int:
    return int(when.timestamp() * 1000)


def at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 10, day, hour, minute, tzinfo=SEOUL)


def ctx(name="Alice", now=NOW):
    return ToolContext("G==", "uuid-alice", name, now, is_group=True, asker_ids=("uuid-alice", "+15555550111"),
                       msg_ts=ms(now))


def add(store, when, text, sender="uuid-bob", name="Bob", chat="G==", **kw):
    store.add_message(ts=ms(when), chat=chat, sender=sender, sender_name=name, text=text, **kw)


async def run(store, cfg, llm=None, args=None, memory=None, context=None):
    tools = ToolRegistry([catch_up_tool(store, llm or FakeLLM(), cfg, memory)])
    return await tools.run("catch_up", json.dumps(args or {}), context or ctx())


# --- start point and scope ---

async def test_starts_after_the_askers_last_message_in_this_chat(cfg, store):
    add(store, at(30, 11), "before alice")
    add(store, at(30, 12), "my last one", sender="+15555550111", name="Alice")  # matched by number too
    add(store, at(30, 13), "pizza tonight?")
    add(store, at(30, 14), "I'm in", sender="uuid-carol", name="Carol")
    add(store, at(30, 15), "other chat", chat="OTHER")
    add(store, at(30, 17), "alice in the other chat", sender="uuid-alice", name="Alice", chat="OTHER")
    llm = FakeLLM()

    out = await run(store, cfg, llm)

    assert out.splitlines() == [
        "Catch-up for Alice since Fri 2026-10-30 12:00 (their last message here) — 2 messages (0 mention them).",
        "[10-30 13:00] Bob: pizza tonight?",
        "[10-30 14:00] Carol: I'm in",
    ]
    assert llm.calls == []


async def test_falls_back_to_the_last_24_hours(cfg, store):
    add(store, NOW - timedelta(hours=25), "too old")
    add(store, NOW - timedelta(hours=23), "recent enough")
    add(store, at(30, 17), "alice elsewhere", sender="uuid-alice", name="Alice", chat="OTHER")

    out = await run(store, cfg)

    lines = out.splitlines()
    assert lines[0] == ("Catch-up for Alice since Thu 2026-10-29 18:00 (the last 24 hours; they haven't "
                        "written here before) — 1 message (0 mention them).")
    assert lines[1:] == ["[10-29 19:00] Bob: recent enough"]


async def test_explicit_since_in_local_time(cfg, store):
    add(store, at(30, 8), "early")
    add(store, at(30, 10), "mid-morning")
    add(store, at(30, 16), "alice spoke", sender="uuid-alice", name="Alice")
    add(store, at(30, 17), "late")

    out = await run(store, cfg, args={"since": "2026-10-30T09:00:00"})

    lines = out.splitlines()
    assert lines[0] == "Catch-up for Alice since Fri 2026-10-30 09:00 — 2 messages (0 mention them)."
    assert lines[1:] == ["[10-30 10:00] Bob: mid-morning", "[10-30 17:00] Bob: late"]


async def test_since_must_be_in_the_past(cfg, store):
    out = await run(store, cfg, args={"since": "2026-10-30T19:00:00"})
    assert out.startswith("error:") and "past" in out


async def test_nothing_missed(cfg, store):
    add(store, at(30, 17), "hi", sender="uuid-alice", name="Alice")
    out = await run(store, cfg)
    assert out.startswith("Catch-up for Alice since Fri 2026-10-30 17:00 (their last message here) — 0 messages")
    assert "nothing new" in out


# --- lines ---

async def test_mentions_of_the_asker_are_marked(cfg, store):
    add(store, at(30, 13), "@alice are you coming?")
    add(store, at(30, 14), "@Bob sure", sender="uuid-carol", name="Carol")
    add(store, at(30, 15), "ok @Alice", sender="uuid-alice", name="Alice")  # her own line: left out

    out = await run(store, cfg, args={"since": "2026-10-30T12:00:00"})

    assert out.splitlines() == [
        "Catch-up for Alice since Fri 2026-10-30 12:00 — 2 messages (1 mention them).",
        "→ YOU [10-30 13:00] Bob: @alice are you coming?",
        "[10-30 14:00] Carol: @Bob sure",
    ]


async def test_no_mention_marks_without_a_real_name(cfg, store):
    add(store, at(30, 13), "@someone hi")
    out = await run(store, cfg, args={"since": "2026-10-30T12:00:00"}, context=ctx(name="someone"))
    assert "→ YOU" not in out and "(0 mention them)" in out


async def test_photo_captions_and_poll_lines_are_included(cfg, store):
    add(store, at(30, 13), "look", attachments=[Attachment("p1.jpg", "image/jpeg")])
    store.set_caption("p1.jpg", "a red bicycle")
    add(store, at(30, 14), "[poll] Pizza? — yes / no", sender="uuid-bot", name="sigbot", is_bot=True)

    out = await run(store, cfg, args={"since": "2026-10-30T12:00:00"})

    assert out.splitlines()[1:] == [
        "[10-30 13:00] Bob: look [photo: a red bicycle]",
        "[10-30 14:00] sigbot: [poll] Pizza? — yes / no",
    ]


# --- volume ---

def add_many(store, n, start=at(30, 9)):
    for i in range(n):
        add(store, start + timedelta(seconds=i), f"msg {i}" + (" @Alice" if i % 100 == 0 else ""))


async def test_up_to_300_messages_are_returned_as_is(cfg, store):
    add_many(store, 300)
    llm = FakeLLM()
    out = await run(store, cfg, llm, args={"since": "2026-10-30T08:00:00"})
    lines = out.splitlines()
    assert lines[0] == "Catch-up for Alice since Fri 2026-10-30 08:00 — 300 messages (3 mention them)."
    assert len(lines) == 301 and lines[1] == "→ YOU [10-30 09:00] Bob: msg 0 @Alice"
    assert llm.calls == []


async def test_over_300_messages_are_summarised_in_chunks_and_a_failed_chunk_is_noted(cfg, store):
    add_many(store, 450)
    llm = FakeLLM("- Bob asked Alice about pizza", "- part three stuff <tool_call>{}</tool_call>")
    create = llm.chat.completions.create

    async def flaky(**kwargs):
        if len(llm.calls) == 1:  # the second chunk's call fails
            llm.calls.append(kwargs)
            raise RuntimeError("429 rate limited")
        return await create(**kwargs)

    llm.chat.completions.create = flaky

    out = await run(store, cfg, llm, args={"since": "2026-10-30T08:00:00"})

    assert len(llm.calls) == 3
    first = llm.calls[0]
    assert first["model"] == "test/model" and first["max_tokens"] == cfg.max_reply_tokens
    assert "tools" not in first
    system, user = first["messages"][0]["content"], first["messages"][1]["content"]
    assert "Alice" in system and "→ YOU" in system
    assert "→ YOU [10-30 09:00] Bob: msg 0 @Alice" in user and "msg 199" in user and "msg 200" not in user
    assert "msg 400" in llm.calls[2]["messages"][1]["content"]

    assert out.splitlines()[0] == "Catch-up for Alice since Fri 2026-10-30 08:00 — 450 messages (5 mention them)."
    assert "- Bob asked Alice about pizza" in out
    assert "part 2 couldn't be summarised" in out
    assert "- part three stuff" in out and "tool_call" not in out
    assert "msg 5" not in out  # raw lines are not returned


async def test_an_empty_chunk_summary_counts_as_failed(cfg, store):
    add_many(store, 301)
    out = await run(store, cfg, FakeLLM("  ", "- the rest"), args={"since": "2026-10-30T08:00:00"})
    assert "part 1 couldn't be summarised" in out and "- the rest" in out


async def test_only_the_latest_1000_messages_are_used(cfg, store):
    add_many(store, 1100)
    llm = FakeLLM(*[f"- summary {i}" for i in range(1, 6)])

    out = await run(store, cfg, llm, args={"since": "2026-10-30T08:00:00"})

    assert len(llm.calls) == 5
    assert out.splitlines()[0] == "Catch-up for Alice since Fri 2026-10-30 08:00 — 1100 messages (11 mention them)."
    assert "100 older messages" in out
    first_chunk = llm.calls[0]["messages"][1]["content"]
    raw = [line for line in first_chunk.splitlines() if "Bob: msg" in line]
    assert len(raw) == 200 and raw[0].endswith("Bob: msg 100 @Alice") and raw[-1].endswith("Bob: msg 299")
    assert "- summary 5" in out


# --- nightly journal ---

def journal_setup(store, memory):
    memory.folder("G==", "Pals", is_group=True)
    memory.write_day("G==", "2026-10-28", "# 2026-10-28\n\n- partial day journal")
    memory.write_day("G==", "2026-10-29", "# 2026-10-29\n\n- Bob booked the cabin")
    add(store, at(28, 21), "evening of the 28th")
    add(store, at(29, 10), "booking the cabin")
    add(store, at(29, 11), "done, @Alice owes 50", sender="uuid-carol", name="Carol")
    add(store, at(30, 10), "today's news")


async def test_journal_replaces_full_past_days(cfg, store, memory):
    journal_setup(store, memory)

    out = await run(store, cfg, args={"since": "2026-10-28T20:00:00"}, memory=memory)

    lines = out.splitlines()
    assert lines[0] == "Catch-up for Alice since Wed 2026-10-28 20:00 — 4 messages (1 mention them)."
    assert "[10-28 21:00] Bob: evening of the 28th" in out  # partial day: raw, not its journal
    assert "partial day journal" not in out
    assert "Journal 2026-10-29:" in out and "- Bob booked the cabin" in out
    assert "booking the cabin" not in out and "owes 50" not in out
    assert "[10-30 10:00] Bob: today's news" in out  # today is never a full past day
    assert out.index("evening of the 28th") < out.index("Journal 2026-10-29:") < out.index("today's news")


async def test_days_without_a_journal_stay_raw_and_no_folder_is_created(cfg, store, memory):
    add(store, at(29, 10), "booking the cabin")
    out = await run(store, cfg, args={"since": "2026-10-28T20:00:00"}, memory=memory)
    assert "[10-29 10:00] Bob: booking the cabin" in out and "Journal" not in out
    assert not memory.has_folder("G==") and store.chat_folder("G==") is None


# --- "hey" then "what did I miss": the asker's just-back messages don't reset the start ---

async def test_messages_after_others_last_message_dont_move_the_start(cfg, store):
    add(store, at(30, 14), "earlier", sender="uuid-alice", name="Alice")
    add(store, at(30, 15), "news while away")
    add(store, at(30, 17), "plan for saturday")
    add(store, at(30, 17, 58), "hey I'm back", sender="uuid-alice", name="Alice")
    out = await run(store, cfg)
    assert "news while away" in out and "plan for saturday" in out
    assert "hey I'm back" not in out


async def test_bot_replies_dont_count_as_someone_else(cfg, store):
    add(store, at(30, 14), "earlier", sender="uuid-alice", name="Alice")
    add(store, at(30, 15), "news while away")
    add(store, at(30, 17, 55), "hey", sender="uuid-alice", name="Alice")
    store.add_message(ts=ms(at(30, 17, 56)), chat="G==", sender="uuid-bot", sender_name="sigbot", text="hi Alice!",
                      is_bot=True)
    out = await run(store, cfg)
    assert "news while away" in out


# --- mentions match the whole name ---

async def test_mention_marking_matches_the_whole_name(cfg, store):
    add(store, at(30, 15), "@Alice see this")
    add(store, at(30, 15, 1), "@Al is that you")
    add(store, at(30, 15, 2), "@Al님 뭐해")
    add(store, at(30, 15, 3), "@Al_x not you")
    out = await run(store, cfg, context=ctx(name="Al"))
    lines = {line.split(": ", 1)[1]: line.startswith("→ YOU") for line in out.splitlines() if line.startswith(("→ YOU", "["))}
    assert lines == {"@Alice see this": False, "@Al is that you": True, "@Al님 뭐해": True, "@Al_x not you": False}
    assert "(2 mention them)" in out


async def test_summaries_use_the_chats_model_choice(cfg, store):
    cfg.models = ["group/model"]
    store.set_chat_model("G==", "chat", "group/model")
    add_many(store, 450)
    llm = FakeLLM("- part one", "- part two")
    await run(store, cfg, llm, args={"since": "2026-10-30T08:00:00"})
    assert {c["model"] for c in llm.calls} == {"group/model"}
