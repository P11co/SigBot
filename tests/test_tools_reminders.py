import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from sigbot.tools import ToolContext, ToolRegistry
from sigbot.tools.reminders import reminder_tools

SEOUL = ZoneInfo("Asia/Seoul")
NOW = datetime(2026, 10, 28, 18, 0, tzinfo=SEOUL)
CTX = ToolContext("G==", "uuid-alice", "Alice", NOW)


async def test_create_with_offset_and_naive_time(store):
    tools = ToolRegistry(reminder_tools(store))
    out = await tools.run("create_reminder", '{"when": "2026-10-30T18:00:00+09:00", "text": "book table"}', CTX)
    assert out == "reminder #1 set for Fri 2026-10-30 18:00"
    await tools.run("create_reminder", '{"when": "2026-10-29T09:00:00", "text": "gym"}', CTX)  # naive = local
    due = [r["due"] for r in store.pending_reminders("G==")]
    assert due == [
        int(datetime(2026, 10, 29, 9, 0, tzinfo=SEOUL).timestamp()),
        int(datetime(2026, 10, 30, 18, 0, tzinfo=SEOUL).timestamp()),
    ]
    assert store.pending_reminders("G==")[0]["creator"] == "uuid-alice"


async def test_rejects_past_and_far_future(store):
    tools = ToolRegistry(reminder_tools(store))
    past = await tools.run("create_reminder", '{"when": "2026-10-28T17:00:00", "text": "x"}', CTX)
    far = await tools.run("create_reminder", '{"when": "2028-01-01T00:00:00", "text": "x"}', CTX)
    assert past.startswith("error:") and far.startswith("error:")
    assert store.pending_reminders("G==") == []


async def test_list_and_cancel(store):
    tools = ToolRegistry(reminder_tools(store))
    assert await tools.run("list_reminders", "{}", CTX) == "no pending reminders"
    await tools.run("create_reminder", '{"when": "2026-10-30T18:00:00", "text": "book table"}', CTX)
    assert await tools.run("list_reminders", "{}", CTX) == "#1 Fri 10-30 18:00: book table"
    assert await tools.run("cancel_reminder", '{"id": 1}', CTX) == "cancelled #1"
    assert await tools.run("cancel_reminder", '{"id": 1}', CTX) == "no pending reminder #1 in this chat"


def create(tools, when, text, repeat=None, ctx=CTX):
    args = {"when": when, "text": text}
    if repeat is not None:
        args["repeat"] = repeat
    return tools.run("create_reminder", json.dumps(args), ctx)


async def test_create_repeating_reminder(store):
    tools = ToolRegistry(reminder_tools(store))
    out = await create(tools, "2026-11-01T20:00:00", "plan the week", {"freq": "weekly"})
    assert out == "repeating reminder #1 set: every Sun 20:00, first on Sun 2026-11-01 20:00"
    row = store.pending_reminders("G==")[0]
    assert row["repeat"] == {"freq": "weekly", "interval": 1, "weekdays": ["sun"]}  # anchored explicitly
    assert row["due"] == int(datetime(2026, 11, 1, 20, 0, tzinfo=SEOUL).timestamp())


async def test_monthly_and_yearly_remember_their_first_day(store):
    tools = ToolRegistry(reminder_tools(store))
    await create(tools, "2026-10-31T09:00:00", "rent", {"freq": "monthly"})
    await create(tools, "2027-03-03T09:00:00", "🎂 Bob's birthday", {"freq": "yearly"})
    assert [r["repeat"] for r in store.pending_reminders("G==")] == [
        {"freq": "monthly", "interval": 1, "day": 31},
        {"freq": "yearly", "interval": 1, "month": 3, "day": 3},
    ]


async def test_weekly_first_time_moves_to_the_first_listed_weekday(store):
    tools = ToolRegistry(reminder_tools(store))
    # the model's Fri 10-30 date is not trusted: the first Mon/Thu after NOW (Wed 10-28 18:00) is Thu 10-29
    out = await create(tools, "2026-10-30T08:30:00", "gym", {"freq": "weekly", "interval": 2, "weekdays": ["mon", "thu"]})
    assert out == "repeating reminder #1 set: every 2 weeks Mon/Thu 08:30, first on Thu 2026-10-29 08:30"


