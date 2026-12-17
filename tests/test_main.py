"""Wiring in sigbot.main, plus end-to-end Router -> Bot -> Brain flow with fakes."""
import asyncio
import time

import httpx
from fakes import FakeLLM, FakeSignal, make_cfg

import sigbot.main as main
from sigbot.models import Attachment

BOT_MENTION = [{"uuid": "uuid-bot", "number": "+15555550100", "start": 0, "length": 1}]


def event(ts, text, mentions=(), attachments=(), group="G==", sender="uuid-alice"):
    data = {"timestamp": ts, "message": text, "mentions": list(mentions), "attachments": list(attachments)}
    if group:
        data["groupInfo"] = {"groupId": group}
    return {"envelope": {"sourceUuid": sender, "sourceNumber": "+15555550111", "sourceName": "Alice", "dataMessage": data}}


def test_build_tools_registers_web_search_only_when_search_is_configured(store, memory):
    http = httpx.AsyncClient()
    names = lambda cfg: [t.name for t in main.build_tools(cfg, store, http, memory)]  # noqa: E731
    without = names(make_cfg())
    assert "web_search" not in without
    assert {"search_history", "memory_search", "memory_read", "memory_write",
            "create_reminder", "list_reminders", "cancel_reminder"} <= set(without)
    assert not {"remember", "forget"} & set(without)
    # keys with no provider never guess one, and a provider with no keys can't search
    assert "web_search" not in names(make_cfg(search_api_key="k"))
    assert "web_search" not in names(make_cfg(search_provider="brave"))
    assert "web_search" in names(make_cfg(search_provider="brave", search_api_key="k"))
    assert "web_search" in names(make_cfg(search_provider="tavily", search_api_keys=["k1", "k2"]))
    assert "read_link" not in names(make_cfg(search_provider="tavily", search_api_key="k"))  # off by default
    # link reading only ever runs on Tavily keys, so it needs Tavily as the configured provider
    assert "read_link" not in names(make_cfg(search_api_key="k", link_reader="tavily"))
    assert "read_link" not in names(make_cfg(search_provider="tavily", link_reader="tavily"))  # needs a key
    assert "read_link" in names(make_cfg(search_api_key="k", search_provider="tavily", link_reader="tavily"))
    assert "read_link" not in names(make_cfg(search_api_key="k", search_provider="brave", link_reader="tavily"))


def test_tasks_get_lookups_only_and_create_reminder_names_exactly_those(store, memory):
    http = httpx.AsyncClient()
    for cfg, expected in (
        (make_cfg(), ["search_history", "poll_results", "group_members", "memory_search", "memory_read"]),
        (make_cfg(search_api_key="k"), ["search_history", "poll_results", "group_members", "memory_search", "memory_read"]),
        (make_cfg(search_provider="tavily", search_api_key="k"),
         ["search_history", "web_search", "poll_results", "group_members", "memory_search", "memory_read"]),
    ):
        assert [t.name for t in main.build_task_tools(cfg, store, http, memory)] == expected
        create = next(t for t in main.build_tools(cfg, store, http, memory) if t.name == "create_reminder")
        assert f"only these tools: {', '.join(expected)}." in create.description
        assert "task" in create.parameters["properties"]


async def test_an_unconfigured_deployment_neither_claims_web_search_nor_accepts_a_web_task(store, memory):
    """With no search provider and keys, the prompt makes no search claim and a scheduled job that
    needs the web is refused up front, with nothing stored."""
    from datetime import UTC, datetime, timedelta

    from sigbot.tools import ToolContext, ToolRegistry

    http = httpx.AsyncClient()
    when = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    args = '{"when": "%s", "text": "post the headlines", "task": true, "needs": ["web"]}' % when
    ctx = ToolContext("G==", "uuid-alice", "Alice", datetime.now(UTC), is_group=True)
    for cfg, searches in ((make_cfg(), False), (make_cfg(search_api_key="k"), False),
                          (make_cfg(search_provider="brave", search_api_key="k"), True)):
        tools = ToolRegistry(main.build_tools(cfg, store, http, memory, rehearse=False))
        brain = main.Brain(cfg, store, FakeLLM(), "persona", tools, memory=memory)
        assert ("Search the web" in brain.capabilities(private=False, chat="G==")) is searches
        out = await tools.run("create_reminder", args, ctx)
        assert ("can't give a scheduled task 'web'" in out) is not searches, out
        assert bool(store.pending_reminders("G==")) is searches
        for row in store.pending_reminders("G=="):
            store.cancel_reminder(row["id"], "G==")


