"""Nightly per-chat journal (days/YYYY-MM-DD.md) with promotion of durable facts into memory."""
import asyncio
import logging
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from fakes import FakeLLM, make_cfg

from sigbot.journal import Journal, next_run
from sigbot.links import NO_ACCESS
from sigbot.models import Attachment

SEOUL = ZoneInfo("Asia/Seoul")
UTC = ZoneInfo("UTC")
NOW = datetime(2026, 10, 30, 10, 0, tzinfo=SEOUL)
DAY = date(2026, 10, 29)


def ms(*args, tz=SEOUL) -> int:
    return int(datetime(*args, tzinfo=tz).timestamp() * 1000)


def say(store, chat, ts, text, sender="uuid-alice", name="Alice", is_bot=False, attachments=()):
    store.add_message(ts=ts, chat=chat, sender=sender, sender_name=name, text=text, is_bot=is_bot,
                      attachments=attachments)


async def no_sleep(seconds):
    return None


def journal(cfg, store, memory, llm, now=NOW, sleep=no_sleep):
    return Journal(cfg, store, memory, llm, now=lambda: now, sleep=sleep)


@pytest.fixture
def cfg():
    return make_cfg(journal_pause_seconds=0)


@pytest.fixture
def chats(memory):
    """The group and Alice's private chat both have memory folders."""
    memory.folder("G==", "Pals", is_group=True)
    memory.folder("uuid-alice", "Alice")
    return memory


def all_text(llm) -> str:
    out = []
    for call in llm.calls:
        for m in call["messages"]:
            content = m.get("content") or ""
            out.append(content if isinstance(content, str) else " ".join(p.get("text", "") for p in content))
    return "\n".join(out)


# --- which (chat, day) pairs get a journal ---

def test_pending_picks_recent_days_with_human_messages_and_no_journal_yet(cfg, store, chats):
    say(store, "G==", ms(2026, 10, 22, 12), "eight days ago: too old")
    say(store, "G==", ms(2026, 10, 23, 12), "seven days ago")
    say(store, "G==", ms(2026, 10, 27, 12), "already journaled")
    chats.write_day("G==", date(2026, 10, 27), "# 2026-10-27\n- done")
    say(store, "G==", ms(2026, 10, 28, 12), "only the bot spoke", sender="uuid-bot", name="sigbot", is_bot=True)
    say(store, "G==", ms(2026, 10, 29, 12), "yesterday")
    say(store, "G==", ms(2026, 10, 30, 9), "today: never journaled yet")
    say(store, "uuid-alice", ms(2026, 10, 25, 12), "private chat")
    say(store, "uuid-bob", ms(2026, 10, 29, 12), "chat without a memory folder", sender="uuid-bob", name="Bob")

    pairs = journal(cfg, store, chats, FakeLLM()).pending(NOW.date())

    assert pairs == [("G==", date(2026, 10, 23)), ("uuid-alice", date(2026, 10, 25)), ("G==", DAY)]
    assert not chats.has_folder("uuid-bob") and store.chat_folder("uuid-bob") is None


def test_pending_respects_days_back(store, chats):
    cfg = make_cfg(journal_days_back=2, journal_pause_seconds=0)
    for d in (27, 28, 29):
        say(store, "G==", ms(2026, 10, d, 12), f"day {d}")
    assert journal(cfg, store, chats, FakeLLM()).pending(NOW.date()) == [("G==", date(2026, 10, 28)), ("G==", DAY)]


def test_day_boundaries_follow_the_configured_timezone(store, chats):
    say(store, "G==", ms(2026, 10, 28, 23, 30, tz=UTC), "late night UTC, morning in Seoul")  # 10-29 08:30 KST
    seoul = make_cfg(timezone="Asia/Seoul", journal_pause_seconds=0)
    utc = make_cfg(timezone="UTC", journal_pause_seconds=0)
    assert journal(seoul, store, chats, FakeLLM()).pending(NOW.date()) == [("G==", DAY)]
    assert journal(utc, store, chats, FakeLLM(), now=NOW.astimezone(UTC)).pending(date(2026, 10, 30)) == [
        ("G==", date(2026, 10, 28))
    ]