async def test_list_shows_repeat_rules_and_one_offs_unchanged(store):
    tools = ToolRegistry(reminder_tools(store))
    await create(tools, "2026-10-30T18:00:00", "book table")
    await create(tools, "2026-10-31T08:30:00", "vitamins", {"freq": "daily"})
    await create(tools, "2026-11-01T20:00:00", "plan the week", {"freq": "weekly"})
    await create(tools, "2026-11-02T08:30:00", "gym", {"freq": "weekly", "interval": 2, "weekdays": ["mon", "thu"]})
    await create(tools, "2026-11-01T09:00:00", "rent", {"freq": "monthly"})
    await create(tools, "2027-03-03T09:00:00", "🎂 Bob", {"freq": "yearly"})
    assert (await tools.run("list_reminders", "{}", CTX)).split("\n") == [
        "#2 every day 08:30: vitamins",                        # first run Thu 10-29 — today's already passed
        "#4 every 2 weeks Mon/Thu 08:30 (next Thu 10-29): gym",  # the next matching day: Thu, not Mon 11-02
        "#1 Fri 10-30 18:00: book table",
        "#5 every month on the 1st 09:00 (next Sun 11-01): rent",
        "#3 every Sun 20:00 (next Sun 11-01): plan the week",
        "#6 every year on Mar 3 09:00 (next Wed 03-03): 🎂 Bob",
    ]


async def test_cancel_stops_a_repeating_series(store):
    tools = ToolRegistry(reminder_tools(store))
    await create(tools, "2026-10-31T08:30:00", "vitamins", {"freq": "daily"})
    assert await tools.run("cancel_reminder", '{"id": 1}', CTX) == "cancelled #1"
    assert store.pending_reminders("G==") == []
    assert store.due_reminders(now=datetime(2027, 1, 1, tzinfo=SEOUL).timestamp()) == []


async def test_at_most_20_repeating_reminders_per_chat(store):
    tools = ToolRegistry(reminder_tools(store))
    for i in range(20):
        assert not (await create(tools, "2026-10-31T08:30:00", f"r{i}", {"freq": "daily"})).startswith("error")
    out = await create(tools, "2026-10-31T08:30:00", "one more", {"freq": "daily"})
    assert out == "error: too many repeating reminders here (20) — cancel some first"
    # one-offs and other chats are not limited by it
    assert (await create(tools, "2026-10-31T08:30:00", "once")).startswith("reminder #21")
    other = ToolContext("G2==", "uuid-alice", "Alice", NOW)
    assert (await create(tools, "2026-10-31T08:30:00", "x", {"freq": "daily"}, ctx=other)).startswith("repeating")


@pytest.mark.parametrize("repeat", [
    {"freq": "hourly"},
    {"freq": "daily", "interval": 0},
    {"freq": "minutely", "interval": 30},
    {"freq": "daily", "every_minutes": 30},
])
async def test_sub_daily_and_bad_rules_are_refused(store, repeat):
    tools = ToolRegistry(reminder_tools(store))
    out = await create(tools, "2026-10-31T08:30:00", "x", repeat)
    assert out.startswith("error:")
    assert store.pending_reminders("G==") == []


async def test_year_limit_applies_to_one_offs_since_repeats_always_start_soon(store):
    tools = ToolRegistry(reminder_tools(store))
    ok = await create(tools, "2027-10-01T09:00:00", "🎂 Alice", {"freq": "yearly"})
    assert ok.startswith("repeating reminder #1")
    # a yearly rule's first occurrence is computed from now — nearest Nov 1 is 3 days out, whatever
    # date the model wrote: the year limit can never fire for a repeat, only for one-offs
    repeat_far = await create(tools, "2027-11-01T09:00:00", "🎂 Bob", {"freq": "yearly"})
    assert repeat_far.startswith("repeating reminder #2")
    assert "first on Sun 2026-11-01 09:00" in repeat_far  # this year's Nov 1, not next year's
    once_far = await create(tools, "2027-11-01T09:00:00", "x")
    assert once_far == "error: that's more than a year away"
    # a repeat whose carrier time already passed today simply starts tomorrow — no spurious error
    past = await create(tools, "2026-10-28T09:00:00", "x", {"freq": "daily"})
    assert "first on Thu 2026-10-29 09:00" in past
    once_past = await create(tools, "2026-10-28T09:00:00", "x")
    assert once_past == "error: that time is in the past"


TASK_TOOLS = ["web_search", "search_history"]