async def test_end_to_end_scheduled_task_is_carried_out_when_due(store, memory):
    from datetime import UTC, datetime, timedelta

    from sigbot.scheduler import send_due
    from sigbot.tasks import Tasks

    cfg = make_cfg(search_provider="tavily", search_api_key="k")
    signal, http = FakeSignal(), httpx.AsyncClient()
    when = (datetime.now(UTC) + timedelta(minutes=2)).isoformat()
    llm = FakeLLM(
        [("create_reminder", {"when": when, "text": "say what was said today in 3 bullets", "task": True, "needs": ["history"]})],
        "• rehearsal preview of the summary",  # the rehearsal, run inside creation with the task's real tools
        "ok, I'll post that in 2 minutes",
        [("search_history", {"last_n": 20}), ("create_reminder", {"when": when, "text": "again"})],  # the task, when due
        "• Alice asked for a summary",
    )
    router = main.build_router(cfg, store, llm, "persona", signal, http, memory)
    await router.on_message(main.parse_envelope(event(1000, "￼ sum up today in 2 minutes", mentions=BOT_MENTION)))
    await router.workers.idle()
    assert "you'll only have: search_history, web_search, poll_results, group_members, memory_search, memory_read" in llm.calls[2]["messages"][-1]["content"]
    (r,) = store.pending_reminders("G==")
    assert r["task"] == 1

    tasks = Tasks(cfg, store, llm, "persona", main.build_task_tools(cfg, store, http, memory), memory)
    assert await send_due(cfg, store, signal, now=r["due"] - 1, tasks=tasks.result) == 0  # not due yet
    assert await send_due(cfg, store, signal, now=r["due"] + 1, tasks=tasks.result) == 1
    # the reply carries a code-rendered receipt of what was actually stored: the model's words are free,
    # but the ⏰ line — id, kind, text, when, how to cancel — is built from the row and can't overstate it
    first, second = [text for _, text, _, _ in signal.sent]
    assert first.startswith("ok, I'll post that in 2 minutes\n\n⏰ #")
    assert ' · task · "say what was said today in 3 bullets" · ' in first
    assert "\n↳ rehearsal: • rehearsal preview of the summary" in first  # the proof, shown while the asker is there
    assert second == "⏰ • Alice asked for a summary"
    run = llm.calls[3]
    # the lookups — and the four outcome tools are the only way a run ends
    assert [t["function"]["name"] for t in run["tools"]] == [
        "search_history", "web_search", "poll_results", "group_members", "memory_search", "memory_read",
        "post", "skip", "finish", "cant"]
    results = [m["content"] for m in llm.calls[4]["messages"] if m["role"] == "tool"]
    assert "sum up today in 2 minutes" in results[0] and results[1] == "error: unknown tool create_reminder"
    assert store.pending_reminders("G==") == []  # done, and the task couldn't schedule another


async def test_a_failed_rehearsal_is_shown_but_the_task_is_still_created(store, memory):
    """Rehearsal failure is information, not a veto: the row survives (the failure may be transient),
    and the chat sees exactly what happened in the receipt block."""
    from datetime import UTC, datetime, timedelta

    cfg = make_cfg()
    signal, http = FakeSignal(), httpx.AsyncClient()
    when = (datetime.now(UTC) + timedelta(minutes=30)).isoformat()

    class FailingLLM(FakeLLM):
        async def _create(self, **kwargs):
            if len(self.calls) == 1:  # the rehearsal's first call: blow up
                self.calls.append({**kwargs, "messages": list(kwargs["messages"])})
                raise RuntimeError("provider exploded")
            return await super()._create(**kwargs)

    llm = FailingLLM(
        [("create_reminder", {"when": when, "text": "search headlines", "task": True, "needs": ["web"]})],
        "hmm, the rehearsal didn't go through",
    )
    cfg = make_cfg(search_provider="tavily", search_api_key="k")
    router = main.build_router(cfg, store, llm, "persona", signal, http, memory)
    await router.on_message(main.parse_envelope(event(1000, "￼ headlines in 30 minutes", mentions=BOT_MENTION)))
    await router.workers.idle()
    text = signal.sent[-1][1]
    assert "⏰ #" in text and "↳ rehearsal failed:" in text
    (r,) = store.pending_reminders("G==")  # created anyway: the asker decides
    assert r["task"] == 1
    # the model was told the outcome too, so it can react honestly in its own words
    tool_results = [m["content"] for m in llm.calls[-1]["messages"] if m["role"] == "tool"]
    assert any("rehearsal" in c and "failed" in c for c in tool_results)


async def test_cancelling_through_the_model_posts_a_receipt(store, memory):
    cfg = make_cfg()
    signal, http = FakeSignal(), httpx.AsyncClient()
    store.add_reminder(creator="uuid-alice", chat="G==", due=9999999999, text="the old one", is_group=True)
    (r,) = store.pending_reminders("G==")
    llm = FakeLLM(
        [("cancel_reminder", {"id": r["id"]})],
        "done, cancelled",
    )
    router = main.build_router(cfg, store, llm, "persona", signal, http, memory)
    await router.on_message(main.parse_envelope(event(1000, "￼ cancel that reminder", mentions=BOT_MENTION)))
    await router.workers.idle()
    text = signal.sent[-1][1]
    assert text.startswith("done, cancelled\n\n⏰ #")
    assert ' · cancelled · was "the old one" ' in text
    assert store.pending_reminders("G==") == []


async def test_the_receipt_posts_even_when_the_model_says_nothing(store, memory):
    # The audit line can't depend on the model writing anything: an empty answer must not swallow it.
    cfg = make_cfg()
    signal, http = FakeSignal(), httpx.AsyncClient()
    from datetime import UTC, datetime, timedelta
    when = (datetime.now(UTC) + timedelta(days=30)).isoformat()
    llm = FakeLLM(
        [("create_reminder", {"when": when, "text": "standup"})],
        "",
    )
    router = main.build_router(cfg, store, llm, "persona", signal, http, memory)
    await router.on_message(main.parse_envelope(event(1000, "￼ remind us in the far future", mentions=BOT_MENTION)))
    await router.workers.idle()
    assert len(signal.sent) == 1
    text = signal.sent[0][1]
    assert text.startswith("⏰ #") and ' · reminder · "standup" · ' in text and " · /cancel " in text


async def test_a_repeating_reminder_receipt_shows_the_cadence(store, memory):
    cfg = make_cfg()
    signal, http = FakeSignal(), httpx.AsyncClient()
    from datetime import UTC, datetime, timedelta
    when = (datetime.now(UTC) + timedelta(days=30)).isoformat()
    llm = FakeLLM(
        [("create_reminder", {"when": when, "text": "weekly sync", "repeat": {"freq": "weekly"}})],
        "every week!",
    )
    router = main.build_router(cfg, store, llm, "persona", signal, http, memory)
    await router.on_message(main.parse_envelope(event(1000, "￼ every monday 9am", mentions=BOT_MENTION)))
    await router.workers.idle()
    text = signal.sent[-1][1]
    assert "every week" in text and ' · reminder · "weekly sync" · ' in text


