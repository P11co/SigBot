import json
import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
import pytest

from sigbot.tools import ToolContext
from sigbot.tools.think import STARTED, Thinker

NOW = datetime(2026, 11, 2, 18, 0, tzinfo=ZoneInfo("Asia/Seoul"))


def ctx(chat="G==", ts=1000, now=NOW):
    return ToolContext(chat=chat, asker="uuid-alice", asker_name="Alice", now=now, is_group=True,
                       recipient="group.x", msg_ts=ts, msg_author="+15555550111")


def make(store, handler, cap=15):
    said = []

    async def say(recipient, chat, text, *, quote=None):
        said.append((recipient, chat, text, quote))

    from fakes import make_cfg

    thinker = Thinker(store, httpx.AsyncClient(transport=httpx.MockTransport(handler)),
                      make_cfg(think_url="http://thinker:8090/", think_daily_cap=cap))
    thinker.say = say
    return thinker, said


def answer(text):
    return lambda request: httpx.Response(200, json={"answer": text})


async def settle(thinker):
    while thinker._tasks:
        await asyncio.sleep(0)


@pytest.fixture
def request_msg(store):
    store.add_message(ts=1000, chat="G==", sender="uuid-alice", sender_name="Alice", text="@sigbot plan our trip")
    store.add_message(ts=2000, chat="B==", sender="+15555550122", sender_name="Bob", text="@sigbot hard one")


async def test_answer_arrives_later_as_a_reply_to_the_request(store, request_msg):
    seen = {}

    def handler(request):
        seen["url"], seen["body"] = str(request.url), request.content
        return answer("**Day 1:** Busan")(request)

    thinker, said = make(store, handler)
    c = ctx()
    assert await thinker.think_hard(c, {"task": "Plan 3 days in Busan for 3 friends"}) == STARTED
    assert c.actions == ["started think_hard"] and said == []  # nothing yet: it runs in the background
    await settle(thinker)
    assert seen["url"] == "http://thinker:8090/think" and b"Plan 3 days" in seen["body"]
    recipient, chat, text, quote = said[0]
    assert (recipient, chat, text) == ("group.x", "G==", "🧠 **Day 1:** Busan")
    assert (quote.timestamp, quote.sender_uuid, quote.text) == (1000, "uuid-alice", "@sigbot plan our trip")


@pytest.mark.parametrize("handler, reason", [
    (lambda r: httpx.Response(502, json={"error": "came back empty"}), "came back empty"),
    (lambda r: httpx.Response(429, json={"error": "busy with another task"}), "busy with another task"),
    (lambda r: httpx.Response(500, text="oops"), "failed (HTTP 500)"),
    (lambda r: (_ for _ in ()).throw(httpx.ReadTimeout("slow")), "took too long"),
    (lambda r: (_ for _ in ()).throw(httpx.ConnectError("no")), "couldn't reach the thinker (ConnectError)"),
])
async def test_failures_are_posted_with_the_reason(store, request_msg, handler, reason):
    thinker, said = make(store, handler)
    await thinker.think_hard(ctx(), {"task": "x"})
    await settle(thinker)
    assert said[0][2] == f"request failed: deep thinking {reason}"


async def test_one_task_per_chat_at_a_time(store, request_msg):
    gate = asyncio.Event()

    async def slow(request):
        await gate.wait()
        return httpx.Response(200, json={"answer": "done"})

    thinker, said = make(store, slow)
    await thinker.think_hard(ctx(), {"task": "a"})
    with pytest.raises(ValueError, match="already thinking"):
        await thinker.think_hard(ctx(), {"task": "b"})
    await thinker.think_hard(ctx(chat="B==", ts=2000), {"task": "c"})  # another chat is fine
    gate.set()
    await settle(thinker)
    assert len(said) == 2
    await thinker.think_hard(ctx(), {"task": "d"})  # free again once answered
    await settle(thinker)


