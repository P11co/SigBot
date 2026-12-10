from fakes import FakeSignal

from sigbot.scheduler import send_due
from sigbot.signal_client import group_recipient


async def test_sends_due_reminders_with_mention(cfg, store):
    signal = FakeSignal()
    store.add_reminder(creator="uuid-alice", chat="G==", due=1000, text="book table")
    store.add_reminder(creator="uuid-bob", chat="G==", due=5000, text="later")

    assert await send_due(cfg, store, signal, now=1010) == 1
    recipient, text, _, mentions = signal.sent[0]
    assert recipient == group_recipient("G==")
    assert text == "@Alice ⏰ book table"
    assert mentions == [(0, 6, "uuid-alice")]
    assert await send_due(cfg, store, signal, now=1010) == 0  # marked done


async def test_late_reminder_is_flagged(cfg, store):
    signal = FakeSignal()
    store.add_reminder(creator="uuid-alice", chat="G==", due=1000, text="x")
    await send_due(cfg, store, signal, now=1000 + 3600)
    assert signal.sent[0][1] == "@Alice ⏰ (late) x"


async def test_dm_reminder_has_no_mention(cfg, store):
    signal = FakeSignal()
    store.add_reminder(creator="uuid-alice", chat="uuid-alice", due=1, text="x")
    await send_due(cfg, store, signal, now=2)
    assert signal.sent[0][0] == "uuid-alice"
    assert signal.sent[0][1] == "⏰ x"
    assert signal.sent[0][3] == []


async def test_failed_send_stays_pending(cfg, store):
    class Broken(FakeSignal):
        async def send(self, *a, **kw):
            raise RuntimeError("down")

    store.add_reminder(creator="uuid-alice", chat="G==", due=1, text="x")
    assert await send_due(cfg, store, Broken(), now=2) == 0
    assert len(store.due_reminders(now=2)) == 1


async def test_group_reminder_for_a_group_no_longer_configured_is_dropped(cfg, store):
    signal = FakeSignal()
    store.add_reminder(creator="uuid-alice", chat="OLD-TEST-GROUP", due=1, text="x", is_group=True)
    assert await send_due(cfg, store, signal, now=2) == 0
    assert signal.sent == []
    assert store.due_reminders(now=2) == []


async def test_reminder_that_keeps_failing_is_given_up_after_a_day(cfg, store):
    from sigbot.scheduler import GIVE_UP_AFTER, MAX_ATTEMPTS

    class Broken(FakeSignal):
        async def send(self, *a, **kw):
            raise RuntimeError("400")

    store.add_reminder(creator="uuid-alice", chat="uuid-alice", due=1, text="x")
    for _ in range(MAX_ATTEMPTS):
        await send_due(cfg, store, Broken(), now=2)
    assert len(store.due_reminders(now=2)) == 1  # still retrying soon after it was due
    await send_due(cfg, store, Broken(), now=2 + GIVE_UP_AFTER)
    assert store.due_reminders(now=2 + GIVE_UP_AFTER) == []


async def test_scheduler_loop_survives_a_database_error(cfg, store):
    import asyncio
    import sqlite3

    from sigbot.scheduler import run_scheduler

    ticks = []
    real = store.due_reminders

    def flaky(now):
        ticks.append(now)
        if len(ticks) == 1:
            raise sqlite3.OperationalError("database is locked")
        return real(now)

    store.due_reminders = flaky
    task = asyncio.create_task(run_scheduler(cfg, store, FakeSignal(), interval=0))
    for _ in range(100):
        await asyncio.sleep(0)
        if len(ticks) >= 2:
            break
    assert not task.done()
    task.cancel()
    assert len(ticks) >= 2


async def test_reminder_body_is_formatted_but_the_mention_prefix_is_not(cfg, store):
    signal = FakeSignal()
    store.add_reminder(creator="uuid-alice", chat="G==", due=1, text="**book** table, ~10 min early")
    store.add_reminder(creator="uuid-alice", chat="uuid-alice", due=1, text="2*3 *pizzas*")
    await send_due(cfg, store, signal, now=2)
    assert signal.sent[0][1] == "@Alice ⏰ **book** table, \\~10 min early"
    assert signal.sent[0][3] == [(0, 6, "uuid-alice")]  # offsets unchanged
    assert signal.sent[1][1] == "⏰ 2\\*3 *pizzas*"


