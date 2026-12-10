import json
from dataclasses import replace
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from fakes import FakeSignal

from sigbot.tools import ToolContext, ToolRegistry
from sigbot.tools.actions import action_tools

NOW = datetime(2026, 10, 30, 18, 0, tzinfo=ZoneInfo("Asia/Seoul"))
GROUP = ToolContext("G==", "uuid-alice", "Alice", NOW, is_group=True, recipient="group.Rz09",
                    msg_ts=1000, msg_author="+15555550111", quote_ts=900, quote_author="uuid-bob")
PRIVATE = ToolContext("uuid-alice", "uuid-alice", "Alice", NOW, recipient="+15555550111", msg_ts=2000, msg_author="+15555550111")


@pytest.fixture
def signal():
    return FakeSignal()


@pytest.fixture
def tools(signal, store):
    return ToolRegistry(action_tools(signal, store, bot_uuid="uuid-bot", bot_name="sigbot"))


def fresh(ctx):
    return replace(ctx, actions=[])


async def run(tools, name, ctx, **args):
    return await tools.run(name, json.dumps(args), ctx)


def test_tool_names(tools):
    assert [s["function"]["name"] for s in tools.specs()] == ["react", "create_poll", "poll_results", "close_poll", "pin_message"]


# --- react ---

async def test_react_to_the_trigger_by_default(tools, signal):
    ctx = fresh(GROUP)
    out = await run(tools, "react", ctx, emoji="👍")
    assert not out.startswith("error")
    assert signal.actions == [("react", "group.Rz09", "👍", "+15555550111", 1000)]
    assert ctx.actions and "👍" in ctx.actions[0]


async def test_react_to_the_quoted_message(tools, signal):
    await run(tools, "react", fresh(GROUP), emoji="😂", target="quoted")
    assert signal.actions == [("react", "group.Rz09", "😂", "uuid-bob", 900)]


async def test_react_to_quoted_without_a_quote_is_an_error(tools, signal):
    ctx = fresh(PRIVATE)
    out = await run(tools, "react", ctx, emoji="👍", target="quoted")
    assert out.startswith("error:") and "quote" in out
    assert signal.actions == [] and ctx.actions == []


@pytest.mark.parametrize("emoji", ["", "  ", "thumbs up", ":+1:", "👍👍👍👍👍👍👍👍👍👍👍"])
async def test_react_rejects_non_emoji(tools, signal, emoji):
    out = await run(tools, "react", fresh(GROUP), emoji=emoji)
    assert out.startswith("error:")
    assert signal.actions == []


async def test_react_in_private_chat_goes_to_the_sender(tools, signal):
    await run(tools, "react", fresh(PRIVATE), emoji="❤️")
    assert signal.actions == [("react", "+15555550111", "❤️", "+15555550111", 2000)]


# --- polls ---

async def test_create_poll_sends_logs_and_remembers_it(tools, signal, store):
    ctx = fresh(GROUP)
    out = await run(tools, "create_poll", ctx, question=" pizza or sushi? ", answers=["pizza", " sushi "])
    assert not out.startswith("error")
    assert signal.actions == [("poll", "group.Rz09", "pizza or sushi?", ["pizza", "sushi"], False)]
    assert [(p["ts"], p["question"]) for p in store.open_polls("G==", author="uuid-bot")] == [(7_000_001, "pizza or sushi?")]
    logged = store.recent("G==", 10)[-1]
    assert logged["text"] == "[poll] pizza or sushi? — pizza / sushi"
    assert logged["is_bot"] == 1 and logged["sender"] == "uuid-bot" and logged["ts"] == 7_000_001
    assert ctx.actions


async def test_create_poll_allows_multiple(tools, signal):
    await run(tools, "create_poll", fresh(GROUP), question="which days?", answers=["fri", "sat", "sun"],
              allow_multiple=True)
    assert signal.actions[0][-1] is True


@pytest.mark.parametrize(("question", "answers"), [
    ("", ["a", "b"]),
    ("q" * 201, ["a", "b"]),
    ("ok?", ["only one"]),
    ("ok?", [str(i) for i in range(11)]),
    ("ok?", ["a", " "]),
    ("ok?", ["Yes", "yes"]),
    ("ok?", "a, b"),
])
async def test_create_poll_validates(tools, signal, store, question, answers):
    ctx = fresh(GROUP)
    out = await run(tools, "create_poll", ctx, question=question, answers=answers)
    assert out.startswith("error:")
    assert signal.actions == [] and store.open_polls("G==") == [] and ctx.actions == []


async def test_close_poll_closes_the_latest_matching_open_poll_in_this_chat(tools, signal, store):
    store.add_poll("G==", 100, "Pizza or sushi?")
    store.add_poll("G==", 200, "pizza or sushi?")
    store.add_poll("G==", 300, "when?")
    ctx = fresh(GROUP)
    out = await run(tools, "close_poll", ctx, question="PIZZA OR SUSHI?")
    assert not out.startswith("error")
    assert signal.actions == [("close_poll", "group.Rz09", 200)]
    assert [p["ts"] for p in store.open_polls("G==")] == [300, 100]
    assert ctx.actions


async def test_close_poll_matches_part_of_the_question(tools, signal, store):
    store.add_poll("G==", 100, "pizza or sushi tonight?")
    await run(tools, "close_poll", fresh(GROUP), question="sushi")
    assert signal.actions == [("close_poll", "group.Rz09", 100)]