async def test_a_scheduled_task_posts_a_polls_tally(store, memory):
    """A due task can call poll_results and its answer carries the real votes."""
    from datetime import UTC, datetime, timedelta

    from sigbot.scheduler import send_due
    from sigbot.tasks import Tasks

    cfg = make_cfg(search_api_key="k")
    signal, http = FakeSignal(), httpx.AsyncClient()
    store.add_poll("G==", 500, "pizza or sushi?", ["pizza", "sushi"], author="uuid-alice")
    store.set_poll_vote("G==", 500, "uuid-bob", [0], 510)
    store.set_poll_vote("G==", 500, "uuid-carol", [0], 511)
    store.set_poll_vote("G==", 500, "uuid-dave", [1], 512)
    when = (datetime.now(UTC) + timedelta(minutes=2)).isoformat()
    llm = FakeLLM(
        [("create_reminder", {"when": when, "text": "post the results of the pizza or sushi poll", "task": True, "needs": ["poll_tally"]})],
        [("poll_results", {"question": "pizza or sushi"})],  # the rehearsal, inside creation
        "pizza leads 2-1 in rehearsal",
        "ok, results in 2 minutes",
        [("poll_results", {"question": "pizza or sushi"})],  # the task, when due
        "pizza wins 2-1",
    )
    router = main.build_router(cfg, store, llm, "persona", signal, http, memory)
    await router.on_message(main.parse_envelope(event(1000, "￼ post the poll results in 2 minutes", mentions=BOT_MENTION)))
    await router.workers.idle()
    (r,) = store.pending_reminders("G==")

    tasks = Tasks(cfg, store, llm, "persona", main.build_task_tools(cfg, store, http, memory), memory)
    assert await send_due(cfg, store, signal, now=r["due"] + 1, tasks=tasks.result) == 1
    assert signal.sent[-1][1] == "⏰ pizza wins 2-1"
    # the tool result the model saw carries the real tally from the store
    results = [m["content"] for m in llm.calls[-1]["messages"] if m["role"] == "tool"]
    tally = [c for c in results if "pizza" in c]
    assert tally and "- pizza: 2" in tally[0] and "- sushi: 1" in tally[0]
    # the rehearsal already proved the tally readable at creation time, in front of the asker
    assert "↳ rehearsal: pizza leads 2-1 in rehearsal" in signal.sent[0][1]


async def test_a_scheduled_task_draws_a_group_member(store, memory):
    """A due task can use the roster tool and code, not the model, makes the random pick."""
    from datetime import UTC, datetime, timedelta

    from sigbot.scheduler import send_due
    from sigbot.tasks import Tasks

    cfg = make_cfg()
    signal, http = FakeSignal(), httpx.AsyncClient()
    when = (datetime.now(UTC) + timedelta(minutes=2)).isoformat()
    llm = FakeLLM(
        [("create_reminder", {"when": when, "text": "pick one group member at random and post their fortune", "task": True, "needs": ["members"]})],
        [("group_members", {"pick": 1})],  # the rehearsal, inside creation
        "rehearsal winner fortune",
        "ok, lucky draw in 2 minutes",
        [("group_members", {"pick": 1})],  # the task, when due
        "today's winner fortune",
    )
    router = main.build_router(cfg, store, llm, "persona", signal, http, memory)
    await router.on_message(main.parse_envelope(event(1000, "￼ lucky draw in 2 minutes", mentions=BOT_MENTION)))
    await router.workers.idle()
    (r,) = store.pending_reminders("G==")

    tasks = Tasks(cfg, store, llm, "persona", main.build_task_tools(cfg, store, http, memory, signal), memory)
    assert await send_due(cfg, store, signal, now=r["due"] + 1, tasks=tasks.result) == 1
    assert signal.sent[-1][1] == "⏰ today's winner fortune"

    rehearsal_results = [m["content"] for m in llm.calls[2]["messages"] if m["role"] == "tool"]
    assert rehearsal_results and "checked live just now" in rehearsal_results[0]
    results = [m["content"] for m in llm.calls[-1]["messages"] if m["role"] == "tool"]
    roster = [c for c in results if "Members of this group" in c]
    assert roster and "Picked at random by code from 2 named members:" in roster[0]
    assert "checked live just now" in roster[0]
    assert "- Alice" in roster[0] and "- Bob" in roster[0]
    assert "uuid-" not in roster[0] and "+1555" not in roster[0]
    assert "↳ rehearsal: rehearsal winner fortune" in signal.sent[0][1]


def test_group_members_is_registered_for_replies_and_tasks(store, memory):
    http = httpx.AsyncClient()
    reply_names = {t.name for t in main.build_tools(make_cfg(), store, http, memory, rehearse=False)}
    task_names = {t.name for t in main.build_task_tools(make_cfg(), store, http, memory)}
    assert "group_members" in reply_names and "group_members" in task_names


def test_build_tools_adds_actions_only_with_signal(store, memory):
    http = httpx.AsyncClient()
    actions = {"react", "create_poll", "close_poll", "pin_message"}
    assert not actions & {t.name for t in main.build_tools(make_cfg(), store, http, memory)}
    assert actions <= {t.name for t in main.build_tools(make_cfg(), store, http, memory, signal=FakeSignal())}


