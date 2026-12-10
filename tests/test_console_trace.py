import pytest
from fakes import FakeLLM, FakeSignal, make_msg

from sigbot.bot import Bot
from sigbot.brain import Brain
from sigbot.models import Message
from sigbot.router import Router
from sigbot.signal_client import SignalSendError
from sigbot.tools import ToolRegistry


def brain(cfg, store, llm):
    return Brain(cfg, store, llm, "persona", ToolRegistry(()))


def operator_cfg(cfg):
    cfg.set("dm_allowlist", ["uuid-alice"])
    cfg.set("operator", "uuid-alice")
    return cfg


@pytest.mark.asyncio
async def test_brain_writes_turn_trace_only_for_operator_dm(cfg, store):
    operator_cfg(cfg)
    llm = FakeLLM("answer")
    msg = make_msg(timestamp=1234, group_id=None, sender_uuid="uuid-alice", sender_number=None, text="question")
    store.add_message(ts=1234, chat="uuid-alice", sender="uuid-alice", sender_name="Alice", text="question")
    assert await brain(cfg, store, llm).reply(msg, "uuid-alice", "question") == "answer"
    rows = store.traces("uuid-alice", 1234)
    assert len(rows) == 1 and rows[0]["kind"] == "turn"
    detail = rows[0]["detail"]
    assert detail["models"][0][0] == "test/model"
    assert detail["draft"] == "answer"
    assert detail["persona_rewritten"] is False
    assert detail["usage"][0]["completion_tokens"] >= 0
    assert detail["outcome"] == "answered"

    store.add_message(ts=1235, chat="G==", sender="uuid-alice", sender_name="Alice", text="question")
    assert await brain(cfg, store, FakeLLM("group answer")).reply(make_msg(timestamp=1235), "G==", "question")
    assert store.traces("G==", 1235) == []


@pytest.mark.asyncio
async def test_router_cap_drop_writes_inline_trace_for_triggering_message(cfg, store):
    operator_cfg(cfg)
    cfg.set("daily_cap", 1)
    handled = []
    async def handler(*args):
        handled.append(args)

    router = Router(cfg, store, handler)
    first = make_msg(timestamp=4320, group_id=None, sender_uuid="uuid-alice", sender_number=None, text="first")
    await router.on_message(first)
    import asyncio
    await asyncio.sleep(0)
    msg = make_msg(timestamp=4321, group_id=None, sender_uuid="uuid-alice", sender_number=None, text="answer me")
    await router.on_message(msg)
    rows = store.traces("uuid-alice", 4321)
    assert len(rows) == 1 and rows[0]["kind"] == "cap_drop"
    assert "daily cap" in rows[0]["detail"]["message"]
    assert len(handled) == 1 and handled[0][2] == "first"


@pytest.mark.asyncio
async def test_send_failure_writes_trace_and_existing_failure_notice_behavior(cfg, store):
    operator_cfg(cfg)

    class Refusing(FakeSignal):
        async def send(self, recipient, text, *, quote=None, mentions=(), styled=True, attachments=()):
            raise SignalSendError(500, "refused")

    async def responder(msg, chat, text):
        return "generated reply"

    bot = Bot(cfg, store, Refusing(), responder)
    msg = make_msg(timestamp=777, group_id=None, sender_uuid="uuid-alice", sender_number=None, text="question")
    store.add_message(ts=777, chat="uuid-alice", sender="uuid-alice", sender_name="Alice", text="question")
    assert await bot.say("uuid-alice", "uuid-alice", "generated reply", quote=msg) is False
    rows = store.traces("uuid-alice", 777)
    assert rows and rows[0]["kind"] == "send_failure"
    assert "Signal refused" in rows[0]["detail"]["message"]


def test_trace_ring_and_prune_retention(store):
    for i in range(55):
        store.add_message(ts=i, chat="uuid-alice", sender="uuid-alice", sender_name="Alice", text=f"input {i}")
        store.trace_add("uuid-alice", i, "turn", {"n": i}, ts=i + 1)
    rows = store.traces("uuid-alice")
    assert len(rows) == 50
    assert rows[0]["detail"]["n"] == 5
    store.prune(100)
    assert all(row["msg_ts"] >= 100 for row in store.traces("uuid-alice"))