async def test_day_runs_from_local_midnight_to_midnight(cfg, store, chats):
    say(store, "G==", ms(2026, 10, 28, 23, 59), "before midnight")
    say(store, "G==", ms(2026, 10, 29, 0, 1), "just after midnight")
    say(store, "G==", ms(2026, 10, 29, 23, 59), "end of the day")
    say(store, "G==", ms(2026, 10, 30, 0, 1), "next day")
    llm = FakeLLM("- quiet day")
    await journal(cfg, store, chats, llm).write("G==", DAY)
    prompt = all_text(llm)
    assert "just after midnight" in prompt and "end of the day" in prompt
    assert "before midnight" not in prompt and "next day" not in prompt


# --- what the model sees ---

async def test_prompt_has_only_this_chats_messages_and_memory(cfg, store, chats):
    chats.write("G==", "MEMORY.md", "- group fact: busan trip in may")
    chats.write("uuid-alice", "MEMORY.md", "- private fact: alice's surprise party")
    say(store, "G==", ms(2026, 10, 29, 12), "group says hi")
    say(store, "uuid-alice", ms(2026, 10, 29, 13), "secret dm message")
    say(store, "G==", ms(2026, 10, 29, 14), "look", sender="uuid-bob", name="Bob",
        attachments=[Attachment("p1", "image/jpeg")])
    store.set_caption("p1", "a cat on a sofa")
    llm = FakeLLM("- said hi")

    assert await journal(cfg, store, chats, llm).write("G==", DAY)

    prompt = all_text(llm)
    assert "group says hi" in prompt and "group fact: busan trip in may" in prompt
    assert "[14:00] Bob: look [photo: a cat on a sofa]" in prompt
    assert "secret dm message" not in prompt and "surprise party" not in prompt
    assert '<memory chat="Pals">' in prompt
    call = llm.calls[0]
    assert call["model"] == cfg.model
    # encoding is read-only: promotion instructions and the write tool both left the journal call
    assert {t["function"]["name"] for t in call["tools"]} == {"memory_search", "memory_read"}
    assert "memory_write" not in call["messages"][0]["content"]


async def test_only_the_latest_400_messages_are_sent(cfg, store, chats):
    start = ms(2026, 10, 29, 1)
    for i in range(405):
        say(store, "G==", start + i * 60_000, f"m{i:03d}")
    llm = FakeLLM("- busy day")
    await journal(cfg, store, chats, llm).write("G==", DAY)
    prompt = all_text(llm)
    assert "m404" in prompt and "m005" in prompt
    assert not any(f"m{i:03d}" in prompt for i in range(5))


# --- what gets written ---

async def test_journal_is_written_with_a_date_header(cfg, store, chats):
    say(store, "G==", ms(2026, 10, 29, 12), "let's hike sunday")
    assert await journal(cfg, store, chats, FakeLLM("- planned a hike on Sunday")).write("G==", DAY)
    assert chats.read("G==", "days/2026-10-29.md").splitlines()[1:] == [
        "1: # 2026-10-29", "2: ", "3: - planned a hike on Sunday",
    ]


async def test_the_journal_call_cannot_write_memory_at_all(cfg, store, chats):
    # Encoding is read-only by enforcement, not just instruction: a model that tries to promote
    # during the journal call hits an unknown tool, and the day's journal is still written.
    say(store, "G==", ms(2026, 10, 29, 12), "alice is moving to busan")
    llm = FakeLLM(
        [("memory_write", {"path": "people/alice.md", "operations": [{"op": "add", "text": "moving to Busan in March"}]})],
        "- noted alice's move",
    )
    assert await journal(cfg, store, chats, llm).write("G==", DAY)
    assert llm.calls[1]["messages"][-1]["content"].startswith("error: unknown tool")
    assert not (chats.folder("G==") / "people/alice.md").exists()
    assert store.pending_receipts("G==") == []
    assert "noted alice's move" in chats.read("G==", "days/2026-10-29.md")


