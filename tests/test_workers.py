"""The per-chat worker design: nothing dropped, bursts batched into one reply, commands instant,
chats parallel. These are the behaviors the stress test's silent drops demanded."""

import asyncio

import pytest
from fakes import FakeSignal, make_cfg, make_msg

from sigbot.bot import Bot
from sigbot.models import Mention
from sigbot.router import Router

BOT_MENTION = (Mention("uuid-bot", "+15555550100", 0, 1),)


def wire(cfg, store, responder):
    """The production wiring shape: Router -> command lane / workers -> Bot.respond_batch."""
    signal = FakeSignal()
    bot = Bot(cfg, store, signal, responder)
    router = Router(cfg, store, bot.handle, process_batch=bot.respond_batch)
    return router, signal


def mention(ts, text, sender="uuid-alice", group="G==", **kw):
    return make_msg(timestamp=ts, text=f"￼ {text}", mentions=BOT_MENTION, sender_uuid=sender,
                    group_id=group, **kw)


async def test_a_burst_is_one_batched_reply_covering_every_message(cfg, store):
    """While the first reply generates, more messages accumulate — and are answered as ONE turn."""
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def responder(msg, chat, text, batch=None):
        calls.append((text, batch))
        entered.set()
        await release.wait()
        return "answer"

    router, signal = wire(cfg, store, responder)
    await router.on_message(mention(1, "remind me at 6pm"))
    await asyncio.wait_for(entered.wait(), 2)  # the first message is IN FLIGHT now
    await router.on_message(mention(2, "actually 6:15"))
    await router.on_message(mention(3, "and what is 2+2?"))
    release.set()
    await router.workers.idle()

    # exactly two turns: the in-flight one, then ONE batch turn for everything accumulated —
    # never one reply per message, and nothing dropped
    assert len(calls) == 2
    first_text, first_batch = calls[0]
    assert first_batch is None  # a lone message needs no batch rendering
    second_text, second_batch = calls[1]
    assert second_text == "@sigbot and what is 2+2?"  # the trigger is the last message
    assert [t for _, _, t in second_batch] == ["@sigbot actually 6:15", "@sigbot and what is 2+2?"]
    assert [s[1] for s in signal.sent] == ["answer", "answer"]  # two turns, two replies, four messages in


async def test_a_command_answers_instantly_during_an_inflight_generation(cfg, store):
    """/tasks is pure code — it must not wait behind a generation, however slow that is."""
    entered, release = asyncio.Event(), asyncio.Event()

    async def responder(msg, chat, text, batch=None):
        entered.set()
        await release.wait()
        return "slow answer"

    router, signal = wire(cfg, store, responder)
    await router.on_message(mention(1, "a slow question"))
    await asyncio.wait_for(entered.wait(), 2)
    await router.on_message(mention(2, "/tasks"))
    # the command has already answered — the generation is still blocked, and yet:
    assert any("nothing scheduled" in s[1] or "/cancel" in s[1] for s in signal.sent), signal.sent
    release.set()
    await router.workers.idle()
    assert signal.sent[-1][1] == "slow answer"


async def test_chats_do_not_wait_for_each_other(cfg, store):
    """A slow group never delays another chat: workers are per-chat and run in parallel."""
    cfg.group_ids = ["G==", "B=="]
    entered, release = asyncio.Event(), asyncio.Event()

    async def responder(msg, chat, text, batch=None):
        if chat == "G==":
            entered.set()
            await release.wait()
        return f"answer for {chat}"

    router, signal = wire(cfg, store, responder)
    await router.on_message(mention(1, "slow", group="G=="))
    await asyncio.wait_for(entered.wait(), 2)
    await router.on_message(mention(2, "fast", group="B=="))
    for _ in range(50):  # B's worker needs a few loop turns; A stays blocked
        await asyncio.sleep(0)
        if any(s[1] == "answer for B==" for s in signal.sent):
            break
    assert any(s[1] == "answer for B==" for s in signal.sent)
    assert not any(s[1] == "answer for G==" for s in signal.sent)  # still blocked — no interference either way
    release.set()
    await router.workers.idle()
    assert any(s[1] == "answer for G==" for s in signal.sent)