def ts(*args):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    return int(datetime(*args, tzinfo=ZoneInfo("Asia/Seoul")).timestamp())


DAILY = {"freq": "daily", "interval": 1}


async def test_repeating_reminder_is_rescheduled_after_sending(cfg, store):
    signal = FakeSignal()
    rid = store.add_reminder(creator="uuid-alice", chat="G==", due=ts(2026, 10, 30, 8, 30), text="vitamins",
                             repeat=DAILY)
    assert await send_due(cfg, store, signal, now=ts(2026, 10, 30, 8, 30) + 10) == 1
    assert signal.sent[0][1] == "@Alice ⏰ vitamins"
    [row] = store.pending_reminders("G==")
    assert (row["id"], row["due"], row["repeat"]) == (rid, ts(2026, 10, 31, 8, 30), DAILY)
    assert await send_due(cfg, store, signal, now=ts(2026, 10, 30, 8, 30) + 60) == 0


async def test_repeating_reminder_missed_during_an_outage_is_sent_once_late(cfg, store):
    signal = FakeSignal()
    store.add_reminder(creator="uuid-alice", chat="G==", due=ts(2026, 10, 1, 8, 30), text="vitamins", repeat=DAILY)
    now = ts(2026, 10, 30, 12, 0)  # down for four weeks
    assert await send_due(cfg, store, signal, now=now) == 1
    assert await send_due(cfg, store, signal, now=now + 30) == 0
    assert [m[1] for m in signal.sent] == ["@Alice ⏰ (late) vitamins"]
    assert store.pending_reminders("G==")[0]["due"] == ts(2026, 10, 31, 8, 30)


async def test_repeating_reminder_keeps_local_time_in_the_configured_zone(store):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from fakes import make_cfg

    berlin = ZoneInfo("Europe/Berlin")
    cfg = make_cfg(timezone="Europe/Berlin")
    due = int(datetime(2027, 3, 27, 9, 0, tzinfo=berlin).timestamp())
    store.add_reminder(creator="uuid-alice", chat="uuid-alice", due=due, text="x", repeat=DAILY)
    await send_due(cfg, store, FakeSignal(), now=due + 5)
    nxt = datetime.fromtimestamp(store.pending_reminders("uuid-alice")[0]["due"], berlin)
    assert (nxt.day, nxt.hour, nxt.minute) == (28, 9, 0)  # the DST night is 23 hours long


async def test_repeating_reminder_retries_then_resets_attempts(cfg, store):
    class Flaky(FakeSignal):
        fail = True

        async def send(self, *a, **kw):
            if self.fail:
                raise RuntimeError("down")
            return await super().send(*a, **kw)

    signal = Flaky()
    due = ts(2026, 10, 30, 8, 30)
    store.add_reminder(creator="uuid-alice", chat="G==", due=due, text="x", repeat=DAILY)
    assert await send_due(cfg, store, signal, now=due + 1) == 0
    assert store.pending_reminders("G==")[0]["attempts"] == 1
    assert store.pending_reminders("G==")[0]["due"] == due  # same occurrence is retried
    signal.fail = False
    assert await send_due(cfg, store, signal, now=due + 31) == 1
    row = store.pending_reminders("G==")[0]
    assert (row["due"], row["attempts"]) == (ts(2026, 10, 31, 8, 30), 0)


async def test_repeating_reminder_that_keeps_failing_is_given_up_like_a_one_off(cfg, store):
    from sigbot.scheduler import GIVE_UP_AFTER, MAX_ATTEMPTS

    class Broken(FakeSignal):
        async def send(self, *a, **kw):
            raise RuntimeError("400")

    store.add_reminder(creator="uuid-alice", chat="uuid-alice", due=1, text="x", repeat=DAILY)
    for _ in range(MAX_ATTEMPTS):
        await send_due(cfg, store, Broken(), now=2)
    await send_due(cfg, store, Broken(), now=2 + GIVE_UP_AFTER)
    assert store.pending_reminders("uuid-alice") == []