async def test_existing_date_header_is_not_doubled(cfg, store, chats):
    say(store, "G==", ms(2026, 10, 29, 12), "hi")
    await journal(cfg, store, chats, FakeLLM("# 2026-10-29\n\n- hi")).write("G==", DAY)
    text = (chats.folder("G==") / "days/2026-10-29.md").read_text()
    assert text == "# 2026-10-29\n\n- hi\n"


async def test_tools_never_reach_another_chat(cfg, store, chats):
    store.add_link("uuid-alice", "G==", "Pals")  # even with a /link grant the journal can't use it
    chats.write("G==", "MEMORY.md", "- group secret")
    say(store, "uuid-alice", ms(2026, 10, 29, 12), "hi bot")
    llm = FakeLLM(
        [("memory_read", {"path": "MEMORY.md", "chat": "Pals"}),
         ("memory_search", {"query": "secret", "chat": "Pals"})],
        "- said hi",
    )
    await journal(cfg, store, chats, llm).write("uuid-alice", DAY)
    results = [m["content"] for m in llm.calls[1]["messages"] if m["role"] == "tool"]
    assert results == [NO_ACCESS] * 2
    assert "group secret" not in all_text(llm)
    assert (chats.folder("uuid-alice") / "days/2026-10-29.md").read_text() == "# 2026-10-29\n\n- said hi\n"


async def test_tool_rounds_are_capped(store, chats):
    cfg = make_cfg(max_tool_rounds=1, journal_pause_seconds=0)
    say(store, "G==", ms(2026, 10, 29, 12), "hi")
    llm = FakeLLM([("memory_search", {"query": "hi"})], "- hi")
    await journal(cfg, store, chats, llm).write("G==", DAY)
    assert len(llm.calls) == 2 and llm.calls[1]["tool_choice"] == "none"


async def test_empty_reply_writes_nothing_and_is_retried_next_run(cfg, store, chats):
    say(store, "G==", ms(2026, 10, 29, 12), "hi")
    assert await journal(cfg, store, chats, FakeLLM("  \n")).run_once() == 0
    assert not (chats.folder("G==") / "days/2026-10-29.md").exists()

    j = journal(cfg, store, chats, FakeLLM("- hi", "done"))
    assert j.pending(NOW.date()) == [("G==", DAY)]
    assert await j.run_once() == 1
    assert j.pending(NOW.date()) == []


async def test_reply_that_is_only_tool_call_markup_writes_nothing(cfg, store, chats):
    say(store, "G==", ms(2026, 10, 29, 12), "hi")
    leaked = ('<dots_function_call><invoke name="memory_write"><parameter name="path">MEMORY.md</parameter>'
              '<parameter name="content">- hi</parameter></invoke></dots_function_call>\n')
    assert await journal(cfg, store, chats, FakeLLM(leaked)).run_once() == 0
    assert not (chats.folder("G==") / "days/2026-10-29.md").exists()


async def test_markup_is_stripped_from_the_journal_text(cfg, store, chats):
    say(store, "G==", ms(2026, 10, 29, 12), "hi")
    llm = FakeLLM("- said hi\n<tool_call>{\"name\": \"memory_write\"}</tool_call>")
    assert await journal(cfg, store, chats, llm).write("G==", DAY)
    assert (chats.folder("G==") / "days/2026-10-29.md").read_text() == "# 2026-10-29\n\n- said hi\n"