async def test_the_daily_cap_stops_generation_but_never_commands(cfg, store):
    cfg.daily_cap = 1
    answered = []

    async def responder(msg, chat, text, batch=None):
        answered.append(text)
        return "answer"

    router, signal = wire(cfg, store, responder)
    await router.on_message(mention(1, "first"))
    await router.workers.idle()
    await router.on_message(mention(2, "second"))  # over the cap: never reaches a worker
    await router.workers.idle()
    await router.on_message(mention(3, "/tasks"))  # free — the cap is a money fuse, not a mute
    assert answered == ["@sigbot first"]
    assert len(signal.sent) == 2  # the one generation answer and the command's instant answer


async def test_batch_rendering_shows_every_sender_and_the_answer_all_note(cfg, store):
    """The brain renders the batch as consecutive messages — attributable, nothing invisible."""
    from fakes import FakeLLM
    from sigbot.brain import Brain
    from sigbot.tools import ToolRegistry

    llm = FakeLLM("both done")
    brain = Brain(cfg, store, llm, "p", ToolRegistry())
    m2, m3 = mention(2, "actually 6:15"), mention(3, "what is 2+2?", sender="uuid-bob")
    batch = [(m2, "G==", "@sigbot actually 6:15"), (m3, "G==", "@sigbot what is 2+2?")]
    reply = await brain.reply(m3, "G==", "@sigbot what is 2+2?", batch=batch)

    assert reply == "both done"
    user = llm.calls[0]["messages"][1]["content"][0]["text"]
    assert "answer every one of them" in user
    assert "Alice: @sigbot actually 6:15" in user
    assert "Bob: @sigbot what is 2+2?" in user


async def test_batch_context_starts_before_the_first_batch_message(cfg, store):
    """Batch messages must not double-appear in the recent-context block AND the batch lines."""
    from fakes import FakeLLM
    from sigbot.brain import Brain
    from sigbot.tools import ToolRegistry

    store.add_message(ts=1, chat="G==", sender="uuid-alice", sender_name="Alice", text="@sigbot first question")
    store.add_message(ts=2, chat="G==", sender="uuid-alice", sender_name="Alice", text="@sigbot second question")
    llm = FakeLLM("ok")
    brain = Brain(cfg, store, llm, "p", ToolRegistry())
    m1, m2 = mention(1, "first question"), mention(2, "second question")
    batch = [(m1, "G==", "@sigbot first question"), (m2, "G==", "@sigbot second question")]
    await brain.reply(m2, "G==", "@sigbot second question", batch=batch)

    user = llm.calls[0]["messages"][1]["content"][0]["text"]
    assert user.count("first question") == 1  # once, in the batch lines — not again in recent context
    assert user.count("second question") == 1


async def test_batch_lines_show_attachments_on_non_trigger_messages(cfg, store):
    """A photo on a non-trigger batch message must not be invisible to the model."""
    from fakes import FakeLLM
    from sigbot.brain import Brain
    from sigbot.tools import ToolRegistry

    from sigbot.models import Attachment

    llm = FakeLLM("nice photo")
    brain = Brain(cfg, store, llm, "p", ToolRegistry())
    # the router stores before it queues — the batch rendering reads the stored rows
    store.add_message(ts=1, chat="G==", sender="uuid-alice", sender_name="Alice",
                      text="@sigbot look at this", attachments=[Attachment("p1", "image/jpeg")])
    store.add_message(ts=2, chat="G==", sender="uuid-bob", sender_name="Bob", text="@sigbot what is 2+2?")
    m1, m2 = mention(1, "look at this"), mention(2, "what is 2+2?", sender="uuid-bob")
    batch = [(m1, "G==", "@sigbot look at this"), (m2, "G==", "@sigbot what is 2+2?")]
    await brain.reply(m2, "G==", "@sigbot what is 2+2?", batch=batch)

    user = llm.calls[0]["messages"][1]["content"][0]["text"]
    batch_line = next(l for l in user.splitlines() if "look at this" in l)
    assert "photo" in batch_line  # the attachment note rides the batch line, like any transcript row