async def test_repeating_reminder_with_a_broken_rule_is_not_resent_every_tick(cfg, store):
    signal = FakeSignal()
    store.add_reminder(creator="uuid-alice", chat="uuid-alice", due=1, text="x", repeat={"freq": "hourly"})
    assert await send_due(cfg, store, signal, now=2) == 1
    assert await send_due(cfg, store, signal, now=40) == 0
    assert len(signal.sent) == 1


async def test_reminder_in_a_second_served_group_is_sent_there(cfg, store):
    from sigbot.signal_client import group_recipient

    cfg.group_ids = ["G==", "B=="]
    signal = FakeSignal()
    store.add_reminder(creator="uuid-alice", chat="B==", due=1, text="book club tonight", is_group=True)
    assert await send_due(cfg, store, signal, now=2) == 1
    recipient, text, _, mentions = signal.sent[0]
    assert recipient == group_recipient("B==") and text == "@Alice ⏰ book club tonight"


# --- tasks: the instruction is carried out and the answer posted (sigbot.tasks) ---

def runner(*results):
    """Stands in for Tasks.result: hands out the scripted results in turn (None = the run failed).
    Plain strings are implicit posts; pass Outcome objects for skip/finish/cant."""
    from sigbot.tasks import Outcome
    left = [Outcome("post", r) if isinstance(r, str) else r for r in results]

    async def result(r):
        result.asked.append(r["id"])
        return left.pop(0)

    result.asked = []
    return result


async def test_task_posts_its_answer_not_its_text(cfg, store):
    signal = FakeSignal()
    store.add_reminder(creator="uuid-alice", chat="G==", due=1000, text="search the headlines", task=True, is_group=True)
    assert await send_due(cfg, store, signal, now=1010, tasks=runner("• Big news")) == 1
    assert signal.sent == [(group_recipient("G=="), "⏰ • Big news", None, [])]  # nobody is @mentioned
    logged = store.recent("G==", 10)  # in the chat log like a reply, so people can reply to it
    assert [(m["sender"], m["text"]) for m in logged] == [("uuid-bot", "⏰ • Big news")]
    assert store.due_reminders(now=5000) == []


async def test_dm_task_goes_to_the_dm_and_is_never_late(cfg, store):
    signal = FakeSignal()
    store.add_reminder(creator="uuid-alice", chat="uuid-alice", due=1, text="look it up", task=True)
    assert await send_due(cfg, store, signal, now=1 + 3600, tasks=runner("found it")) == 1
    assert signal.sent == [("uuid-alice", "⏰ found it", None, [])]


async def test_failed_task_run_is_asked_again_next_tick(cfg, store):
    signal, tasks = FakeSignal(), runner(None, "done")
    store.add_reminder(creator="uuid-alice", chat="G==", due=1, text="look it up", task=True)
    assert await send_due(cfg, store, signal, now=2, tasks=tasks) == 0
    assert signal.sent == [] and len(store.due_reminders(now=3)) == 1
    assert await send_due(cfg, store, signal, now=32, tasks=tasks) == 1
    assert signal.sent[0][1] == "⏰ done"
    assert tasks.asked == [1, 1]


async def test_long_task_answer_is_split_and_all_logged(cfg, store):
    signal = FakeSignal()
    store.add_reminder(creator="uuid-alice", chat="G==", due=1, text="look it up", task=True)
    await send_due(cfg, store, signal, now=2, tasks=runner("a" * 1700 + "\n" + "b" * 1700))
    assert [text for _, text, _, _ in signal.sent] == ["⏰ " + "a" * 1700, "b" * 1700]
    assert len(store.recent("G==", 10)) == 2