async def test_one_failing_day_does_not_stop_the_others(cfg, store, chats, caplog):
    class Flaky(FakeLLM):
        async def _create(self, **kwargs):
            if not self.calls:
                self.calls.append(kwargs)
                raise RuntimeError("provider said: secret group words")
            return await super()._create(**kwargs)

    say(store, "G==", ms(2026, 10, 28, 12), "secret group words")
    say(store, "G==", ms(2026, 10, 29, 12), "second day")
    pauses = []

    async def sleep(seconds):
        pauses.append(seconds)

    cfg.journal_pause_seconds = 2.5
    with caplog.at_level(logging.INFO):
        written = await journal(cfg, store, chats, Flaky("- second day", "done"), sleep=sleep).run_once()
    assert written == 1
    assert not (chats.folder("G==") / "days/2026-10-28.md").exists()
    assert (chats.folder("G==") / "days/2026-10-29.md").exists()
    assert "secret" not in caplog.text and "RuntimeError" in caplog.text
    assert pauses == [2.5]  # between the two days, not after the last


# --- memory consolidation ---

def fill_memory_file(memory, rel="MEMORY.md", target=2400, entries=12):
    path = memory.resolve("G==", rel)
    lines = [f"- fact number {i}" for i in range(entries)]
    header = "# Memory\n\n" if rel == "MEMORY.md" else f"# {path.stem.replace('-', ' ').title()}\n\n"
    pad = target - len(header + "\n".join(lines) + "\n")
    assert pad > 0
    lines[-1] += "x" * pad
    text = header + "\n".join(lines) + "\n"
    path.parent.mkdir(exist_ok=True)
    path.write_text(text)
    assert len(text) == target
    return text


def add(path, *texts):
    return ("memory_write", {"path": path, "operations": [{"op": "add", "text": t} for t in texts]})


def remove(path, *texts):
    return ("memory_write", {"path": path, "operations": [{"op": "remove", "text": t} for t in texts]})


async def test_a_written_journal_triggers_consolidation_with_the_folder_and_the_new_day(cfg, store, chats):
    chats.write("G==", "MEMORY.md", "- group fact: busan trip in may")
    say(store, "G==", ms(2026, 10, 29, 12), "alice is moving to busan")
    llm = FakeLLM("- alice said she is moving", "done")
    assert await journal(cfg, store, chats, llm).run_once() == 1

    assert len(llm.calls) == 2  # one encode call, one consolidate call
    prompt = llm.calls[1]["messages"][0]["content"]
    assert "nightly memory consolidation" in prompt and "1800" in prompt
    user = llm.calls[1]["messages"][1]["content"]
    assert "## MEMORY.md" in user and "group fact: busan trip in may" in user  # the folder in full
    assert "## days/2026-10-29.md" in user and "alice said she is moving" in user  # the fresh journal
    assert {t["function"]["name"] for t in llm.calls[1]["tools"]} == {"memory_search", "memory_read", "memory_write"}


async def test_consolidation_files_facts_with_typed_ops_and_receipts_them(cfg, store, chats):
    say(store, "G==", ms(2026, 10, 29, 12), "alice is moving to busan in march")
    llm = FakeLLM(
        "- alice is moving",
        [add("people/alice.md", "moving to Busan in March")],
        "done",
    )
    assert await journal(cfg, store, chats, llm).run_once() == 1
    assert "moving to Busan in March" in chats.read("G==", "people/alice.md")
    assert store.pending_receipts("G==")[0]["line"] == "mem:people/alice.md +1 −0"
    assert store.pending_receipts("uuid-alice") == []  # only the chat whose memory changed
    # a write nobody was there for is archived like every memory write
    assert not (chats.folder("G==") / ".history").exists()  # a new file has no prior version


async def test_size_pressure_alone_triggers_consolidation(cfg, store, chats):
    fill_memory_file(chats, target=2400)  # exactly 4/5 of MEMORY.md's 3000-char cap
    llm = FakeLLM("done")
    assert await journal(cfg, store, chats, llm).run_once() == 0  # no messages: no day was written
    assert len(llm.calls) == 1  # but consolidation still ran
    assert "fact number 11" in llm.calls[0]["messages"][1]["content"]
    assert "(over target)" in llm.calls[0]["messages"][1]["content"]