async def test_task_is_stored_and_told_what_it_can_use(store):
    tools = ToolRegistry(reminder_tools(store, task_tools=TASK_TOOLS))
    args = {"when": "2026-10-29T09:00:00", "text": "search today's headlines", "task": True, "needs": ["web"], "repeat": {"freq": "daily"}}
    out = await tools.run("create_reminder", json.dumps(args), CTX)
    assert out.startswith("repeating task #1 set: every day 09:00, first on Thu 2026-10-29 09:00. ")
    # no "cancel it if impossible" caveat: impossibility is an error up front, nothing to retract
    assert "you'll only have: web_search, search_history" in out and "cancel it" not in out
    assert store.pending_reminders("G==")[0]["task"] == 1
    assert await tools.run("list_reminders", "{}", CTX) == "#1 every day 09:00 [task]: search today's headlines"


async def test_one_off_task(store):
    tools = ToolRegistry(reminder_tools(store, task_tools=[]))
    out = await tools.run("create_reminder", '{"when": "2026-10-28T18:02:00", "text": "write a haiku", "task": true, "needs": []}', CTX)
    assert out.startswith("task #1 set for Wed 2026-10-28 18:02. ")
    assert "you'll only have: no tools" in out
    assert await tools.run("list_reminders", "{}", CTX) == "#1 Wed 10-28 18:02 [task]: write a haiku"


async def test_a_task_without_needs_is_refused_and_nothing_is_stored(store):
    tools = ToolRegistry(reminder_tools(store, task_tools=TASK_TOOLS))
    out = await tools.run("create_reminder", '{"when": "2026-10-28T18:02:00", "text": "search headlines", "task": true}', CTX)
    assert out.startswith("error: a task must declare `needs`")
    assert store.pending_reminders("G==") == []


async def test_a_task_needing_an_action_is_an_error_with_nothing_created(store):
    """'Close the poll' can never be scheduled, and the answer is an error —
    not a success with a warning riding on it."""
    tools = ToolRegistry(reminder_tools(store, task_tools=TASK_TOOLS))
    args = '{"when": "2026-10-28T18:02:00", "text": "report the results and close the poll", "task": true, "needs": ["poll_tally", "act_in_chat"]}'
    out = await tools.run("create_reminder", args, CTX)
    assert out.startswith("error: a scheduled task can't act in the chat")
    assert "Nothing was scheduled" in out
    assert store.pending_reminders("G==") == []


async def test_every_impossible_need_is_refused(store):
    tools = ToolRegistry(reminder_tools(store, task_tools=TASK_TOOLS))
    for need in ("photo_or_file", "other_chat", "change_memory", "more_than_daily"):
        args = '{"when": "2026-10-28T18:02:00", "text": "x", "task": true, "needs": ["%s"]}' % need
        out = await tools.run("create_reminder", args, CTX)
        assert out.startswith("error: a scheduled task can't"), need
    assert store.pending_reminders("G==") == []


async def test_a_need_the_runner_lacks_here_is_refused(store):
    # no web_search in this toolset: declaring web must fail even though web is possible in principle
    tools = ToolRegistry(reminder_tools(store, task_tools=["search_history", "memory_search", "memory_read", "poll_results"]))
    out = await tools.run("create_reminder", '{"when": "2026-10-28T18:02:00", "text": "x", "task": true, "needs": ["web"]}', CTX)
    assert "can't give a scheduled task 'web'" in out
    assert store.pending_reminders("G==") == []


async def test_unknown_needs_are_refused(store):
    tools = ToolRegistry(reminder_tools(store, task_tools=TASK_TOOLS))
    out = await tools.run("create_reminder", '{"when": "2026-10-28T18:02:00", "text": "x", "task": true, "needs": ["fly"]}', CTX)
    assert out.startswith("error: unknown needs: fly")
    assert store.pending_reminders("G==") == []


async def test_members_need_is_accepted_when_the_runner_has_group_members(store):
    group_ctx = ToolContext("G==", "uuid-alice", "Alice", NOW, is_group=True)
    tools = ToolRegistry(reminder_tools(store, task_tools=["group_members"]))
    args = '{"when": "2026-10-28T18:02:00", "text": "pick a lucky member", "task": true, "needs": ["members"]}'
    out = await tools.run("create_reminder", args, group_ctx)
    assert out.startswith("task #1 set"), out
    assert store.pending_reminders("G==")[0]["task"] == 1