async def test_daily_cap(store, request_msg):
    thinker, _ = make(store, answer("ok"), cap=1)
    await thinker.think_hard(ctx(), {"task": "a"})
    await settle(thinker)
    with pytest.raises(ValueError, match="today's 1 deep-thinking tasks are used up"):
        await thinker.think_hard(ctx(), {"task": "b"})
    tomorrow = NOW.replace(day=3)
    assert await thinker.think_hard(ctx(now=tomorrow), {"task": "c"}) == STARTED
    await settle(thinker)


@pytest.mark.parametrize("args, message", [({"task": "  "}, "write the task"), ({"task": "x" * 8001}, "too long")])
async def test_bad_tasks(store, request_msg, args, message):
    thinker, _ = make(store, answer("ok"))
    with pytest.raises(ValueError, match=message):
        await thinker.think_hard(ctx(), args)


async def test_unknown_request_is_refused(store):
    thinker, _ = make(store, answer("ok"))
    with pytest.raises(ValueError, match="answer yourself"):
        await thinker.think_hard(ctx(ts=999), {"task": "x"})


# --- the "thinking hard" note ---

def with_signal(store, handler):
    from fakes import FakeSignal

    thinker, said = make(store, handler)
    thinker.signal = FakeSignal()
    return thinker, said, thinker.signal


async def test_note_quotes_the_request_before_the_answer_and_is_not_logged(store, request_msg):
    from sigbot.tools.think import NOTE

    thinker, said, signal = with_signal(store, answer("42"))
    await thinker.think_hard(ctx(), {"task": "x"})
    assert [(r, t, q.timestamp) for r, t, q, _ in signal.sent] == [("group.x", NOTE, 1000)]
    assert said == []  # the answer comes later
    await settle(thinker)
    assert said[0][2] == "🧠 42"
    assert [m["text"] for m in store.recent("G==", 10)] == ["@sigbot plan our trip"]  # note not logged


async def test_note_is_the_same_whatever_language_the_request_is_in(store):
    from sigbot.tools.think import NOTE

    store.add_message(ts=1000, chat="G==", sender="uuid-alice", sender_name="Alice", text="@sigbot 이거 풀어줘")
    thinker, _, signal = with_signal(store, answer("ok"))
    await thinker.think_hard(ctx(), {"task": "x"})
    assert signal.sent[0][1] == NOTE
    await settle(thinker)


async def test_note_failure_does_not_stop_the_task(store, request_msg):
    thinker, said, signal = with_signal(store, answer("ok"))

    async def broken(*args, **kwargs):
        raise RuntimeError("400")

    signal.send = broken
    await thinker.think_hard(ctx(), {"task": "x"})
    await settle(thinker)
    assert said[0][2] == "🧠 ok"


async def test_refused_tasks_send_no_note(store, request_msg):
    thinker, _, signal = with_signal(store, answer("ok"))
    with pytest.raises(ValueError):
        await thinker.think_hard(ctx(), {"task": ""})
    assert signal.sent == []


async def test_the_chats_think_model_is_sent_along(store, request_msg):
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return answer("ok")(request)

    thinker, _ = make(store, handler)
    await thinker.think_hard(ctx(), {"task": "a"})
    await settle(thinker)
    thinker.model_for = lambda chat: {"B==": "gemini-pro"}.get(chat)
    await thinker.think_hard(ctx(chat="B==", ts=2000), {"task": "b"})
    await settle(thinker)
    assert bodies == [{"task": "a"}, {"task": "b", "model": "gemini-pro"}]


async def test_the_toggle_refuses_before_anything_else(store, request_msg):
    """think_hard off: the tool refuses even a perfect request, with text the model can relay."""
    thinker, said = make(store, answer("deep answer"))
    thinker.cfg.set("think_hard", False)
    with pytest.raises(ValueError, match="turned off"):
        await thinker.think_hard(ctx(), {"task": "settle our debate"})
    assert not thinker._tasks  # nothing started — the refusal is before every other check


async def test_the_toggle_is_live_mid_flight(store, request_msg):
    """Turning it back on needs no restart — the very next call goes through."""
    thinker, said = make(store, answer("deep answer"))
    thinker.cfg.set("think_hard", False)
    with pytest.raises(ValueError):
        await thinker.think_hard(ctx(), {"task": "first"})
    thinker.cfg.set("think_hard", True)
    out = await thinker.think_hard(ctx(), {"task": "second"})
    assert out == STARTED


