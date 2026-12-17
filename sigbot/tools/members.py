"""group_members: who is in this group, as names the model may safely repeat.

The list is read live from signal-api when possible — a localhost read, like the lifecycle
reconciliation — with the last reconciled roster as a labelled fallback. Ids and phone numbers stay
inside the tool: the model gets display names, unnamed members as a count, and never another chat's
roster. An optional `pick` makes the random draw in code because a model's own "random" choice is
neither fair nor independent from week to week.
"""
from __future__ import annotations

import asyncio
import logging
import random
import unicodedata

from sigbot.tools import Tool, ToolContext, ToolError

log = logging.getLogger(__name__)

LIVE_TIMEOUT = 5.0  # seconds per localhost read; the reconciled cache is better than a hung reply
MAX_LISTED = 100    # names written out; a fair pick still covers every named member
MAX_PICK = 10
MAX_NAME = 64     # rendered characters; control characters never reach the output


def _people(cfg, store, members: list[str]) -> list[tuple[str, str]]:
    """(raw id, normalized id) for non-bot members, in group order and without duplicates."""
    number_to_uuid = store.identity_map()
    out, seen = [], set()
    for raw in members or []:
        uid = number_to_uuid.get(raw, raw)
        if cfg.is_bot(raw, uid) or uid in seen:
            continue
        seen.add(uid)
        out.append((raw, uid))
    return out


def _bot_present(cfg, store, members: list[str]) -> bool:
    number_to_uuid = store.identity_map()
    return any(cfg.is_bot(raw, number_to_uuid.get(raw, raw)) for raw in members or [])


async def _live(cfg, store, signal, chat: str) -> tuple[list[str], dict] | None:
    """(raw member ids, profile names) when the live read is authoritative, else None.

    This follows reconcile's caution: an empty answer, a missing group or a member list without the
    bot is a partial signal-api state, not proof of an empty roster. Profile names are best-effort —
    current membership with some unnamed people is still more useful than a stale named list.
    """
    if signal is None:
        return None
    try:
        groups = await asyncio.wait_for(signal.groups(), LIVE_TIMEOUT)
    except Exception as e:
        log.debug("group_members live group read failed (%s)", type(e).__name__)
        return None
    group = next((g for g in groups or [] if g.get("internal_id") == chat), None)
    members = (group or {}).get("members") or []
    if not groups or group is None or not members or not _bot_present(cfg, store, members):
        log.debug("group_members live group read was not authoritative")
        return None
    try:
        profiles = await asyncio.wait_for(signal.group_member_names(chat), LIVE_TIMEOUT)
    except Exception as e:
        log.debug("group_members profile read failed (%s)", type(e).__name__)
        profiles = {}
    return members, profiles


def _safe_name(name: str) -> str:
    """A display name as one bounded output line: member-controlled profile text can't inject
    a fake roster row or a fake "picked by code" line into the tool result."""
    collapsed = " ".join(str(name).split())
    clean = "".join(ch for ch in collapsed
                    if not unicodedata.category(ch).startswith("C") or ch in "\u200c\u200d")
    return clean[:MAX_NAME - 1].rstrip() + "…" if len(clean) > MAX_NAME else clean


def _names(cfg, people: list[tuple[str, str]], profiles: dict) -> tuple[list[str], int]:
    """Display names in roster order plus the count of members whose name is unknown."""
    named, unnamed = [], 0
    for raw, uid in people:
        name = cfg.name_of(uid, raw)
        if not name:
            profile = profiles.get(raw) or profiles.get(uid) or ()
            given, last = (profile + ("", ""))[:2] if isinstance(profile, tuple) else ("", "")
            if given.strip():
                name = cfg.add_member(uid, given, last)
        if name and (display := _safe_name(name)):
            named.append(display)
        else:
            unnamed += 1
    return named, unnamed


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _render(total: int, named: list[str], unnamed: int, source: str,
            pick: int | None, rng) -> str:
    lines = []
    if pick is not None:
        if not named:
            raise ValueError("no named members are available to pick from")
        chosen = rng.sample(named, min(pick, len(named)))
        lines.append(f"Picked at random by code from {_plural(len(named), 'named member')}: {', '.join(chosen)}")
        if len(chosen) < pick:
            verb = "was" if len(chosen) == 1 else "were"
            lines.append(f"(only {_plural(len(chosen), 'named member')} {verb} available)")
    lines.append(f"Members of this group ({total}, not counting you), {source}:")
    lines += [f"- {name}" for name in named[:MAX_LISTED]]
    if hidden := len(named) - min(len(named), MAX_LISTED):
        lines.append(f"…and {_plural(hidden, 'more named member')}")
    if unnamed:
        verb = "has" if unnamed == 1 else "have"
        lines.append(f"{_plural(unnamed, 'more member')} {verb} no known name and can't be named.")
    if not total:
        lines.append("no other members are currently visible")
    return "\n".join(lines)


def group_members_tool(cfg, store, signal=None, rng=None) -> Tool:
    """The roster tool. `signal=None` leaves the reconciled cache as the only source (tests and
    wiring without a Signal client); production passes the client so the live list is tried first."""
    rng = rng or random.SystemRandom()

    async def group_members(ctx: ToolContext, args: dict) -> str:
        if not ctx.is_group or not cfg.serves(ctx.chat):
            raise ToolError("not_group", "this isn't a group chat — there's no member list here")
        pick = args.get("pick")
        if pick is not None and (not isinstance(pick, int) or isinstance(pick, bool) or not 1 <= pick <= MAX_PICK):
            raise ValueError(f"pick must be a whole number from 1 to {MAX_PICK}")

        live_failed = signal is not None
        live = await _live(cfg, store, signal, ctx.chat)
        if live is not None:
            members, profiles = live
            source = "checked live just now"
        else:
            members, profiles = list(cfg.group_members.get(ctx.chat) or []), {}
            if not members:
                raise ToolError("unavailable", "the member list can't be read right now")
            source = "from the last membership check" + (" (a live check just failed)" if live_failed else "")
        people = _people(cfg, store, members)
        named, unnamed = _names(cfg, people, profiles)
        return _render(len(people), named, unnamed, source, pick, rng)

    return Tool(
        "group_members",
        "Who is in this group chat right now (names only, not counting you). `pick`: have code choose "
        "that many different named members at random, fairly — use it for draws, raffles or 'pick someone' "
        "instead of choosing yourself.",
        {
            "type": "object",
            "properties": {
                "pick": {"type": "integer", "minimum": 1, "maximum": MAX_PICK,
                         "description": "randomly choose this many different named members"},
            },
        },
        group_members,
    )
