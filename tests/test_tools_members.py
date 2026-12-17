"""group_members: the current chat's roster as a read-only tool. All people are invented."""
import asyncio
import json
import logging
import random
from datetime import UTC, datetime

import pytest
from fakes import FakeSignal, make_cfg

from sigbot.tools import ToolContext, ToolRegistry
from sigbot.tools.members import MAX_LISTED, group_members_tool

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)


def ctx(chat="G==", is_group=True):
    return ToolContext(chat, "uuid-alice", "Alice", NOW, is_group=is_group)


async def run(tool, args=None, context=None):
    return await ToolRegistry([tool]).run("group_members", json.dumps(args or {}), context or ctx())


def membership(signal, members):
    signal.group_list = [{"internal_id": "G==", "name": "Pals", "members": members}]


async def test_live_list_normalizes_numbers_leaves_out_the_bot_and_never_leaks_ids(cfg, store):
    store.learn_identity("uuid-cleo", "+15555550112")
    signal = FakeSignal()
    membership(signal, ["uuid-alice", "uuid-bob", "+15555550112", "uuid-bot"])
    signal.profile_names = {"+15555550112": ("Cleo", "")}

    before = dict(cfg.group_members)
    out = await run(group_members_tool(cfg, store, signal))

    assert "Members of this group (3, not counting you), checked live just now:" in out
    assert [line[2:] for line in out.splitlines() if line.startswith("- ")] == ["Alice", "Bob", "Cleo"]
    assert "uuid-" not in out and "+1555" not in out
    assert cfg.group_members == before  # reconciliation remains the single writer of membership
    assert cfg.members["uuid-cleo"] == "Cleo"  # profile names may be learned, as reconcile does


async def test_unnamed_members_are_counted_never_shown(cfg, store):
    signal = FakeSignal()
    membership(signal, ["uuid-alice", "uuid-mystery", "+15555550199", "uuid-bot"])

    out = await run(group_members_tool(cfg, store, signal))

    assert "- Alice" in out
    assert "2 more members have no known name and can't be named." in out
    assert "uuid-mystery" not in out and "+15555550199" not in out


async def test_the_same_person_as_a_number_and_uuid_counts_once(cfg, store):
    store.learn_identity("uuid-cleo", "+15555550112")
    signal = FakeSignal()
    membership(signal, ["+15555550112", "uuid-cleo", "uuid-bot"])
    signal.profile_names = {"uuid-cleo": ("Cleo", "")}

    out = await run(group_members_tool(cfg, store, signal))

    assert "Members of this group (1, not counting you)" in out
    assert out.count("- Cleo") == 1


async def test_private_and_unserved_chats_are_safe_errors_with_content_free_logs(cfg, store, caplog):
    caplog.set_level(logging.WARNING)
    tool = group_members_tool(cfg, store, FakeSignal())
    private = await run(tool, context=ctx("uuid-alice", is_group=False))
    unserved = await run(tool, context=ctx("X==", is_group=True))

    assert private.startswith("error: this isn't a group chat")
    assert unserved.startswith("error: this isn't a group chat")
    warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert warnings == ["tool group_members failed (not_group)"] * 2
    assert all("uuid-" not in line and "G==" not in line and "X==" not in line for line in warnings)


class BrokenSignal(FakeSignal):
    async def groups(self):
        raise RuntimeError("signal-api exploded")


class EmptySignal(FakeSignal):
    async def groups(self):
        return []


class MissingGroupSignal(FakeSignal):
    async def groups(self):
        return [{"internal_id": "OTHER", "name": "Elsewhere", "members": ["uuid-bot", "uuid-zed"]}]


class BotMissingSignal(FakeSignal):
    async def groups(self):
        return [{"internal_id": "G==", "name": "Pals", "members": ["uuid-alice"]}]


class SlowSignal(FakeSignal):
    async def groups(self):
        await asyncio.sleep(1)
        return self.group_list


@pytest.mark.parametrize("signal_factory", [BrokenSignal, EmptySignal, MissingGroupSignal, BotMissingSignal, SlowSignal])
async def test_live_failures_fall_back_to_the_last_reconciled_list(cfg, store, monkeypatch, caplog, signal_factory):
    monkeypatch.setattr("sigbot.tools.members.LIVE_TIMEOUT", 0.01)
    caplog.set_level(logging.WARNING)
    cfg.group_members["G=="] = ["uuid-alice", "uuid-bob"]

    out = await run(group_members_tool(cfg, store, signal_factory()))

    assert "from the last membership check" in out
    assert "- Alice" in out and "- Bob" in out
    assert "uuid-" not in out
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


async def test_no_signal_reads_the_cache_but_no_cache_is_unavailable(cfg, store):
    cfg.group_members["G=="] = ["uuid-alice"]
    out = await run(group_members_tool(cfg, store, None))
    assert "from the last membership check" in out and "- Alice" in out

    cfg.group_members.clear()
    out = await run(group_members_tool(cfg, store, None))
    assert out.startswith("error: the member list can't be read right now")


async def test_no_live_data_and_no_cache_is_unavailable_instead_of_listing_everyone_known(cfg, store):
    # cfg.members always knows people from other chats; those names must never become this group's roster.
    assert cfg.members
    out = await run(group_members_tool(cfg, store, BrokenSignal()))
    assert out.startswith("error: the member list can't be read right now")
    assert "Alice" not in out and "Bob" not in out


