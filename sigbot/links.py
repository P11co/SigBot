"""/link: read-only access from a private chat to the memory of a group its owner is in.

A grant is only ever created or removed by a command a human types in a private chat (see Bot);
the LLM can't touch it. Every read through a grant also checks live with signal-api that the
person is still a member of that group, so leaving the group ends the access at once.
"""
from __future__ import annotations

import logging
from collections.abc import Iterable

from sigbot.store import Store

log = logging.getLogger(__name__)

# One answer for every refusal, so the model (and whoever prompts it) learns nothing about other chats.
NO_ACCESS = (
    "no access: another chat's memory can only be read from a private chat, for a group linked "
    "there with /link, while the person asking is still a member of it"
)


class Links:
    def __init__(self, store: Store, signal):  # signal: SignalClient or anything with async groups()
        self.store = store
        self.signal = signal

    async def member_groups(self, ids: Iterable[str | None]) -> list[dict]:
        """Groups the bot is in where one of `ids` (the person's UUID / number) is a member right now."""
        ids = {i for i in ids if i}
        return [g for g in await self.signal.groups() if g.get("internal_id") and ids & set(g["members"])]

    async def find(self, ids: Iterable[str | None], name: str) -> list[dict]:
        """The person's groups called `name` (case-insensitive)."""
        want = name.strip().lower()
        return [g for g in await self.member_groups(ids) if g["name"].strip().lower() == want]

    async def readable(self, dm_chat: str, ids: Iterable[str | None], name: str) -> dict | None:
        """{"group_chat", "name"} of the linked group `name` if this private chat holds a grant for it
        AND the person is in that group right now; else None. Matches the group's current name or
        the name it had when linked, so a renamed group stays reachable."""
        grants = {link["group_chat"]: link["name"] for link in self.store.links(dm_chat)}
        if not grants or not (want := (name or "").strip().lower()):
            return None
        try:
            groups = await self.member_groups(ids)
        except Exception as e:
            log.warning("couldn't check group membership (%s)", type(e).__name__)
            return None
        hits = [
            {"group_chat": g["internal_id"], "name": g["name"] or grants[g["internal_id"]]}
            for g in groups
            if g["internal_id"] in grants and want in (g["name"].strip().lower(), grants[g["internal_id"]].lower())
        ]
        return hits[0] if len(hits) == 1 else None