# --- the in-process path: slash-id models never touch the container ---

from fakes import FakeLLM, make_cfg  # noqa: E402


def make_in_process(store, llm, cap=15):
    said = []

    async def say(recipient, chat, text, *, quote=None):
        said.append((recipient, chat, text, quote))

    def unreachable(request):  # the container must not be consulted for slash-id models
        raise AssertionError("the thinker container was called for an in-process model")

    thinker = Thinker(store, httpx.AsyncClient(transport=httpx.MockTransport(unreachable)),
                      make_cfg(think_url="http://thinker:8090/", think_daily_cap=cap), llm=llm)
    thinker.say = say
    return thinker, said


async def test_slash_id_models_think_in_process(store, request_msg):
    llm = FakeLLM("the careful answer")
    thinker, said = make_in_process(store, llm)
    thinker.model_for = lambda chat: "nim/nvidia/some-nemotron"
    result = await thinker.think_hard(ctx(), {"task": "who is right?"})
    assert result == STARTED
    await settle(thinker)
    assert said[0][2] == "🧠 the careful answer"
    call = llm.calls[0]
    assert call["model"] == "nim/nvidia/some-nemotron"
    content = call["messages"][0]["content"]
    assert "helping sigbot" in content and content.endswith("who is right?")
    assert len(call["messages"]) == 1  # the think sees the task only — no memory, history or names


async def test_bare_names_think_in_process_when_there_is_no_thinker_container(store, request_msg):
    """OpenAI's ids ("gpt-…") have no slash; without THINK_URL they go to LLM_BASE_URL, not to a
    container that isn't there."""
    llm = FakeLLM("the careful answer")
    thinker, said = make_in_process(store, llm)
    thinker.cfg.think_url = ""
    thinker.model_for = lambda chat: "gpt-5.5"
    await thinker.think_hard(ctx(), {"task": "who is right?"})
    await settle(thinker)
    assert said[0][2] == "🧠 the careful answer"
    assert llm.calls[0]["model"] == "gpt-5.5"


async def test_the_in_process_preamble_uses_the_configured_bot_name(store, request_msg):
    llm = FakeLLM("the careful answer")
    thinker, _ = make_in_process(store, llm)
    thinker.cfg.bot_name = "Alfred"
    thinker.model_for = lambda chat: "x/some-model"
    await thinker.think_hard(ctx(), {"task": "who is right?"})
    await settle(thinker)
    content = llm.calls[0]["messages"][0]["content"]
    assert "helping Alfred" in content and "written by Alfred" in content and "sigbot" not in content


def test_the_container_preamble_names_no_bot():
    import importlib.util
    from pathlib import Path as _Path

    spec = importlib.util.spec_from_file_location(
        "thinker_server", _Path(__file__).parent.parent / "thinker" / "server.py")
    server = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(server)
    assert "sigbot" not in server.PREAMBLE and "the assistant" in server.PREAMBLE


async def test_bare_names_still_go_to_the_container(store, request_msg):
    seen = []

    def container(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"answer": "agy answer"})

    llm = FakeLLM("should not be used")
    thinker, said = make_in_process(store, llm)
    thinker.http = httpx.AsyncClient(transport=httpx.MockTransport(container))
    thinker.model_for = lambda chat: "gemini-3.8-flash-medium"
    await thinker.think_hard(ctx(), {"task": "who is right?"})
    await settle(thinker)
    assert seen[0]["model"] == "gemini-3.8-flash-medium"
    assert said[0][2] == "🧠 agy answer"
    assert llm.calls == []


async def test_an_empty_in_process_answer_is_an_honest_failure(store, request_msg):
    thinker, said = make_in_process(store, FakeLLM(""))
    thinker.model_for = lambda chat: "nim/nvidia/some-nemotron"
    await thinker.think_hard(ctx(), {"task": "who is right?"})
    await settle(thinker)
    assert said[0][2].startswith("request failed: deep thinking")