async def test_no_consolidation_below_the_pressure_threshold_or_on_a_quiet_night(cfg, store, chats):
    original = fill_memory_file(chats, target=2399)
    llm = FakeLLM("done")
    await journal(cfg, store, chats, llm).run_once()
    assert llm.calls == []
    assert (chats.folder("G==") / "MEMORY.md").read_text() == original
    assert store.pending_receipts("G==") == []


async def test_consolidation_input_shows_recent_journals_so_a_failed_night_heals(cfg, store, chats):
    fill_memory_file(chats, target=2400)
    chats.write_day("G==", date(2026, 10, 29), "# 2026-10-29\n- yesterday's entry")
    chats.write_day("G==", date(2026, 10, 28), "# 2026-10-28\n- the day before")
    chats.write_day("G==", date(2026, 10, 20), "# 2026-10-20\n- too old to ride along")
    llm = FakeLLM("done")
    await journal(cfg, store, chats, llm).consolidate("G==", [])
    user = llm.calls[0]["messages"][1]["content"]
    assert "yesterday's entry" in user and "the day before" in user
    assert "too old to ride along" not in user


async def test_writes_are_receipted_even_when_consolidation_dies_afterwards(cfg, store, chats, caplog):
    fill_memory_file(chats, target=2400)
    llm = FakeLLM(
        [add("MEMORY.md", "a durable group fact")],
        RuntimeError("provider died mid-run"),
    )
    with caplog.at_level(logging.WARNING):
        assert await journal(cfg, store, chats, llm).run_once() == 0
    assert "a durable group fact" in chats.read("G==", "MEMORY.md")  # the write really landed
    assert store.pending_receipts("G==")[0]["line"] == "mem:MEMORY.md +1 −0"  # and is not invisible
    assert "consolidation" in caplog.text and "RuntimeError" in caplog.text


async def test_still_over_pressure_after_consolidation_warns_once_per_episode(cfg, store, chats, caplog):
    original = fill_memory_file(chats, target=2400)  # exactly at pressure; the model won't shrink it
    j = journal(cfg, store, chats, FakeLLM("done", "done"))
    with caplog.at_level(logging.WARNING):
        await j.run_once()
    assert caplog.text.count("over pressure after consolidation") == 1
    row = store.consolidation_failure("G==", "MEMORY.md")
    assert row and row["failures"] == 1

    caplog.clear()
    llm2 = FakeLLM("done")  # scripted but should never be consumed: unchanged content is backed off
    j2 = journal(cfg, store, chats, llm2)
    with caplog.at_level(logging.WARNING):
        await j2.run_once()
    assert llm2.calls == []  # no size-triggered retry within the backoff window
    assert "over pressure" not in caplog.text

    # changing the file re-arms consolidation immediately
    with open(chats.resolve("G==", "MEMORY.md"), "a") as f:
        f.write("- a fresh fact that changes the hash\n")
    llm3 = FakeLLM("done")
    await journal(cfg, store, chats, llm3).run_once()
    assert len(llm3.calls) == 1
    assert chats.resolve("G==", "MEMORY.md").read_text() != original


async def test_coming_back_under_target_clears_the_failure_record(cfg, store, chats):
    fill_memory_file(chats, target=2400)
    j = journal(cfg, store, chats, FakeLLM("done"))
    await j.run_once()
    assert store.consolidation_failure("G==", "MEMORY.md") is not None

    entries = [line[2:] for line in chats.resolve("G==", "MEMORY.md").read_text().splitlines() if line.startswith("- ")]
    llm = FakeLLM([remove("MEMORY.md", *entries)], "done")
    # the file changed hands above, so consolidation is armed again; the ops shrink it under target
    await journal(cfg, store, chats, llm).consolidate("G==", [])
    text = chats.resolve("G==", "MEMORY.md").read_text()
    assert len(text) < 1800 and "fact number" not in text
    assert store.consolidation_failure("G==", "MEMORY.md") is None