def test_build_tools_adds_point_to_message_only_with_signal(store, memory):
    http = httpx.AsyncClient()
    assert "point_to_message" not in {t.name for t in main.build_tools(make_cfg(), store, http, memory)}
    assert "point_to_message" in {t.name for t in main.build_tools(make_cfg(), store, http, memory, signal=FakeSignal())}


async def test_end_to_end_point_to_a_photo_captioned_on_demand(store, memory):
    cfg = make_cfg()
    signal = FakeSignal()
    llm = FakeLLM(
        [("point_to_message", {"query": "bicycle", "photos_only": True})],
        "a red bicycle by a wall",  # the on-demand caption
        "",  # nothing to add after the quoted reply
    )
    router = main.build_router(cfg, store, llm, "persona", signal, httpx.AsyncClient(), memory)
    await router.on_message(main.parse_envelope(
        event(500, "", attachments=[{"id": "bike.jpg", "contentType": "image/jpeg"}], sender="uuid-bob")))
    for ts in range(600, 620):  # pushes the photo out of the recent context
        await router.on_message(main.parse_envelope(event(ts, f"chatter {ts}", sender="uuid-bob")))
    await router.on_message(main.parse_envelope(event(1000, "￼ find the bike photo", mentions=BOT_MENTION)))
    await router.workers.idle()

    assert len(signal.sent) == 1
    _, text, quote, _ = signal.sent[0]
    assert text == "this one 👆" and quote.timestamp == 500 and quote.sender_uuid == "uuid-bob"
    assert store.captions(["bike.jpg"]) == {"bike.jpg": "a red bicycle by a wall"}


def test_build_tools_adds_read_file_only_with_signal(store, memory):
    http = httpx.AsyncClient()
    assert "read_file" not in {t.name for t in main.build_tools(make_cfg(), store, http, memory)}
    assert "read_file" in {t.name for t in main.build_tools(make_cfg(), store, http, memory, signal=FakeSignal())}


async def test_end_to_end_pdf_then_read_file_later(store, memory):
    from fakes import make_pdf

    class Files(FakeSignal):
        async def attachment(self, attachment_id):
            return make_pdf(["Ferry departs 08:40 from pier 2"])

    cfg = make_cfg()
    signal = Files()
    llm = FakeLLM("08:40 from pier 2", [("read_file", {"name": "ferry"})], "still 08:40")
    router = main.build_router(cfg, store, llm, "persona", signal, httpx.AsyncClient(), memory)
    await router.on_message(main.parse_envelope(event(
        1000, "￼ when does it leave?", mentions=BOT_MENTION,
        attachments=[{"id": "f1", "contentType": "application/pdf", "filename": "ferry-tickets.pdf"}])))
    await router.workers.idle()  # two separate turns: the question about the file comes after the first reply
    await router.on_message(main.parse_envelope(event(2000, "￼ remind me of the ferry time?", mentions=BOT_MENTION)))
    await router.workers.idle()

    first = llm.calls[0]["messages"][1]["content"]
    assert '<file name="ferry-tickets.pdf" pages="1">' in first[1]["text"]
    assert "read_file" in llm.calls[1]["messages"][0]["content"]
    assert "[file: ferry-tickets.pdf]" in llm.calls[1]["messages"][1]["content"][0]["text"]
    result = llm.calls[2]["messages"][-1]["content"]
    assert "Ferry departs 08:40" in result
    assert [s[1] for s in signal.sent] == ["08:40 from pier 2", "still 08:40"]


def test_build_tools_adds_catch_up_only_with_an_llm(store, memory):
    http = httpx.AsyncClient()
    assert "catch_up" not in {t.name for t in main.build_tools(make_cfg(), store, http, memory)}
    assert "catch_up" in {t.name for t in main.build_tools(make_cfg(), store, http, memory, llm=FakeLLM())}


def test_journal_keeps_only_the_memory_tools(store, memory):
    journal = main.Journal(make_cfg(), store, memory, FakeLLM())
    names = {s["function"]["name"] for s in journal.brain.tools.specs()}
    assert names == {"memory_search", "memory_read", "memory_write"}
    assert "catch_up" not in names


async def test_end_to_end_reaction_only_answer(store, memory):
    cfg = make_cfg()
    signal = FakeSignal()
    llm = FakeLLM([("react", {"emoji": "❤️"})], "")
    router = main.build_router(cfg, store, llm, "persona", signal, httpx.AsyncClient(), memory)
    await router.on_message(main.parse_envelope(event(1000, "￼ thank you!", mentions=BOT_MENTION)))
    await router.workers.idle()
    assert signal.actions == [("react", "group.Rz09", "❤️", "+15555550111", 1000)]
    assert signal.sent == []


async def test_end_to_end_catch_up(store, memory):
    cfg = make_cfg()
    signal = FakeSignal()
    llm = FakeLLM([("catch_up", {})], "**1 message since yesterday**")
    router = main.build_router(cfg, store, llm, "persona", signal, httpx.AsyncClient(), memory)
    now_ms = int(time.time() * 1000)

    await router.on_message(main.parse_envelope(event(now_ms - 60_000, "@Alice cabin is booked", sender="uuid-bob")))
    await router.on_message(main.parse_envelope(event(now_ms, "￼ what did I miss?", mentions=BOT_MENTION)))
    await router.workers.idle()

    assert "catch_up" in llm.calls[0]["messages"][0]["content"]  # the prompt's catch-up guidance
    result = next(m["content"] for m in llm.calls[1]["messages"] if m["role"] == "tool")
    assert result.startswith("Catch-up for Alice since ")
    assert "1 message (1 mention them)" in result and "→ YOU" in result and "Bob: @Alice cabin is booked" in result
    assert "what did I miss" not in result  # the trigger itself is not part of the catch-up
    assert signal.sent[0][1] == "**1 message since yesterday**"