async def test_members_need_is_refused_without_the_tool_or_in_a_private_chat(store):
    group_ctx = ToolContext("G==", "uuid-alice", "Alice", NOW, is_group=True)
    args = '{"when": "2026-10-28T18:02:00", "text": "pick a lucky member", "task": true, "needs": ["members"]}'

    without = ToolRegistry(reminder_tools(store, task_tools=["search_history"]))
    out = await without.run("create_reminder", args, group_ctx)
    assert "can't give a scheduled task 'members'" in out

    with_tool = ToolRegistry(reminder_tools(store, task_tools=["group_members"]))
    out = await with_tool.run("create_reminder", args, CTX)  # CTX is a private-chat context
    assert out.startswith("error: a private chat has no member list")
    assert store.pending_reminders("G==") == []


def test_members_need_is_in_the_schema(store):
    spec = ToolRegistry(reminder_tools(store, task_tools=["group_members"])).specs()[0]["function"]
    assert "members" in spec["parameters"]["properties"]["needs"]["items"]["enum"]
    assert "see who is in this group" in spec["parameters"]["properties"]["needs"]["description"]


async def test_plain_reminder_says_it_only_posts_its_text_when_tasks_exist(store):
    tools = ToolRegistry(reminder_tools(store, task_tools=TASK_TOOLS))
    out = await tools.run("create_reminder", '{"when": "2026-10-30T18:00:00", "text": "book table"}', CTX)
    assert out == "reminder #1 set for Fri 2026-10-30 18:00 (it posts that text as written; nothing is looked up or done then)"
    assert store.pending_reminders("G==")[0]["task"] == 0


async def test_task_cap_per_chat(store):
    from sigbot.tools.reminders import MAX_TASKS

    tools = ToolRegistry(reminder_tools(store, task_tools=TASK_TOOLS))
    task = '{"when": "2026-10-30T18:00:00", "text": "look it up", "task": true, "needs": ["web"]}'
    for _ in range(MAX_TASKS):
        assert (await tools.run("create_reminder", task, CTX)).startswith("task #")
    out = await tools.run("create_reminder", task, CTX)
    assert out == f"error: too many scheduled tasks here ({MAX_TASKS}) — cancel some first"
    other = ToolContext("H==", "uuid-alice", "Alice", NOW)
    assert (await tools.run("create_reminder", task, other)).startswith("task #")  # per chat
    plain = await tools.run("create_reminder", '{"when": "2026-10-30T18:00:00", "text": "x"}', CTX)
    assert plain.startswith("reminder #")  # plain reminders don't count


async def test_tasks_are_only_offered_when_they_can_run(store):
    def create(tools):
        return ToolRegistry(tools).specs()[0]["function"]

    off, on = create(reminder_tools(store)), create(reminder_tools(store, task_tools=TASK_TOOLS))
    assert "task" not in off["parameters"]["properties"] and "task" not in off["description"]
    assert "as written" in off["description"]  # a plain reminder never does anything at that time
    assert on["parameters"]["properties"]["task"]["type"] == "boolean"
    assert "web_search, search_history" in on["description"]
    out = await ToolRegistry(reminder_tools(store)).run(
        "create_reminder", '{"when": "2026-10-30T18:00:00", "text": "look it up", "task": true}', CTX)
    assert out.startswith("error: scheduled tasks aren't available")
    assert store.pending_reminders("G==") == []


async def test_a_cancelled_id_is_never_reused(store):
    """Two receipts for #12 in one chat make /cancel 12 hit the wrong row."""
    tools = ToolRegistry(reminder_tools(store))
    await create(tools, "2026-10-30T18:00:00", "first")
    assert await tools.run("cancel_reminder", '{"id": 1}', CTX) == "cancelled #1"
    out = await create(tools, "2026-10-30T19:00:00", "second")
    assert out.startswith("reminder #2")  # not #1 again — the dead receipt's handle stays dead


async def test_a_weekday_rule_created_on_a_saturday_first_runs_monday(store):
    """The model's invented Tuesday must not skip the Monday the user asked for."""
    saturday = ToolContext("G==", "uuid-alice", "Alice", datetime(2026, 10, 31, 12, 0, tzinfo=SEOUL))  # a Saturday
    tools = ToolRegistry(reminder_tools(store))
    # the model even passes Tuesday: code computes the first occurrence anyway
    out = await create(tools, "2026-11-03T08:00:00", "weather", {"freq": "weekly", "weekdays": ["weekdays"]}, ctx=saturday)
    assert "first on Mon 2026-11-02 08:00" in out  # Monday — and the receipt says so