async def test_repeating_task_moves_to_its_next_time(cfg, store):
    signal, tasks = FakeSignal(), runner("monday", "tuesday")
    due = ts(2026, 11, 16, 2, 0)
    store.add_reminder(creator="uuid-alice", chat="G==", due=due, text="headlines", task=True,
                       repeat={"freq": "daily", "interval": 1})
    assert await send_due(cfg, store, signal, now=due + 5, tasks=tasks) == 1
    assert await send_due(cfg, store, signal, now=due + 35, tasks=tasks) == 0
    assert store.pending_reminders("G==")[0]["due"] == due + 86400
    assert await send_due(cfg, store, signal, now=due + 86400 + 5, tasks=tasks) == 1
    assert [text for _, text, _, _ in signal.sent] == ["⏰ monday", "⏰ tuesday"]


async def test_plain_reminders_go_out_before_tasks(cfg, store):
    signal = FakeSignal()
    store.add_reminder(creator="uuid-alice", chat="G==", due=1, text="slow job", task=True)
    store.add_reminder(creator="uuid-alice", chat="G==", due=2, text="book table")
    assert await send_due(cfg, store, signal, now=3, tasks=runner("job done")) == 2
    assert [text for _, text, _, _ in signal.sent] == ["@Alice ⏰ book table", "⏰ job done"]


async def test_skip_posts_nothing_but_the_series_goes_on(cfg, store):
    from sigbot.tasks import Outcome
    signal = FakeSignal()
    store.add_reminder(creator="uuid-alice", chat="G==", due=1, text="only tell us if the poll is tied",
                       task=True, repeat={"freq": "daily", "interval": 1}, is_group=True)
    assert await send_due(cfg, store, signal, now=2, tasks=runner(Outcome("skip"))) == 1
    assert signal.sent == []  # silence is the success
    (r,) = store.pending_reminders("G==")
    assert r["due"] == 1 + 86400  # rescheduled, not ended


async def test_finish_posts_and_ends_a_repeating_series(cfg, store):
    from sigbot.tasks import Outcome
    signal = FakeSignal()
    store.add_reminder(creator="uuid-alice", chat="G==", due=1, text="every week until the trip, count down",
                       task=True, repeat={"freq": "weekly", "interval": 1}, is_group=True)
    assert await send_due(cfg, store, signal, now=2, tasks=runner(Outcome("finish", "the trip is today!"))) == 1
    # a series that ends says so in code under the post — the chat never takes the model's word
    assert signal.sent[-1][1].startswith("⏰ the trip is today!")
    assert '⏰ #' in signal.sent[-1][1] and "· ended · was " in signal.sent[-1][1]
    assert "count down" in signal.sent[-1][1]
    assert store.pending_reminders("G==") == []  # ended by choice, not by failure


async def test_cant_posts_the_failure_line_and_marks_the_row_failed(cfg, store):
    from sigbot.tasks import Outcome
    signal = FakeSignal()
    rid = store.add_reminder(creator="uuid-alice", chat="G==", due=1, text="close the poll",
                             task=True, repeat={"freq": "daily", "interval": 1}, is_group=True)
    out = Outcome("cant", "couldn't do this scheduled task (only the poll's maker can end it): close the poll")
    assert await send_due(cfg, store, signal, now=2, tasks=runner(out)) == 1
    assert signal.sent[-1][1].startswith("⏰ couldn't do this scheduled task (only the poll's maker can end it): close the poll")
    assert "· ended · was " in signal.sent[-1][1]  # the series' end is rendered by code too
    assert store.pending_reminders("G==") == []  # a cant ends even a repeating series: it won't get better
    row = store.db.execute("SELECT done FROM reminders WHERE id = ?", (rid,)).fetchone()
    assert row["done"] == 2  # done = 2 is failure (store.mark_done)


async def test_a_one_off_finish_gets_no_ended_line(cfg, store):
    from sigbot.tasks import Outcome
    signal = FakeSignal()
    store.add_reminder(creator="uuid-alice", chat="G==", due=1, text="count down once", task=True, is_group=True)
    assert await send_due(cfg, store, signal, now=2, tasks=runner(Outcome("finish", "done once"))) == 1
    assert signal.sent[-1][1] == "⏰ done once"  # no ended line: a one-off was always going to end