async def test_close_poll_never_touches_another_chats_poll(tools, signal, store):
    store.add_poll("OTHER", 100, "pizza or sushi?")
    ctx = fresh(GROUP)
    out = await run(tools, "close_poll", ctx, question="pizza or sushi?")
    assert out.startswith("error:")
    assert signal.actions == [] and ctx.actions == []
    assert [p["ts"] for p in store.open_polls("OTHER")] == [100]


async def test_close_poll_never_closes_someone_elses_poll(tools, signal, store):
    store.add_poll("G==", 100, "pizza or sushi?", ["pizza", "sushi"], author="uuid-alice")  # a human's poll
    out = await run(tools, "close_poll", fresh(GROUP), question="pizza or sushi?")
    assert out.startswith("error:")
    assert signal.actions == []
    assert store.poll("G==", 100)["closed"] is False


async def test_close_poll_still_finds_legacy_polls_without_author(tools, signal, store):
    store.add_poll("G==", 100, "pizza or sushi?")  # rows from before the author column count as the bot's
    out = await run(tools, "close_poll", fresh(GROUP), question="pizza")
    assert not out.startswith("error")
    assert signal.actions == [("close_poll", "group.Rz09", 100)]


async def test_close_poll_ignores_closed_polls(tools, signal, store):
    store.add_poll("G==", 100, "when?")
    store.close_poll("G==", 100)
    out = await run(tools, "close_poll", fresh(GROUP), question="when?")
    assert out.startswith("error:") and signal.actions == []


# --- pins ---

async def test_pin_the_quoted_message_by_default(tools, signal):
    ctx = fresh(GROUP)
    out = await run(tools, "pin_message", ctx)
    assert not out.startswith("error")
    assert signal.actions == [("pin", "group.Rz09", "uuid-bob", 900)]
    assert ctx.actions


async def test_pin_trigger_and_unpin(tools, signal):
    await run(tools, "pin_message", fresh(GROUP), target="trigger")
    await run(tools, "pin_message", fresh(GROUP), unpin=True)
    assert signal.actions == [("pin", "group.Rz09", "+15555550111", 1000), ("unpin", "group.Rz09", "uuid-bob", 900)]


async def test_pin_is_refused_in_private_chats(tools, signal):
    ctx = fresh(replace(PRIVATE, quote_ts=1, quote_author="+15555550111"))
    out = await run(tools, "pin_message", ctx)
    assert out.startswith("error:") and "group" in out
    assert signal.actions == [] and ctx.actions == []


async def test_pin_quoted_needs_a_quote(tools, signal):
    out = await run(tools, "pin_message", fresh(replace(GROUP, quote_ts=None, quote_author=None)))
    assert out.startswith("error:") and "quote" in out
    assert signal.actions == []


async def test_signal_failure_is_an_error_and_no_action(store):
    class Broken(FakeSignal):
        async def react(self, *a):
            raise RuntimeError("400 Bad Request")

    tools = ToolRegistry(action_tools(Broken(), store))
    ctx = fresh(GROUP)
    assert (await run(tools, "react", ctx, emoji="👍")).startswith("error:")
    assert ctx.actions == []


async def test_poll_results_counts_current_votes_and_names(tools, store):
    store.add_poll("G==", 100, "Live poll test?", ["pizza", "sushi"])
    store.set_poll_vote("G==", 100, "uuid-alice", [0], 101)
    store.set_poll_vote("G==", 100, "uuid-alice", [1], 102)
    named = ToolRegistry(action_tools(None, store, name_of=lambda x: {"uuid-alice": "Alice"}.get(x)))
    out = await run(named, "poll_results", fresh(GROUP), question="live poll")
    assert "open" in out and "- pizza: 0" in out and "- sushi: 1 (Alice)" in out


async def test_poll_results_ask_for_more_words_when_several_partial_matches(tools, store):
    store.add_poll("G==", 100, "lunch on friday?", ["a", "b"])
    store.add_poll("G==", 200, "lunch on saturday?", ["a", "b"])
    out = await run(tools, "poll_results", fresh(GROUP), question="lunch")
    assert out.startswith("several polls match:")
    assert "friday" in out and "saturday" in out
    exact = await run(tools, "poll_results", fresh(GROUP), question="lunch on saturday?")
    assert exact.startswith("poll: lunch on saturday?")


async def test_poll_results_with_identical_questions_uses_the_newest(tools, store):
    """Re-run polls must not dead-end in a disambiguation the user can't act on."""
    store.add_poll("G==", 100, "Lunch?", ("pizza", "sushi"), author="uuid-bot")
    store.add_poll("G==", 200, "Lunch?", ("pizza", "sushi"), author="uuid-bot")
    store.close_poll("G==", 100)
    out = await run(tools, "poll_results", fresh(GROUP), question="Lunch?")
    assert not out.startswith("several polls match"), out


async def test_poll_results_with_distinct_questions_still_disambiguates(tools, store):
    store.add_poll("G==", 100, "Lunch on tuesday?", ("pizza", "sushi"), author="uuid-bot")
    store.add_poll("G==", 200, "Lunch on friday?", ("pizza", "sushi"), author="uuid-bot")
    out = await run(tools, "poll_results", fresh(GROUP), question="Lunch")
    assert out.startswith("several polls match")
