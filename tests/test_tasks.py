import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

from fakes import FakeLLM

from sigbot import tasks as tasks_module
from sigbot.tasks import MAX_TRIES, Tasks
from sigbot.tools import Tool

NOW = datetime(2026, 11, 16, 2, 0, tzinfo=ZoneInfo("Asia/Seoul"))
TASK = "search today's top headlines and summarise them in 5 bullets"


def search_tool(searched):
    async def web_search(ctx, args):
        searched.append((ctx.chat, ctx.is_group, args["query"]))
        return "1. Big news today"

    return Tool("web_search", "search", {"type": "object", "properties": {"query": {"type": "string"}}}, web_search)


def due_task(store, chat="G==", **kw):
    rid = store.add_reminder(creator="uuid-alice", chat=chat, due=1000, text=TASK, task=True, **kw)
    return next(r for r in store.due_reminders(2000) if r["id"] == rid)


def make_tasks(cfg, store, llm, memory=None, tools=()):
    return Tasks(cfg, store, llm, "be friendly", list(tools), memory, now=lambda: NOW)


async def test_carries_out_the_instruction_with_its_tools(cfg, store, memory):
    searched = []
    llm = FakeLLM([("web_search", {"query": "top headlines"})], " • Big news today \n")
    out = await make_tasks(cfg, store, llm, memory, [search_tool(searched)]).result(due_task(store))
    assert out.kind == "post" and out.text == "• Big news today"  # a final message is the implicit post
    assert searched == [("G==", True, "top headlines")]
    first = llm.calls[0]
    assert [t["function"]["name"] for t in first["tools"]] == ["web_search", "post", "skip", "finish", "cant"]
    system, user = (m["content"] for m in first["messages"][:2])
    assert "be friendly" in system and "2026-11-16 02:00" in system and "<memory" in system
    assert "create_reminder" not in system  # nothing about tools it doesn't have
    assert f"Task: {TASK}" in user and "Alice set this up" in user and "nobody just wrote" in user


async def test_private_chat_task_runs_as_private(cfg, store, memory):
    llm = FakeLLM("done")
    out = await make_tasks(cfg, store, llm, memory).result(due_task(store, chat="uuid-alice"))
    assert out.kind == "post" and out.text == "done"
    assert "private Signal chat with Alice" in llm.calls[0]["messages"][0]["content"]


async def test_failed_runs_are_retried_then_reported_once(cfg, store):
    llm = FakeLLM()  # no scripted reply: every call raises
    tasks, r = make_tasks(cfg, store, llm), due_task(store)
    for _ in range(MAX_TRIES - 1):
        assert await tasks.result(r) is None
    failed = await tasks.result(r)
    assert failed.kind == "cant"
    assert failed.text == f"couldn't do this scheduled task (internal error (IndexError)): {TASK}"
    assert await tasks.result(r) == failed  # a failed send re-sends the line, no more runs
    assert len(llm.calls) == MAX_TRIES


async def test_empty_answer_is_a_failure(cfg, store):
    tasks, r = make_tasks(cfg, store, FakeLLM("", " ", "third time lucky")), due_task(store)
    assert await tasks.result(r) is None
    assert await tasks.result(r) is None
    assert (await tasks.result(r)).text == "third time lucky"


async def test_answer_is_kept_until_the_next_occurrence(cfg, store):
    llm = FakeLLM("monday's news", "tuesday's news")
    tasks, r = make_tasks(cfg, store, llm), due_task(store, repeat={"freq": "daily", "interval": 1})
    assert (await tasks.result(r)).text == "monday's news"
    assert (await tasks.result(r)).text == "monday's news"  # the send failed: same text, not run again
    assert len(llm.calls) == 1
    assert (await tasks.result({**r, "due": r["due"] + 86400})).text == "tuesday's news"


async def test_slow_run_times_out(cfg, store, monkeypatch):
    class Slow(FakeLLM):
        async def _create(self, **kwargs):
            await asyncio.sleep(5)

    monkeypatch.setattr(tasks_module, "TIMEOUT", 0.01)
    tasks, r = make_tasks(cfg, store, Slow()), due_task(store)
    for _ in range(MAX_TRIES - 1):
        assert await tasks.result(r) is None
    assert (await tasks.result(r)).text == f"couldn't do this scheduled task (it took too long): {TASK}"


async def test_long_instruction_is_cut_in_the_failure_line(cfg, store):
    rid = store.add_reminder(creator="uuid-alice", chat="G==", due=1, text="x" * 500, task=True)
    tasks, r = make_tasks(cfg, store, FakeLLM()), store.due_reminders(2)[0]
    for _ in range(MAX_TRIES - 1):
        await tasks.result(r)
    line = await tasks.result(r)
    assert rid == r["id"] and line.text.endswith("x…") and len(line.text) < 200


async def test_post_tool_is_the_normal_ending(cfg, store, memory):
    llm = FakeLLM([("post", {"text": "the tally is 3-1"})], "anything the model adds after is ignored")
    out = await make_tasks(cfg, store, llm, memory).result(due_task(store))
    assert out.kind == "post" and out.text == "the tally is 3-1"


async def test_skip_means_nothing_worth_posting(cfg, store, memory):
    llm = FakeLLM([("skip", {})], "")
    out = await make_tasks(cfg, store, llm, memory).result(due_task(store))
    assert out.kind == "skip"


async def test_cant_records_the_reason_and_the_failure_line_is_fixed(cfg, store, memory):
    """An impossible job ends honestly: the run admits it can't, and what the chat sees is written by code."""
    llm = FakeLLM([("cant", {"reason": "only the poll's maker can end it"})], "")
    out = await make_tasks(cfg, store, llm, memory).result(due_task(store))
    assert out.kind == "cant"
    assert out.text == f"couldn't do this scheduled task (only the poll's maker can end it): {TASK}"


async def test_the_first_outcome_call_wins(cfg, store, memory):
    llm = FakeLLM([("post", {"text": "first"}), ("skip", {})], "")
    out = await make_tasks(cfg, store, llm, memory).result(due_task(store))
    assert out.kind == "post" and out.text == "first"


async def test_an_empty_post_is_a_failure_not_a_message(cfg, store, memory):
    llm = FakeLLM([("post", {"text": ""})], [("post", {"text": "now with content"})])
    r = due_task(store)
    tasks = make_tasks(cfg, store, llm, memory)
    assert await tasks.result(r) is None  # an empty post is no post: the run failed, retried next tick
    assert (await tasks.result(r)).text == "now with content"


async def test_rehearsal_surfaces_skip_and_cant_in_words(cfg, store, memory):
    r = due_task(store)
    out_skip = await make_tasks(cfg, store, FakeLLM([("skip", {})], ""), memory).rehearse(r)
    assert "nothing to post" in out_skip
    out_cant = await make_tasks(cfg, store, FakeLLM([("cant", {"reason": "not my poll"})], ""), memory).rehearse(r)
    assert "can't do this job" in out_cant and "not my poll" in out_cant


async def test_task_in_a_search_off_chat_never_reaches_the_provider(cfg, store, memory):
    cfg.set("max_searches_per_reply", 0, chat="G==")
    searched = []
    llm = FakeLLM([("web_search", {"query": "top headlines"})], "I can't check current headlines here")
    out = await make_tasks(cfg, store, llm, memory, [search_tool(searched)]).result(due_task(store))
    assert out.kind == "post"
    assert searched == []
    tool_results = [m["content"] for m in llm.calls[1]["messages"] if m["role"] == "tool"]
    assert tool_results == ["web search is turned off in this chat — don't call it again; answer without searching and say so if something current is unknown"]