@pytest.mark.asyncio
async def test_batched_reply_trace_links_the_exact_stored_bot_timestamp(cfg, store):
    operator_cfg(cfg)
    signal = FakeSignal()
    real_brain = brain(cfg, store, FakeLLM("batched answer"))
    bot = Bot(cfg, store, signal, real_brain.reply)
    first = make_msg(timestamp=2100, group_id=None, sender_uuid="uuid-alice", sender_number=None, text="first")
    trigger = make_msg(timestamp=2200, group_id=None, sender_uuid="uuid-alice", sender_number=None, text="second")
    store.add_message(ts=2100, chat="uuid-alice", sender="uuid-alice", sender_name="Alice", text="first")
    store.add_message(ts=2200, chat="uuid-alice", sender="uuid-alice", sender_name="Alice", text="second")
    await bot.respond_batch([(first, "uuid-alice", "first"), (trigger, "uuid-alice", "second")])
    bot_rows = [row for row in store.recent("uuid-alice", 10) if row["is_bot"]]
    assert len(bot_rows) == 1 and bot_rows[0]["text"] == "batched answer"
    rows = store.traces("uuid-alice", 2200)
    assert len(rows) == 1 and rows[0]["kind"] == "turn"
    assert rows[0]["detail"]["reply_ts"] == bot_rows[0]["ts"]


@pytest.mark.asyncio
async def test_signal_outage_traces_the_trigger_without_content_and_reraises(cfg, store):
    operator_cfg(cfg)

    class Offline(FakeSignal):
        async def send(self, recipient, text, *, quote=None, mentions=(), styled=True, attachments=()):
            import httpx
            raise httpx.ConnectError("offline")

    async def responder(msg, chat, text):
        return "generated reply"

    bot = Bot(cfg, store, Offline(), responder)
    store.add_message(ts=777, chat="uuid-alice", sender="uuid-alice", sender_name="Alice", text="question")
    import httpx
    with pytest.raises(httpx.ConnectError):
        await bot.say("uuid-alice", "uuid-alice", "generated reply", quote=None, trigger_ts=777)
    rows = store.traces("uuid-alice", 777)
    assert len(rows) == 1 and rows[0]["kind"] == "send_failure"
    assert rows[0]["detail"] == {"message": "the Signal service could not be reached; the reply was not delivered"}
    assert "generated reply" not in repr(rows[0])


@pytest.mark.asyncio
async def test_non_operator_dm_success_does_not_write_a_trace_link(cfg, store, monkeypatch):
    operator_cfg(cfg)
    linked = []
    real_link = store.trace_link_reply

    def spy(chat, msg_ts, reply_ts):
        linked.append((chat, msg_ts, reply_ts))
        return real_link(chat, msg_ts, reply_ts)

    monkeypatch.setattr(store, "trace_link_reply", spy)

    async def responder(msg, chat, text):
        return "ordinary answer"

    bot = Bot(cfg, store, FakeSignal(), responder)
    msg = make_msg(timestamp=3300, group_id=None, sender_uuid="uuid-bob", sender_number=None, text="question")
    await bot.respond_batch([(msg, "uuid-bob", "question")])
    assert linked == []


