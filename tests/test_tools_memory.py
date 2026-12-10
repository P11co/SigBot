import json
from datetime import datetime

import pytest
from fakes import FakeSignal

from sigbot.links import NO_ACCESS, Links
from sigbot.tools import ToolContext, ToolRegistry
from sigbot.tools.memory import memory_tools

GROUP = ToolContext("G==", "uuid-alice", "Alice", datetime(2026, 10, 28), is_group=True,
                    asker_ids=("uuid-alice", "+15555550111"))
DM = ToolContext("uuid-alice", "uuid-alice", "Alice", datetime(2026, 10, 28), asker_ids=("uuid-alice", "+15555550111"))


@pytest.fixture
def signal():
    s = FakeSignal()
    s.group_list.append({"internal_id": "B==", "name": "Book Club", "members": ["+15555550111", "uuid-bot"]})
    return s


@pytest.fixture
def tools(memory, store, signal):
    memory.folder("G==", "Pals", is_group=True)
    memory.folder("uuid-alice", "Alice")
    return ToolRegistry(memory_tools(memory, Links(store, signal)))


def run(tools, name, ctx, **args):
    return tools.run(name, json.dumps(args), ctx)


def test_tool_names_and_guidance(tools):
    specs = {s["function"]["name"]: s["function"] for s in tools.specs()}
    assert set(specs) == {"memory_search", "memory_read", "memory_write"}
    desc = specs["memory_write"]["description"]
    for words in ("add", "remove", "replace", "never rewrites the whole file", "duplicates", "- ",
                  "people/<name>.md", "MEMORY.md", "events/<slug>.md"):
        assert words in desc, words
    assert "COMPLETE" not in desc and "replaces the file" not in desc
    params = specs["memory_write"]["parameters"]
    assert set(params["properties"]) == {"path", "operations"} and params["required"] == ["path", "operations"]
    item = params["properties"]["operations"]["items"]
    assert item["properties"]["op"]["enum"] == ["add", "remove", "replace"]


async def test_write_then_search_and_read(tools, memory):
    out = await run(tools, "memory_write", GROUP, path="people/sara.md",
                    operations=[{"op": "add", "text": "is vegetarian"}])
    assert "added" in out and "24/1500 chars" in out
    assert memory.resolve("G==", "people/sara.md").read_text() == "# Sara\n\n- is vegetarian\n"
    assert await run(tools, "memory_search", GROUP, query="vegetarian") == "people/sara.md:3: - is vegetarian"
    out = await run(tools, "memory_read", GROUP, path="people/sara.md", start_line=3, lines=1)
    assert "3: - is vegetarian" in out and "# Sara" not in out
    assert await run(tools, "memory_search", GROUP, query="sushi") == "no matches"


async def test_the_receipt_says_what_changed(tools):
    # counts only, never the text; headers and blank lines don't count
    await run(tools, "memory_write", GROUP, path="MEMORY.md",
              operations=[{"op": "add", "text": "the door code is 4471"}])
    assert GROUP.receipts[-1] == "💾 MEMORY.md · new · 1 line"
    await run(tools, "memory_write", GROUP, path="MEMORY.md",
              operations=[{"op": "add", "text": "pizza on fridays"}])
    assert GROUP.receipts[-1] == "💾 MEMORY.md · +1 line"
    await run(tools, "memory_write", GROUP, path="MEMORY.md",
              operations=[{"op": "remove", "text": "the door code is 4471"}])
    assert GROUP.receipts[-1] == "💾 MEMORY.md · −1 line"
    await run(tools, "memory_write", GROUP, path="MEMORY.md",
              operations=[{"op": "replace", "old": "pizza on fridays", "new": "pizza on saturdays"}])
    assert GROUP.receipts[-1] == "💾 MEMORY.md · +1 −1 lines"  # a reword counts as one of each
    await run(tools, "memory_write", GROUP, path="MEMORY.md",
              operations=[{"op": "add", "text": "pizza on saturdays"}])
    assert GROUP.receipts[-1] == "💾 MEMORY.md · no change"  # an add already stored is still honest information
    assert GROUP.memdiffs[-1] == ("MEMORY.md", 0, 0)


async def test_operations_apply_in_order(tools, memory):
    memory.write("G==", "people/sara.md", "- lives in Seoul\n- likes pizza")
    out = await run(tools, "memory_write", GROUP, path="people/sara.md", operations=[
        {"op": "replace", "old": "Lives in   Seoul", "new": "moved to Busan"},
        {"op": "remove", "text": "- likes pizza"},
        {"op": "add", "text": "hates cilantro"},
    ])
    assert "replaced" in out and "removed" in out and "added" in out
    assert memory.resolve("G==", "people/sara.md").read_text() == "# Sara\n\n- moved to Busan\n- hates cilantro\n"