def test_prune_once_uses_ms_cutoff(store):
    cfg = make_cfg(history_days=14)
    now = 1_800_000_000.0
    day_ms = 86400 * 1000
    for age_days in (20, 13):
        store.add_message(ts=int(now * 1000) - age_days * day_ms, chat="G==", sender="a", sender_name="A",
                          text=f"{age_days}d old")
    assert main.prune_once(cfg, store, now) == 1
    assert [r["text"] for r in store.recent("G==", 10)] == ["13d old"]


async def test_pump_survives_a_malformed_event(store, caplog):
    class Source:
        async def receive(self):
            yield {"envelope": {"dataMessage": {"pollVote": {"targetSentTimestamp": 1, "optionIndexes": [{"bad": 1}]},
                                              "timestamp": 1, "groupInfo": {"groupId": "G=="}}}}
            yield event(2, "fine")

    class SpyRouter:
        def __init__(self):
            self.seen = []

        async def on_message(self, msg):
            self.seen.append(msg.timestamp)

    router = SpyRouter()
    with caplog.at_level("WARNING"):
        await main.pump(Source(), router)
    await asyncio.sleep(0)
    assert router.seen == [2]  # the poisoned poll vote is dropped, the loop lives on
    assert "dropping an event" in caplog.text


async def test_pump_does_not_block_on_slow_handlers(store):
    release = asyncio.Event()

    class SlowRouter:
        def __init__(self):
            self.seen = []

        async def on_message(self, msg):
            self.seen.append(msg.timestamp)
            if msg.timestamp == 1:
                await release.wait()

    class Source:
        async def receive(self):
            yield event(1, "slow")
            yield {"envelope": {}}  # not a message: skipped
            yield event(2, "fast")

    router = SlowRouter()
    await asyncio.wait_for(main.pump(Source(), router), timeout=1)  # hangs if pump awaits each handler
    await asyncio.sleep(0)
    assert router.seen == [1, 2]
    release.set()
    await asyncio.sleep(0)


async def test_end_to_end_mention_with_image(store, memory):
    cfg = make_cfg()
    signal = FakeSignal()
    llm = FakeLLM("that's a cat")
    router = main.build_router(cfg, store, llm, "persona", signal, httpx.AsyncClient(), memory)

    await router.on_message(main.parse_envelope(event(500, "earlier chat")))
    trigger = event(1000, "￼ what is this?", mentions=BOT_MENTION,
                    attachments=[{"id": "cat.jpg", "contentType": "image/jpeg"}])
    await router.on_message(main.parse_envelope(trigger))
    await router.workers.idle()

    parts = llm.calls[0]["messages"][1]["content"]
    user = parts[0]["text"]
    assert user.count("@sigbot what is this?") == 1
    assert "earlier chat" in user
    assert [p["image_url"]["url"].split(";", 1)[0] for p in parts[1:] if p["type"] == "image_url"] == ["data:image/jpeg"]
    assert '<memory chat="group">' in llm.calls[0]["messages"][0]["content"]

    recipient, text, quote, _ = signal.sent[0]
    assert text == "that's a cat" and quote.timestamp == 1000
    assert store.recent("G==", 10)[-1]["text"] == "that's a cat"
    assert store.get_message(1000)["attachments"] == [Attachment("cat.jpg", "image/jpeg")]


async def test_startup_reconcile_adds_profiles_skips_bot_and_keeps_config_names(store, memory):
    class Directory(FakeSignal):
        async def group_member_names(self, group_id):
            assert group_id == "G=="
            return {"uuid-alice": ("Alicia", ""), "+15555550100": ("sigbot", ""), "uuid-sara": ("Sara", "Lee")}

    cfg = make_cfg(store)
    await main.reconcile_once(cfg, store, memory, Directory(), 1000, startup=True)
    assert cfg.members == {"uuid-alice": "Alice", "uuid-bob": "Bob", "uuid-sara": "Sara"}
    assert cfg.group_names["G=="] == "Pals"


async def test_startup_reconcile_failure_is_not_fatal(store, memory):
    class Broken(FakeSignal):
        async def groups(self):
            raise httpx.ConnectError("down")

        async def group_member_names(self, group_id):
            raise httpx.ConnectError("down")

    cfg = make_cfg(store)
    assert await main.reconcile_once(cfg, store, memory, Broken(), 1000, startup=True) is None
    assert cfg.members == {"uuid-alice": "Alice", "uuid-bob": "Bob"}
    assert cfg.group_names.get("G==", "") == ""  # unknown: never relabels an existing folder


def test_history_days_zero_keeps_everything(store):
    cfg = make_cfg(history_days=0)
    store.add_message(ts=1, chat="G==", sender="u", sender_name="A", text="ancient")
    assert main.prune_once(cfg, store, now=10**10) == 0
    assert [r["text"] for r in store.recent("G==", 10)] == ["ancient"]


async def test_end_to_end_link_then_read_group_memory_from_private_chat(store, memory):
    cfg = make_cfg(dm_allowlist=["uuid-alice"])
    memory.folder("G==", "Pals", is_group=True)
    memory.write("G==", "MEMORY.md", "- busan trip in may")
    signal = FakeSignal()
    llm = FakeLLM([("memory_search", {"query": "busan", "chat": "Pals"})], "you're going to busan in may")
    router = main.build_router(cfg, store, llm, "persona", signal, httpx.AsyncClient(), memory)

    await router.on_message(main.parse_envelope(event(100, "/link pals", group=None)))
    assert signal.sent[-1][1] == "linked Pals (read-only)" and llm.calls == []

    await router.on_message(main.parse_envelope(event(200, "what's planned?", group=None)))
    await router.workers.idle()
    assert 'chat="<name>"' in llm.calls[0]["messages"][0]["content"]
    assert llm.calls[1]["messages"][-1]["content"] == "MEMORY.md:3: - busan trip in may"
    assert signal.sent[-1][1] == "you're going to busan in may"