@pytest.mark.asyncio
async def test_remote_deletion_erases_only_linked_traces_and_late_traces_never_recreate(cfg, store):
    from sigbot.models import Deletion

    operator_cfg(cfg)
    store.add_message(ts=1000, chat="uuid-alice", sender="uuid-alice", sender_name="Alice", text="trigger")
    store.add_message(ts=1001, chat="uuid-alice", sender="uuid-bot", sender_name="sigbot", text="answer", is_bot=True)
    store.trace_add("uuid-alice", 1000, "turn", {"draft": "linked draft"})
    store.trace_link_reply("uuid-alice", 1000, 1001)
    store.trace_add("uuid-alice", 1000, "cap_drop", {"message": "cap warning"})

    store.add_message(ts=1000, chat="uuid-bob", sender="uuid-bob", sender_name="Bob", text="same timestamp elsewhere")
    store.trace_add("uuid-bob", 1000, "turn", {"draft": "other chat draft"})

    assert store.delete_message("uuid-alice", 1001, "uuid-bot") is True
    remaining = store.traces("uuid-alice", 1000)
    assert [row["kind"] for row in remaining] == ["cap_drop"]
    assert [row["kind"] for row in store.traces("uuid-bob", 1000)] == ["turn"]

    router = Router(cfg, store, lambda *args: None)
    await router.on_event(Deletion(chat="uuid-alice", target_ts=1000, author="uuid-alice"))
    assert store.traces("uuid-alice", 1000) == []
    store.trace_add("uuid-alice", 1000, "turn", {"draft": "late recreated draft"})
    assert store.traces("uuid-alice", 1000) == []

    assert store.get_message(1000, "uuid-bob") is not None
    assert [row["kind"] for row in store.traces("uuid-bob", 1000)] == ["turn"]


@pytest.mark.asyncio
async def test_operator_dm_writes_live_progress_that_the_turn_row_replaces(cfg, store):
    from sigbot.tools import Tool

    operator_cfg(cfg)
    seen = []

    async def look(ctx, args):
        seen.append([(row["kind"], row["detail"]) for row in store.traces(ctx.chat, 1234)])
        return "3 messages found"

    tool = Tool("search_history", "search", {"type": "object", "properties": {"query": {"type": "string"}}}, look)
    llm = FakeLLM([("search_history", {"query": "friday"})], "answer")
    store.add_message(ts=1234, chat="uuid-alice", sender="uuid-alice", sender_name="Alice", text="friday?")
    msg = make_msg(timestamp=1234, group_id=None, sender_uuid="uuid-alice", sender_number=None, text="friday?")
    brain = Brain(cfg, store, llm, "persona", ToolRegistry([tool]))
    assert await brain.reply(msg, "uuid-alice", "friday?") == "answer"
    # While the tool ran, the console could see the model call, then the tool and what it was given.
    assert seen == [[("progress", {"step": "model", "model": "test/model"}),
                     ("progress", {"step": "tool", "name": "search_history", "arguments": '{"query": "friday"}'})]]
    # The finished turn replaces them.
    assert [row["kind"] for row in store.traces("uuid-alice", 1234)] == ["turn"]

    seen.clear()
    store.add_message(ts=1235, chat="G==", sender="uuid-alice", sender_name="Alice", text="friday?")
    llm = FakeLLM([("search_history", {"query": "friday"})], "group answer")
    assert await Brain(cfg, store, llm, "persona", ToolRegistry([tool])).reply(make_msg(timestamp=1235), "G==", "x")
    assert store.traces("G==") == []


def test_progress_rows_never_push_turns_out_of_the_ring_and_stay_bounded(store):
    for i in range(50):
        store.add_message(ts=i, chat="uuid-alice", sender="uuid-alice", sender_name="Alice", text=f"input {i}")
        store.trace_add("uuid-alice", i, "turn", {"n": i}, ts=i + 1)
    store.add_message(ts=100, chat="uuid-alice", sender="uuid-alice", sender_name="Alice", text="in flight")
    for step in range(30):
        store.trace_add("uuid-alice", 100, "progress", {"step": "model", "n": step}, ts=200 + step)
    rows = store.traces("uuid-alice")
    assert sum(row["kind"] == "turn" for row in rows) == 50          # every turn kept
    progress = [row["detail"]["n"] for row in rows if row["kind"] == "progress"]
    assert progress == list(range(10, 30))                          # the newest 20 steps
    # A message whose reply never came (the bot died mid-turn) leaves no progress behind the next one.
    store.add_message(ts=300, chat="uuid-alice", sender="uuid-alice", sender_name="Alice", text="next")
    store.trace_add("uuid-alice", 300, "progress", {"step": "model"}, ts=301)
    assert {row["msg_ts"] for row in store.traces("uuid-alice") if row["kind"] == "progress"} == {300}