async def test_force_consolidates_quiet_chats_and_even_backed_off_ones(cfg, store, chats):
    # the operator's manual trigger: nothing would consolidate on its own here — no messages,
    # no size pressure — but force means every memory-folder chat gets the pass
    llm = FakeLLM("done", "done")
    j = journal(cfg, store, chats, llm)
    assert await j.run_once() == 0
    assert llm.calls == []  # without force, a quiet night costs nothing
    await j.run_once(force_consolidate=True)
    assert len(llm.calls) == 2  # both memory-folder chats consolidated

    # and force overrides the backoff: a file that failed and is unchanged still gets retried
    fill_memory_file(chats, target=2400)
    llm2 = FakeLLM("done", "done", "done", "done")
    j2 = journal(cfg, store, chats, llm2)
    await j2.run_once()  # pressure-triggered; the model doesn't shrink; failure recorded
    before = len(llm2.calls)
    await j2.run_once()  # backed off: no new calls
    assert len(llm2.calls) == before
    await j2.run_once(force_consolidate=True)  # but the operator means it: consolidation runs
    assert len(llm2.calls) > before


async def test_growing_past_pressure_during_consolidation_is_not_a_failure(cfg, store, chats, caplog):
    # The file was under pressure when the run started, so consolidation isn't answerable for it:
    # the growth is new durable content that gets its own chance tomorrow, not a failed shrink.
    fill_memory_file(chats, target=2399)
    llm = FakeLLM(
        [add("MEMORY.md", "a brand new durable fact that pushes the file past the pressure line")],
        "done",
    )
    with caplog.at_level(logging.WARNING):
        await journal(cfg, store, chats, llm).consolidate("G==", [])
    text = chats.resolve("G==", "MEMORY.md").read_text()
    assert len(text) >= 2400  # genuinely over pressure now
    assert store.consolidation_failure("G==", "MEMORY.md") is None
    assert "over pressure" not in caplog.text
    assert "MEMORY.md" in journal(cfg, store, chats, FakeLLM()).pressure("G==")  # tomorrow gets its chance


async def test_malformed_ops_leave_the_file_untouched_and_unreceipted(cfg, store, chats):
    original = fill_memory_file(chats, target=2400)
    llm = FakeLLM(
        [("memory_write", {"path": "MEMORY.md", "operations": [
            {"op": "add", "text": "a perfectly good fact"},
            {"op": "remove", "text": "a line that does not exist"},
        ]})],
        "done",
    )
    await journal(cfg, store, chats, llm).consolidate("G==", [])
    assert "no line in MEMORY.md matches" in llm.calls[1]["messages"][-1]["content"]
    # atomic per call: the good add in the same batch is rolled back with the bad remove
    assert chats.resolve("G==", "MEMORY.md").read_text() == original
    assert store.pending_receipts("G==") == []
    assert not (chats.folder("G==") / ".history").exists()


async def test_consolidation_never_writes_other_chats_or_the_journal_files(cfg, store, chats):
    store.add_link("uuid-alice", "G==", "Pals")
    say(store, "uuid-alice", ms(2026, 10, 29, 12), "hi bot")
    llm = FakeLLM(
        "- hi",
        [("memory_write", {"path": "MEMORY.md", "operations": [{"op": "add", "text": "x"}], "chat": "Pals"}),
         ("memory_write", {"path": "days/2026-10-29.md", "operations": [{"op": "add", "text": "forged"}]})],
        "done",
    )
    await journal(cfg, store, chats, llm).run_once()
    results = [m["content"] for m in llm.calls[2]["messages"] if m["role"] == "tool"]
    assert results[0] == NO_ACCESS
    assert results[1].startswith("error:")
    assert not (chats.folder("uuid-alice") / "MEMORY.md").exists()
    assert "forged" not in chats.read("uuid-alice", "days/2026-10-29.md")