async def test_the_give_up_and_broken_rule_paths_queue_a_receipt_line(cfg, store):
    # the endings nobody is there for wait in pending_receipts for the next reply
    from sigbot.scheduler import GIVE_UP_AFTER

    class Broken(FakeSignal):
        async def send(self, *a, **kw):
            raise RuntimeError("400")

    store.add_reminder(creator="uuid-alice", chat="G==", due=1, text="water the plants", is_group=True)
    for _ in range(20):
        store.reminder_failed(1)
    await send_due(cfg, store, Broken(), now=1 + GIVE_UP_AFTER + 2)
    lines = [r["line"] for r in store.pending_receipts("G==")]
    assert any("never delivered" in line and "water the plants" in line for line in lines), lines


async def test_task_text_is_never_posted_when_nothing_runs_tasks(cfg, store):
    signal = FakeSignal()
    store.add_reminder(creator="uuid-alice", chat="G==", due=1, text="search the headlines", task=True)
    assert await send_due(cfg, store, signal, now=2) == 0
    assert signal.sent == [] and len(store.due_reminders(now=3)) == 1


async def test_task_whose_answer_cant_be_sent_stays_pending(cfg, store):
    class Broken(FakeSignal):
        async def send(self, *a, **kw):
            raise RuntimeError("down")

    tasks = runner("the answer", "the answer")  # Tasks.result keeps the answer for the resend
    rid = store.add_reminder(creator="uuid-alice", chat="G==", due=1, text="look it up", task=True)
    assert await send_due(cfg, store, Broken(), now=2, tasks=tasks) == 0
    assert store.due_reminders(now=3)[0]["attempts"] == 1
    signal = FakeSignal()
    assert await send_due(cfg, store, signal, now=32, tasks=tasks) == 1
    assert signal.sent[0][1] == "⏰ the answer" and tasks.asked == [rid, rid]


async def test_task_runner_that_raises_doesnt_stop_the_tick(cfg, store):
    async def broken(r):
        raise RuntimeError("bug")

    signal = FakeSignal()
    store.add_reminder(creator="uuid-alice", chat="G==", due=1, text="a", task=True)
    store.add_reminder(creator="uuid-alice", chat="G==", due=1, text="b", task=True)
    assert await send_due(cfg, store, signal, now=2, tasks=broken) == 0
    assert [r["attempts"] for r in store.due_reminders(now=3)] == [1, 1]


async def test_task_for_a_group_no_longer_served_is_dropped_unrun(cfg, store):
    tasks = runner("never")
    store.add_reminder(creator="uuid-alice", chat="OTHER==", due=1, text="look it up", task=True, is_group=True)
    assert await send_due(cfg, store, FakeSignal(), now=2, tasks=tasks) == 0
    assert tasks.asked == [] and store.due_reminders(now=3) == []


async def test_task_cancelled_while_it_runs_posts_nothing(cfg, store):
    signal = FakeSignal()
    rid = store.add_reminder(creator="uuid-alice", chat="G==", due=1, text="look it up", task=True)

    async def cancelled_meanwhile(r):
        store.cancel_reminder(rid, "G==")  # someone sends /cancel during the run
        return "the answer"

    assert await send_due(cfg, store, signal, now=2, tasks=cancelled_meanwhile) == 0
    assert signal.sent == [] and store.recent("G==", 10) == []


async def test_repeating_task_cancelled_while_it_runs_isnt_brought_back(cfg, store):
    signal = FakeSignal()
    rid = store.add_reminder(creator="uuid-alice", chat="G==", due=1, text="headlines", task=True, repeat=DAILY)

    async def cancelled_meanwhile(r):
        store.cancel_reminder(rid, "G==")
        return "the answer"

    assert await send_due(cfg, store, signal, now=2, tasks=cancelled_meanwhile) == 0
    assert signal.sent == [] and store.pending_reminders("G==") == []