async def test_a_duplicate_add_is_not_an_error_and_stores_nothing_twice(tools, memory):
    memory.write("G==", "MEMORY.md", "- Pizza  on Fridays")
    out = await run(tools, "memory_write", GROUP, path="MEMORY.md",
                    operations=[{"op": "add", "text": "pizza on fridays"}])
    assert "already stored" in out and not out.startswith("error:")
    assert memory.resolve("G==", "MEMORY.md").read_text() == "# Memory\n\n- Pizza  on Fridays\n"
    assert GROUP.receipts[-1] == "💾 MEMORY.md · no change"


async def test_a_missing_remove_or_replace_is_atomic(tools, memory):
    memory.write("G==", "MEMORY.md", "- keep me\n- likes pizza")
    before = memory.resolve("G==", "MEMORY.md").read_text()
    before_receipts = len(GROUP.receipts)
    for operations in (
        [{"op": "remove", "text": "not there"}],
        [{"op": "remove", "text": "likes pizza"}, {"op": "remove", "text": "not there"}],
        [{"op": "replace", "old": "not there", "new": "anything"}],
    ):
        out = await run(tools, "memory_write", GROUP, path="MEMORY.md", operations=operations)
        assert out.startswith("error:") and "no line" in out
    assert memory.resolve("G==", "MEMORY.md").read_text() == before
    assert len(GROUP.receipts) == before_receipts


async def test_a_failed_write_leaves_no_receipt(tools):
    before = len(GROUP.receipts)
    await run(tools, "memory_write", GROUP, path="MEMORY.md", operations=[])
    assert len(GROUP.receipts) == before


async def test_write_errors_reach_the_model_and_write_nothing(tools, memory):
    await run(tools, "memory_write", GROUP, path="MEMORY.md", operations=[{"op": "add", "text": "keep me"}])
    before = memory.resolve("G==", "MEMORY.md").read_text()
    for args in (
        {"operations": []}, {}, {"content": "- the old whole-file shape"},
        {"operations": [{"op": "add"}]},
        {"operations": [{"op": "rename", "text": "x"}]},
        {"operations": [{"op": "replace", "old": "keep me"}]},
    ):
        out = await run(tools, "memory_write", GROUP, path="MEMORY.md", **args)
        assert out.startswith("error:"), args
    added = "- " + "x" * 3000
    out = await run(tools, "memory_write", GROUP, path="MEMORY.md",
                    operations=[{"op": "add", "text": "x" * 3000}])
    expected = len(before) + len(added) + 1
    assert f"MEMORY.md would be {expected}/3000 chars" in out
    assert memory.resolve("G==", "MEMORY.md").read_text() == before


async def test_tools_only_see_the_chat_they_run_in(tools):
    await run(tools, "memory_write", DM, path="MEMORY.md", operations=[{"op": "add", "text": "job interview friday"}])
    assert await run(tools, "memory_search", GROUP, query="interview") == "no matches"
    assert (await run(tools, "memory_read", GROUP, path="MEMORY.md")).startswith("error:")
    escape = await run(tools, "memory_read", GROUP, path=f"../../dms/{'x'}/MEMORY.md")
    assert escape.startswith("error:")


async def test_bad_paths_and_days_are_errors(tools, memory):
    for path in ("/etc/passwd", "../MEMORY.md", "notes.txt", "days/2026-10-28.md", ".history/MEMORY.md"):
        out = await run(tools, "memory_write", GROUP, path=path, operations=[{"op": "add", "text": "x"}])
        assert out.startswith("error:"), path
    assert not (memory.folder("G==") / "days").exists()


def test_only_search_and_read_take_a_chat(tools):
    props = {s["function"]["name"]: s["function"]["parameters"]["properties"] for s in tools.specs()}
    assert "chat" in props["memory_search"] and "chat" in props["memory_read"]
    assert "chat" not in props["memory_write"]


@pytest.fixture
def pals_notes(memory, store):
    memory.write("G==", "MEMORY.md", "- busan trip in may")
    memory.write("uuid-alice", "MEMORY.md", "- private stuff")


async def test_linked_group_is_refused_without_a_grant(tools, pals_notes):
    assert await run(tools, "memory_search", DM, query="busan", chat="Pals") == NO_ACCESS
    assert await run(tools, "memory_read", DM, path="MEMORY.md", chat="Pals") == NO_ACCESS


async def test_linked_group_is_readable_with_grant_while_a_member(tools, store, pals_notes):
    store.add_link("uuid-alice", "G==", "Pals")
    assert await run(tools, "memory_search", DM, query="busan", chat="pals") == "MEMORY.md:3: - busan trip in may"
    out = await run(tools, "memory_read", DM, path="MEMORY.md", chat="Pals")
    assert "3: - busan trip in may" in out and "private stuff" not in out
    # without `chat` it's still the private chat's own memory
    assert await run(tools, "memory_search", DM, query="busan") == "no matches"


async def test_linked_read_is_refused_once_the_asker_left_the_group(tools, store, signal, pals_notes):
    store.add_link("uuid-alice", "G==", "Pals")
    signal.group_list[0]["members"] = ["uuid-bob", "uuid-bot"]  # Alice left after linking
    assert await run(tools, "memory_search", DM, query="busan", chat="Pals") == NO_ACCESS
    assert await run(tools, "memory_read", DM, path="MEMORY.md", chat="Pals") == NO_ACCESS