def test_logs_go_to_a_rotating_file_and_the_console(tmp_path):
    import logging
    from logging.handlers import RotatingFileHandler

    root = logging.getLogger()
    level = root.level
    handlers = main.setup_logging("INFO", tmp_path / "data" / "logs")
    try:
        file_handler = next(h for h in handlers if isinstance(h, RotatingFileHandler))
        assert any(type(h) is logging.StreamHandler for h in handlers)
        assert file_handler.baseFilename == str(tmp_path / "data" / "logs" / "sigbot.log")
        assert (file_handler.maxBytes, file_handler.backupCount) == (2 * 1024 * 1024, 4)  # 5 files of 2 MB
        logging.getLogger("sigbot.test").info("hello log")
        file_handler.flush()
        line = (tmp_path / "data" / "logs" / "sigbot.log").read_text().strip()
        assert line.endswith("INFO sigbot.test: hello log")
        assert all(h.formatter._fmt == main.LOG_FORMAT for h in handlers)
    finally:
        for h in handlers:
            root.removeHandler(h)
            h.close()
        root.setLevel(level)


def test_default_log_file_is_under_data_logs():
    assert str(main.LOG_DIR) == "data/logs"


async def test_startup_reconcile_learns_each_served_group_and_logs_it(store, memory, caplog):
    caplog.set_level("INFO")

    class Directory(FakeSignal):
        async def groups(self):
            return [{"internal_id": "G==", "name": "Pals", "members": ["uuid-alice", "uuid-bot"]},
                    {"internal_id": "B==", "name": "Book Club", "members": ["uuid-bob", "uuid-cleo", "uuid-bot"]},
                    {"internal_id": "X==", "name": "Family", "members": ["uuid-alice", "uuid-bot"]}]

        async def group_member_names(self, group_id):
            return {"uuid-cleo": ("Cleo", "")} if group_id == "B==" else {}

    cfg = make_cfg(store, group_ids=["B==", "Z=="])
    await main.reconcile_once(cfg, store, memory, Directory(), 1000, startup=True)
    assert cfg.group_names == {"G==": "Pals", "B==": "Book Club"}  # X== isn't served: nothing learned
    assert cfg.group_members == {"G==": ["uuid-alice"], "B==": ["uuid-bob", "uuid-cleo"]}
    assert cfg.names_in("B==") == ["Bob", "Cleo"]
    assert "a group in group_ids has never been seen" in caplog.text  # Z==
    assert "serving Book Club: Bob, Cleo" in caplog.text


async def test_models_are_checked_from_one_fetch_and_text_only_ones_noted(cfg, caplog):
    from sigbot.checks import Catalogue

    models = {"data": [
        {"id": "good/m", "supported_parameters": ["tools"], "architecture": {"input_modalities": ["text", "image"]}},
        {"id": "flint/m", "supported_parameters": ["tools"], "architecture": {"input_modalities": ["text"]}},
        {"id": "notools/m", "supported_parameters": [], "architecture": {"input_modalities": ["text", "image"]}},
    ]}
    fetches = []

    def handler(request):
        fetches.append(request.url)
        return httpx.Response(200, json=models)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    cfg.model, cfg.vision_model = "good/m", ""
    cfg.models, cfg.text_only_models = ["good/m", "flint/m", "notools/m", "typo/m"], []
    cfg.think_url = "http://thinker:8090"
    cfg.think_models = ["gemini-3.8-flash-medium", "Bad Name", "nim/nvidia/Some-Model", "x/strong"]
    main.check_models(cfg, {None: await Catalogue.fetch(http, "http://llm")})
    assert len(fetches) == 1
    assert cfg.text_only_models == ["flint/m"]
    assert "notools/m: no tool calling" in caplog.text and "'typo/m' not found" in caplog.text
    assert "flint/m: no image input" not in caplog.text  # text-only is fine on the list
    assert "left out 'Bad Name'" in caplog.text and "gemini-3.8-flash-medium" not in caplog.text
    # ids with a slash run in-process, not in the thinker container, so its name rule doesn't apply
    assert "nim/nvidia" not in caplog.text and "x/strong" not in caplog.text
    assert cfg.think_models == ["gemini-3.8-flash-medium", "nim/nvidia/Some-Model", "x/strong"]


def test_bare_think_names_keep_their_form_without_a_thinker_container(cfg, caplog):
    """With no THINK_URL a bare name runs in-process on LLM_BASE_URL (OpenAI's "gpt-…" ids have no
    slash), so the container's name rule must not drop it."""
    cfg.think_url = ""
    from sigbot.checks import Catalogue

    cfg.think_models = ["gpt-5.5", "Bad Name"]
    main.check_models(cfg, {None: Catalogue("http://llm", None, "offline")})
    assert cfg.think_models == ["gpt-5.5", "Bad Name"]
    assert "left out" not in caplog.text


async def test_model_list_fetch_is_retried(cfg, caplog):
    calls = []

    def handler(request):
        calls.append(1)
        if len(calls) < 2:
            return httpx.Response(503)
        return httpx.Response(200, json={"data": [{"id": cfg.model}]})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    catalogue = await main.fetch_catalogue(http, "http://llm", pause=0)
    assert len(calls) == 2 and catalogue.models is not None