async def test_a_cluttered_memory_file_consolidates_end_to_end(cfg, store, chats):
    """A cluttered MEMORY.md: system-prompt duplicates, person facts already living in the people
    files, one-off trivia clusters and expired ephemera.
    One nightly run must file, dedupe and drop it under target — with the original in .history/."""
    memory_md = """# Memory

- sigbot: AI bot tested by this group, text-only, can chat/remember/remind
- Knowledge cutoff: April 2025; Timezone: Asia/Seoul
- Alice: birthday Oct 31, 2000; eats sushi weekly; planning a surprise for Bob
- Bob: NOT vegetarian; ran a half marathon in spring; works at a consulting firm
- Group trip to Busan: 3 people, 2 nights, $600 budget; Alice wants the dumpling place
- Oct 22: discussed fast-food menu prices in three countries, canned tuna types, sardine cooking methods
- Movie night planned via a watch-party app, trial first (Oct 25)
- Alice shared a lunch photo Oct 28
- Daily language practice ongoing since Oct 13
- Group call: Wednesdays 8pm, set Oct 27
"""
    chats.write("G==", "MEMORY.md", memory_md)
    chats.write("G==", "people/alice.md", "- birthday Oct 31, 2000\n- eats sushi weekly")
    chats.write("G==", "people/bob.md", "- NOT vegetarian\n- works at a consulting firm")
    chats.write("G==", "events/busan-trip.md", "- 3 people, 2 nights, $600 budget")
    say(store, "G==", ms(2026, 10, 29, 12), "see you at the call wednesday")

    llm = FakeLLM(
        "- the group confirmed the wednesday call",  # encode
        [add("people/alice.md", "planning a surprise for Bob")],  # move before remove: add first
        [remove("MEMORY.md",
                "sigbot: AI bot tested by this group, text-only, can chat/remember/remind",
                "Knowledge cutoff: April 2025; Timezone: Asia/Seoul",
                "Alice: birthday Oct 31, 2000; eats sushi weekly; planning a surprise for Bob",
                "Bob: NOT vegetarian; ran a half marathon in spring; works at a consulting firm",
                "Group trip to Busan: 3 people, 2 nights, $600 budget; Alice wants the dumpling place",
                "Oct 22: discussed fast-food menu prices in three countries, canned tuna types, sardine cooking methods",
                "Movie night planned via a watch-party app, trial first (Oct 25)",
                "Alice shared a lunch photo Oct 28")],
        "done",
    )
    assert await journal(cfg, store, chats, llm).run_once() == 1

    final = chats.resolve("G==", "MEMORY.md").read_text()
    assert len(final) < 1800
    # what survives in MEMORY.md is the genuinely chat-wide running activities
    assert "Daily language practice" in final and "Group call: Wednesdays" in final
    # person facts live only in their people files now — no line in two files
    assert "birthday" not in final and "NOT vegetarian" not in final and "surprise" not in final
    alice = chats.resolve("G==", "people/alice.md").read_text()
    assert "birthday Oct 31, 2000" in alice and "planning a surprise for Bob" in alice
    # trivia, expired ephemera and the system-prompt duplicates are gone everywhere in MEMORY.md
    for dropped in ("fast-food", "sardine", "watch-party", "lunch photo", "Knowledge cutoff", "sigbot: AI bot"):
        assert dropped not in final
    # the Busan trip details still exist — once, in their events file
    assert "2 nights" in chats.resolve("G==", "events/busan-trip.md").read_text()
    # every replaced version is archived, and the first archive is the pre-consolidation original
    versions = sorted((chats.folder("G==") / ".history" / "MEMORY.md").glob("*.md"))
    assert len(versions) == 1 and versions[0].read_text() == memory_md
    # receipts carry the night's writes; nothing is still over target, so no failure rows
    lines = [r["line"] for r in store.pending_receipts("G==")]
    assert "mem:MEMORY.md +0 −8" in lines and "mem:people/alice.md +1 −0" in lines
    assert store.consolidation_failure("G==", "MEMORY.md") is None