async def test_linked_read_is_refused_when_signal_is_unreachable(tools, store, signal, pals_notes):
    store.add_link("uuid-alice", "G==", "Pals")

    async def broken():
        raise RuntimeError("signal-api down at http://secret")

    signal.groups = broken
    assert await run(tools, "memory_search", DM, query="busan", chat="Pals") == NO_ACCESS


async def test_chat_argument_is_refused_in_a_group(tools, store, memory, pals_notes):
    store.add_link("uuid-alice", "G==", "Pals")  # Alice's private grant doesn't carry over into a group
    memory.folder("B==", "Book Club", is_group=True)
    memory.write("B==", "MEMORY.md", "- reading dune")
    store.add_link("uuid-alice", "B==", "Book Club")
    store.add_link("G==", "B==", "Book Club")  # even a grant keyed by the group chat itself
    assert await run(tools, "memory_search", GROUP, query="dune", chat="Book Club") == NO_ACCESS
    assert await run(tools, "memory_read", GROUP, path="MEMORY.md", chat="Pals") == NO_ACCESS


async def test_memory_write_never_touches_another_chat(tools, store, memory, pals_notes):
    store.add_link("uuid-alice", "G==", "Pals")
    before = memory.resolve("G==", "MEMORY.md").read_text(), memory.resolve("uuid-alice", "MEMORY.md").read_text()
    for ctx in (DM, GROUP):
        out = await run(tools, "memory_write", ctx, path="MEMORY.md", operations=[{"op": "add", "text": "hacked"}], chat="Pals")
        assert out == NO_ACCESS
    after = memory.resolve("G==", "MEMORY.md").read_text(), memory.resolve("uuid-alice", "MEMORY.md").read_text()
    assert after == before


async def test_linked_read_of_a_group_without_notes_creates_nothing(tools, store, memory):
    store.add_link("uuid-alice", "B==", "Book Club")  # Alice is a member by number; no folder yet
    dirs = sorted(p for p in memory.root.rglob("*"))
    assert await run(tools, "memory_search", DM, query="dune", chat="book club") == "no notes saved for Book Club yet"
    assert await run(tools, "memory_read", DM, path="MEMORY.md", chat="Book Club") == "no notes saved for Book Club yet"
    assert store.chat_folder("B==") is None
    assert sorted(p for p in memory.root.rglob("*")) == dirs


async def test_linked_group_keeps_working_after_a_rename(tools, store, signal, pals_notes):
    store.add_link("uuid-alice", "G==", "Pals")
    signal.group_list[0]["name"] = "Pals 2.0"
    for name in ("Pals", "pals 2.0"):
        assert await run(tools, "memory_search", DM, query="busan", chat=name) == "MEMORY.md:3: - busan trip in may"


async def test_failed_tool_logs_no_details_at_warning(tools, caplog):
    import logging

    caplog.set_level(logging.INFO)
    await run(tools, "memory_write", GROUP, path="days/2026-10-28.md", operations=[{"op": "add", "text": "secret medical thing"}])
    assert "memory_write" in caplog.text and "secret medical thing" not in caplog.text


# --- receipts for writes nobody was there for ---

def rows(*specs):
    return [{"id": i + 1, "line": line, "created": created} for i, (line, created) in enumerate(specs)]


def test_render_pending_merges_per_file():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from sigbot.tools.memory import render_pending
    now = datetime(2026, 12, 3, 12, 0, tzinfo=ZoneInfo("Asia/Seoul"))
    ts = int(now.timestamp()) - 3600
    out = render_pending(rows(("mem:people/alice.md +1 −0", ts), ("mem:people/alice.md +1 −0", ts),
                              ("mem:MEMORY.md +1 −1", ts)), now)
    assert out == "💾 overnight · people/alice.md +2 · MEMORY.md +1 −1"
    five = [(f"mem:people/p{i}.md +1 −0", ts) for i in range(5)]
    out = render_pending(rows(*five), now)
    assert out == "💾 overnight · 5 files · +5 −0 lines"  # more than four collapses to totals
    old_ts = int((now.timestamp())) - 3 * 86400
    out = render_pending(rows(("mem:MEMORY.md +1 −0", old_ts)), now)
    assert out.startswith("💾 since Mon 30 Nov"), out  # older than a day says since when
    out = render_pending(rows(("mem:MEMORY.md compacted 12 4", ts)), now)
    assert out == "💾 overnight · MEMORY.md compacted 12 → 4"
    out = render_pending(rows(("mem:MEMORY.md compacted 12 7", ts), ("mem:MEMORY.md compacted 7 4", ts)), now)
    assert out == "💾 overnight · MEMORY.md compacted 12 → 4"  # repeated passes collapse to the overall change
    out = render_pending(rows(("⏰ #42 · never delivered · was \"x\" (Fri 5 Dec, 09:00)", ts),
                              ("mem:MEMORY.md +1 −0", ts)), now)
    lines = out.splitlines()
    assert lines[0].startswith("💾 overnight") and lines[1].startswith("⏰ #42 · never delivered")