def test_failed_model_check_warns_once(cfg, caplog):
    from sigbot.checks import Catalogue

    cfg.models = ["a/m", "b/m"]
    main.check_models(cfg, {None: Catalogue("http://llm", None, "timeout")})
    assert caplog.text.count("couldn't check") == 1


def test_models_from_another_provider_are_checked_against_its_own_list(cfg, caplog):
    from sigbot.checks import Catalogue

    cfg.providers = {"nim": {"base_url": "http://nim", "key_env": "K"}}
    cfg.model, cfg.vision_model = "nim/nvidia/ultra", "nim/nvidia/vl"
    cfg.models, cfg.text_only_models = ["nim/nvidia/ultra", "nim/nvidia/typo", "or/model"], ["nim/nvidia/ultra"]
    nim = Catalogue("http://nim", {"nvidia/ultra": {"id": "nvidia/ultra"}, "nvidia/vl": {"id": "nvidia/vl"}})
    openrouter = Catalogue("http://or", {"or/model": {"id": "or/model", "supported_parameters": ["tools"],
                                                      "architecture": {"input_modalities": ["text", "image"]}}})
    main.check_models(cfg, {None: openrouter, "nim": nim})
    assert "'nvidia/typo' not found at http://nim" in caplog.text
    assert "ultra" not in caplog.text.split("text-only models")[0]  # no capabilities published: no warnings
    assert cfg.text_only_models == ["nim/nvidia/ultra"]