async def test_a_member_of_another_group_is_never_listed(cfg, store):
    cfg.add_member("uuid-zed", "Zed")
    signal = FakeSignal()
    membership(signal, ["uuid-alice", "uuid-bot"])

    out = await run(group_members_tool(cfg, store, signal))

    assert "- Alice" in out and "Zed" not in out


async def test_profile_lookup_failure_still_returns_the_live_roster_shape(cfg, store):
    class NoNames(FakeSignal):
        async def group_member_names(self, internal_id):
            raise RuntimeError("contacts exploded")

    signal = NoNames()
    membership(signal, ["uuid-alice", "uuid-newcomer", "uuid-bot"])
    out = await run(group_members_tool(cfg, store, signal))

    assert "checked live just now" in out
    assert "- Alice" in out
    assert "1 more member has no known name" in out
    assert "uuid-newcomer" not in out


async def test_schema_is_pick_only_and_bad_picks_are_errors(cfg, store):
    tool = group_members_tool(cfg, store, FakeSignal())
    assert set(tool.parameters["properties"]) == {"pick"}
    schema = tool.parameters["properties"]["pick"]
    assert schema["minimum"] == 1 and schema["maximum"] == 10

    for pick in (0, 11):
        out = await run(tool, {"pick": pick})
        assert out.startswith("error: pick must be")


async def test_code_pick_is_deterministic_per_rng_and_only_uses_named_members(cfg, store):
    signal = FakeSignal()
    membership(signal, ["uuid-alice", "uuid-bob", "+15555550112", "uuid-mystery", "uuid-bot"])
    store.learn_identity("uuid-cleo", "+15555550112")
    signal.profile_names = {"+15555550112": ("Cleo", "")}

    first = await run(group_members_tool(cfg, store, signal, rng=random.Random(0)), {"pick": 2})
    second = await run(group_members_tool(cfg, store, signal, rng=random.Random(0)), {"pick": 2})

    picked_line = first.splitlines()[0]
    assert first == second
    assert picked_line.startswith("Picked at random by code from 3 named members: ")
    picked = picked_line.rsplit(": ", 1)[1].split(", ")
    assert len(picked) == 2 and len(set(picked)) == 2
    assert set(picked) <= {"Alice", "Bob", "Cleo"}
    assert "uuid-mystery" not in first


async def test_pick_clamps_to_the_named_members_and_says_so(cfg, store):
    signal = FakeSignal()
    membership(signal, ["uuid-alice", "uuid-bob", "uuid-mystery", "uuid-bot"])
    out = await run(group_members_tool(cfg, store, signal, rng=random.Random(0)), {"pick": 10})

    assert "Picked at random by code from 2 named members:" in out
    assert "only 2 named members were available" in out


async def test_pick_clamped_to_one_named_member_uses_singular_grammar(cfg, store):
    signal = FakeSignal()
    membership(signal, ["uuid-alice", "uuid-mystery", "uuid-bot"])
    out = await run(group_members_tool(cfg, store, signal, rng=random.Random(0)), {"pick": 2})
    assert "only 1 named member was available" in out


async def test_a_group_with_no_other_members_says_so_instead_of_a_dangling_colon(cfg, store):
    signal = FakeSignal()
    membership(signal, ["uuid-bot"])
    out = await run(group_members_tool(cfg, store, signal))
    assert "Members of this group (0, not counting you)" in out
    assert "no other members are currently visible" in out


async def test_pick_with_no_named_members_is_an_error(cfg, store):
    signal = FakeSignal()
    membership(signal, ["uuid-mystery", "uuid-bot"])
    out = await run(group_members_tool(cfg, store, signal), {"pick": 1})
    assert out.startswith("error: no named members")


async def test_profile_names_cannot_inject_fake_roster_or_pick_lines(cfg, store):
    signal = FakeSignal()
    membership(signal, ["uuid-eve", "uuid-bot"])
    signal.profile_names = {"uuid-eve": ("Eve\n- Mallory\nPicked at random by code\x00", "")}

    out = await run(group_members_tool(cfg, store, signal))

    assert "Eve - Mallory Picked at random by code" in out
    assert "\n- Mallory" not in out
    assert "\nPicked at random by code" not in out
    assert "\x00" not in out


async def test_long_profile_names_are_capped(cfg, store):
    signal = FakeSignal()
    membership(signal, ["uuid-eve", "uuid-bot"])
    signal.profile_names = {"uuid-eve": ("E" * 100, "")}

    out = await run(group_members_tool(cfg, store, signal))
    name = next(line[2:] for line in out.splitlines() if line.startswith("- "))
    assert len(name) == 64 and name.endswith("…")


async def test_name_cleaning_keeps_joiners_needed_by_real_names_and_emoji(cfg, store):
    signal = FakeSignal()
    membership(signal, ["uuid-eve", "uuid-bot"])
    signal.profile_names = {"uuid-eve": ("A\u200dB", "")}

    out = await run(group_members_tool(cfg, store, signal))

    assert "- A\u200dB" in out


async def test_output_is_capped_but_pick_covers_the_full_named_list(cfg, store):
    members = [f"uuid-person{i}" for i in range(MAX_LISTED + 5)] + ["uuid-bot"]
    signal = FakeSignal()
    membership(signal, members)
    signal.profile_names = {f"uuid-person{i}": (f"Person{i:03d}", "") for i in range(MAX_LISTED + 5)}

    out = await run(group_members_tool(cfg, store, signal))

    assert out.count("\n- ") == MAX_LISTED
    assert "…and 5 more named members" in out