# --- schedule ---

@pytest.mark.parametrize(("now", "expected"), [
    (datetime(2026, 10, 30, 3, 59, tzinfo=SEOUL), datetime(2026, 10, 30, 4, 0, tzinfo=SEOUL)),
    (datetime(2026, 10, 30, 4, 0, tzinfo=SEOUL), datetime(2026, 10, 31, 4, 0, tzinfo=SEOUL)),
    (datetime(2026, 10, 30, 10, 0, tzinfo=SEOUL), datetime(2026, 10, 31, 4, 0, tzinfo=SEOUL)),
    (datetime(2026, 12, 31, 23, 0, tzinfo=SEOUL), datetime(2027, 1, 1, 4, 0, tzinfo=SEOUL)),
])
def test_next_run_is_the_next_04_00_local(now, expected):
    assert next_run(now, 4) == expected


async def test_loop_catches_up_at_start_then_runs_daily_and_survives_errors(cfg, store, chats):
    clock = {"t": NOW}
    runs = []

    async def sleep(seconds):
        clock["t"] += timedelta(seconds=seconds)
        if len(runs) >= 3:
            raise asyncio.CancelledError

    j = Journal(cfg, store, chats, FakeLLM(), now=lambda: clock["t"], sleep=sleep)

    async def run_once():
        runs.append(clock["t"])
        if len(runs) == 1:
            raise RuntimeError("boom")
        return 0

    j.run_once = run_once
    with pytest.raises(asyncio.CancelledError):
        await j.run()
    assert runs == [NOW, datetime(2026, 10, 31, 4, 0, tzinfo=SEOUL), datetime(2026, 11, 1, 4, 0, tzinfo=SEOUL)]


async def test_journal_uses_the_chats_model_choice(cfg, store, chats):
    cfg.models = ["group/model"]
    store.set_chat_model("G==", "chat", "group/model")
    say(store, "G==", ms(2026, 10, 29, 12), "hi")
    llm = FakeLLM("- said hi")
    await journal(cfg, store, chats, llm).write("G==", DAY)
    assert llm.calls[0]["model"] == "group/model"


async def test_empty_journal_reason_includes_tool_error_count(cfg, store, chats, caplog):
    say(store, "G==", ms(2026, 10, 29, 12), "hi")
    llm = FakeLLM(
        [("memory_write", {"path": "days/2026-10-29.md", "operations": [{"op": "add", "text": "forged"}]})],
        "  \n",
    )
    with caplog.at_level(logging.WARNING):
        assert await journal(cfg, store, chats, llm).run_once() == 0
    assert "empty reply" in caplog.text and "tool_errors 1" in caplog.text
    assert "forged" not in "\n".join(r.getMessage() for r in caplog.records if r.levelno == logging.WARNING)


async def test_journal_logs_classified_llm_status_reason(cfg, store, chats, caplog):
    import httpx
    import openai

    class Rejected(FakeLLM):
        async def _create(self, **kwargs):
            self.calls.append(kwargs)
            request = httpx.Request("POST", "https://llm.test/chat/completions")
            raise openai.APIStatusError(
                "x",
                response=httpx.Response(400, request=request),
                body={"error": {"message": "model is blocked by privacy settings"}},
            )

    say(store, "G==", ms(2026, 10, 29, 12), "hi")
    with caplog.at_level(logging.WARNING):
        assert await journal(cfg, store, chats, Rejected()).run_once() == 0
    assert "status_400 model is blocked by privacy settings" in caplog.text
    assert "hi" not in "\n".join(r.getMessage() for r in caplog.records if r.levelno == logging.WARNING)