def _bare_install(tmp_path, monkeypatch, yaml=""):
    """A config that names no Signal account, as `sigbot setup` installs have it."""
    path = tmp_path / "config.yaml"
    path.write_text(f"timezone: UTC\ndb_path: {tmp_path / 'sigbot.db'}\npersona_path: {tmp_path / 'none.md'}\n" + yaml)
    monkeypatch.setenv("SIGBOT_CONFIG", str(path))
    for key, value in {"SIGNAL_API_URL": "http://signal", "LLM_BASE_URL": "http://llm/v1", "LLM_API_KEY": "key"}.items():
        monkeypatch.setenv(key, value)
    for key in ("BOT_NUMBER", "BOT_UUID", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    return path


async def test_bot_without_a_signal_account_exits_pointing_at_setup(tmp_path, monkeypatch):
    import pytest

    _bare_install(tmp_path, monkeypatch, "model: m/x\n")
    with pytest.raises(SystemExit) as stopped:
        await main.main()
    assert "sigbot setup" in str(stopped.value) and "BOT_NUMBER" in str(stopped.value)


async def test_bot_starts_as_the_account_setup_saved(tmp_path, monkeypatch):
    import pytest

    from sigbot.onboarding import save_identity
    from sigbot.store import Store

    _bare_install(tmp_path, monkeypatch)  # no reply model: main stops right after the account check
    save_identity(Store(tmp_path / "sigbot.db"), "+15555550100", "uuid-bot")
    with pytest.raises(SystemExit) as stopped:
        await main.main()
    assert "no reply model" in str(stopped.value)  # past the account check: the saved account was adopted


async def test_bot_with_nothing_set_up_names_everything_setup_would_ask(tmp_path, monkeypatch):
    import pytest

    path = _bare_install(tmp_path, monkeypatch, "model: m/x\n")
    path.write_text(path.read_text().replace("timezone: UTC\n", ""))
    for key in ("LLM_BASE_URL", "LLM_API_KEY"):
        monkeypatch.delenv(key)
    with pytest.raises(SystemExit) as stopped:
        await main.main()
    message = str(stopped.value)
    assert message.startswith("no model endpoint and key, no timezone, no Signal account for the bot — run `sigbot setup`")
    assert "LLM_BASE_URL and its key in .env, timezone in config.yaml, BOT_NUMBER and BOT_UUID in .env" in message


async def test_bot_starts_with_the_endpoint_key_and_timezone_setup_saved(tmp_path, monkeypatch):
    import pytest

    from sigbot.onboarding import save_endpoint, save_identity, save_timezone
    from sigbot.store import Store

    path = _bare_install(tmp_path, monkeypatch)  # no reply model: main stops right after the setup check
    path.write_text(path.read_text().replace("timezone: UTC\n", ""))
    for key in ("LLM_BASE_URL", "LLM_API_KEY"):
        monkeypatch.delenv(key)
    store = Store(tmp_path / "sigbot.db")
    save_identity(store, "+15555550100", "uuid-bot")
    save_endpoint(store, "https://models.example/v1", "sk-typed")
    with pytest.raises(SystemExit) as stopped:
        await main.main()
    assert str(stopped.value).startswith("no timezone — run `sigbot setup`")
    save_timezone(store, "Europe/Berlin")
    with pytest.raises(SystemExit) as stopped:
        await main.main()
    assert "no reply model" in str(stopped.value)  # past the setup check: everything saved was adopted


def test_model_commands_without_a_key_say_how_to_get_one(tmp_path, monkeypatch):
    import asyncio

    import pytest

    from sigbot import cli
    from sigbot.onboarding import save_endpoint

    _bare_install(tmp_path, monkeypatch, "model: m/x\n")
    monkeypatch.delenv("LLM_API_KEY")
    monkeypatch.setattr(cli, "load_dotenv", lambda: None)
    with pytest.raises(SystemExit) as stopped:
        asyncio.run(cli.models_test())
    assert str(stopped.value).startswith("no model key — run `sigbot setup`")
    settings = cli.live_settings(cli.load_cli_config())  # settings commands need no key
    save_endpoint(settings.store, "http://llm/v1", "sk-typed")
    assert cli.live_settings(cli.load_cli_config(), needs=("llm_base_url", "llm_api_key")).llm_api_key == "sk-typed"


def test_scripted_config_commands_work_before_and_after_setup_saves_the_account(tmp_path, monkeypatch, capsys):
    import sys

    from sigbot import cli
    from sigbot.onboarding import save_identity

    _bare_install(tmp_path, monkeypatch, "model: m/x\n")
    monkeypatch.setattr(cli, "load_dotenv", lambda: None)
    monkeypatch.setattr(sys, "argv", ["sigbot", "config", "get", "model"])
    cli.main()
    assert capsys.readouterr().out.startswith("model: m/x")
    settings = cli.live_settings(cli.load_cli_config())
    assert settings.bot_number == ""
    save_identity(settings.store, "+15555550100", "uuid-bot")
    assert cli.live_settings(cli.load_cli_config()).bot_number == "+15555550100"


def test_sigbot_setup_opens_the_console_on_the_setup_tab(tmp_path, monkeypatch):
    import sys

    import sigbot.tui.app as tui_app
    from sigbot import cli

    (tmp_path / "config.yaml").write_text("bot_name: sigbot\n")  # nothing set at all: setup still opens
    monkeypatch.setenv("SIGBOT_CONFIG", str(tmp_path / "config.yaml"))
    for key in ("SIGNAL_API_URL", "LLM_BASE_URL", "LLM_API_KEY", "OPENROUTER_API_KEY", "BOT_NUMBER", "BOT_UUID"):
        monkeypatch.delenv(key, raising=False)
    seen = {}
    monkeypatch.setattr(sys, "argv", ["sigbot", "setup"])
    monkeypatch.setattr(cli, "load_dotenv", lambda: None)
    monkeypatch.setattr(cli, "has_terminal", lambda: True)
    monkeypatch.setattr(tui_app, "run_console", lambda cfg, initial_tab: seen.update(cfg=cfg, tab=initial_tab))
    cli.main()
    assert seen["tab"] == "setup"
    assert set(seen["cfg"].missing) == {"signal_api_url", "bot_number", "bot_uuid", "llm_base_url", "llm_api_key", "timezone"}


def test_sigbot_setup_without_a_config_file_says_how_to_make_one(tmp_path, monkeypatch, capsys):
    import sys

    import pytest

    from sigbot import cli

    monkeypatch.setenv("SIGBOT_CONFIG", str(tmp_path / "config.yaml"))
    monkeypatch.setattr(sys, "argv", ["sigbot", "setup"])
    monkeypatch.setattr(cli, "load_dotenv", lambda: None)
    monkeypatch.setattr(cli, "has_terminal", lambda: True)
    with pytest.raises(SystemExit):
        cli.main()
    err = capsys.readouterr().err
    assert err.startswith("sigbot setup: no ") and "copy config.example.yaml" in err


def test_build_tools_registers_inspect_image_only_with_signal_and_llm(store, memory):
    http = httpx.AsyncClient()
    assert "inspect_image" not in {t.name for t in main.build_tools(make_cfg(), store, http, memory)}
    assert "inspect_image" not in {t.name for t in main.build_tools(make_cfg(), store, http, memory, signal=FakeSignal())}
    assert "inspect_image" not in {t.name for t in main.build_tools(make_cfg(), store, http, memory, llm=FakeLLM())}
    assert "inspect_image" in {t.name for t in main.build_tools(
        make_cfg(), store, http, memory, signal=FakeSignal(), llm=FakeLLM())}


async def test_end_to_end_receipt_photo_is_inspected_then_split_equally(store, memory):
    cfg = make_cfg(vision_model="vision/model")
    signal = FakeSignal()
    llm = FakeLLM(
        [("inspect_image", {"intent": "transcribe every receipt line item, quantity, price, subtotal, tax, tip, discount and total verbatim"})],
        "subtotal 225.66\ntax 17.02\ntotal 242.68",  # the inspect_image call, on the vision model
        [("split_bill", {"equal_split": True, "ways": 5, "total": "242.68"})],
        "split five ways",
    )
    router = main.build_router(cfg, store, llm, "persona", signal, httpx.AsyncClient(), memory)

    await router.on_message(main.parse_envelope(event(
        500, "", attachments=[{"id": "receipt.jpg", "contentType": "image/jpeg", "filename": "receipt.jpg"}])))
    store.set_caption("receipt.jpg", "a restaurant receipt")  # already captioned: the reply doesn't spend a call on it
    await router.on_message(main.parse_envelope(event(1000, "￼ split this 5 ways", mentions=BOT_MENTION)))
    await router.workers.idle()

    assert llm.calls[0]["model"] == "test/model"       # the text reply model chose inspect_image
    assert llm.calls[1]["model"] == "vision/model"     # the inspection itself hit the vision model
    assert llm.calls[2]["model"] == "test/model"       # then the text model chose split_bill
    assert llm.calls[3]["model"] == "test/model"
    inspect_content = llm.calls[1]["messages"][0]["content"]
    assert "transcribe every receipt line item" in inspect_content[0]["text"]
    split_result = [m["content"] for m in llm.calls[3]["messages"] if m["role"] == "tool"][-1]
    assert "equal split (5 ways): 3 × 48.54, 2 × 48.53" in split_result
    assert signal.sent[-1][1] == "split five ways\n\n🧾 3 × 48.54 · 2 × 48.53 · total 242.68"


def test_router_and_bot_share_one_redo_offer_registry(store, memory):
    cfg = make_cfg()
    router = main.build_router(cfg, store, FakeLLM(), "persona", FakeSignal(), httpx.AsyncClient(), memory)
    bot = router.workers.process.__self__
    assert router.offers is not None and bot.offers is router.offers
