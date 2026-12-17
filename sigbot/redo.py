"""One-shot redo offers after a reply runs out of web searches.

The state machine is deterministic and outside the model: code posts the offer, code matches a
short yes/no answer, and code replays the original worker batch. Offers live only in process memory
for a few minutes; nothing is written to SQLite and no message text is logged.
"""
from __future__ import annotations

import time
import unicodedata
from dataclasses import dataclass
from typing import Callable

from sigbot.models import Message, Quote
from sigbot.settings import MAX_SEARCHES_CEILING

REDO_SEARCH_CAP = MAX_SEARCHES_CEILING
OFFER_SECONDS = 600
SCAN = 200  # recent rows searched for the bot's latest message when correlating a bare yes

OFFER_MARK = "Would you like to reprocess the request with a max of 20 web searches?"
EXPIRED = "That redo offer has expired or was already used. Ask me again if you still need it."
NOT_ASKER = "Only the person who asked can accept that redo offer."
GONE = "I can't redo that: the original message was deleted or edited. Ask me again if you still need it."
SEARCH_OFF = "Web search is now turned off in this chat, so I won't redo that. /settings shows the limit."

AFFIRMATIVES = {
    "yes", "y", "yeah", "yep", "yup", "sure", "ok", "okay", "please", "yes please",
    "please do", "do it", "go ahead", "go for it", "redo", "redo it", "reprocess", "👍",
    "네", "예", "응", "ㅇㅇ", "그래", "좋아",
}
DECLINES = {"no", "nope", "no thanks", "nah", "아니", "아니요", "ㄴㄴ"}
# These often mean only "I acknowledge the answer" in a DM. They count when they quote the offer,
# but a bare one is too ambiguous to spend twenty searches on.
WEAK_BARE = {"sure", "ok", "okay", "please", "👍", "응", "ㅇㅇ", "좋아"}

Batch = list[tuple[Message, str, str]]


def offer_text(cap: int) -> str:
    """The code-rendered offer. Its stable middle sentence is what stale-answer detection uses."""
    searches = "web search" if cap == 1 else "web searches"
    return (f"I hit this chat's limit of {cap} {searches} per reply, so that answer may be incomplete. "
            f"{OFFER_MARK} Reply \"yes\" to this message within 10 minutes.")


def normalize(text: str, bot_name: str) -> str:
    """The exact short answer, with mentions and terminal punctuation not mattering."""
    text = unicodedata.normalize("NFKC", text).casefold()
    mention = f"@{unicodedata.normalize('NFKC', bot_name).casefold()}"
    text = text.replace(mention, " ")
    for ch in ".!?~,":
        text = text.replace(ch, " ")
    return " ".join(text.split())


def sender_ids(msg: Message) -> set[str]:
    """Every stable id this sender may be known by."""
    return {x for x in (msg.sender_uuid, msg.sender_number, msg.sender) if x}


@dataclass
class Offer:
    chat: str
    offer_ts: int
    batch: Batch
    sources: dict[int, int]  # original message ts -> edit_ts when the offer was made
    askers: frozenset[str]
    expires: float           # monotonic seconds


@dataclass(frozen=True)
class Verdict:
    kind: str                # accept | decline | refuse
    offer: Offer | None = None
    text: str = ""           # refusal text for kind == refuse
    offer_ts: int | None = None  # the acceptance's target, also when the live offer is already gone


class Offers:
    """The live offer in each chat. Shared by the router (admission) and the bot (execution)."""

    def __init__(self, store, cfg, clock: Callable[[], float] = time.monotonic):
        self.store = store
        self.cfg = cfg
        self.clock = clock
        self._offers: dict[str, Offer] = {}
        # (chat, message ts) -> offer ts. The router's admission decision is authoritative later in
        # the worker: chat state may change while the message waits, but the answer the member gave
        # when it arrived must not turn into a different action there.
        self._admissions: dict[tuple[str, int], int] = {}

    def admit(self, chat: str, msg_ts: int, offer_ts: int) -> None:
        """Remember that this exact arriving message was admitted as an acceptance of that offer."""
        self._admissions[(chat, msg_ts)] = offer_ts

    def take_admission(self, chat: str, msg_ts: int) -> int | None:
        """Consume this message's recorded acceptance, if it had one. Kept independent of the offer's
        later fate: a yes that lost the race must still fail as a yes, not become ordinary chat."""
        return self._admissions.pop((chat, msg_ts), None)

    def forget_admission(self, chat: str, msg_ts: int) -> None:
        """Drop an admission whose message never reached the generation queue."""
        self._admissions.pop((chat, msg_ts), None)

    def put(self, offer: Offer) -> None:
        self._prune()
        self._offers[offer.chat] = offer

    def drop(self, chat: str) -> None:
        self._offers.pop(chat, None)

    def take(self, chat: str, offer_ts: int) -> Offer | None:
        """Pop the matching live offer. One successful yes consumes it, even if the redo then fails."""
        self._prune()
        offer = self._offers.get(chat)
        if offer is None or offer.offer_ts != offer_ts:
            return None
        del self._offers[chat]
        return offer

    def forget_message(self, chat: str, ts: int) -> None:
        """A deletion targets either the original ts or, for an edited message, the edit event's ts."""
        offer = self._offers.get(chat)
        if offer and (ts in offer.sources or ts in offer.sources.values()):
            self.drop(chat)

    def classify(self, msg: Message, chat: str, text: str) -> Verdict | None:
        """Whether this message is an acceptance, decline or refused acceptance of the chat's offer.

        Apart from expiry pruning this is pure: accepting never consumes the offer here. The router's
        acceptance is recorded with admit(); the worker may re-check declines and refusals, but never
        upgrades an unadmitted yes into an acceptance."""
        self._prune()
        normalized = normalize(text, self.cfg.bot_name)
        affirmative = normalized in AFFIRMATIVES
        declining = normalized in DECLINES
        if not (affirmative or declining):
            return None

        offer = self._offers.get(chat)
        if offer is not None:
            quoted = (msg.quote is not None and msg.quote.timestamp == offer.offer_ts
                      and self.cfg.is_bot(msg.quote.author_uuid, msg.quote.author_number))
            bare = msg.quote is None and self._bare_eligible(msg) and self._latest_is(chat, offer.offer_ts)
            if quoted or bare:
                if bare and affirmative and normalized in WEAK_BARE:
                    return None
                if self._is_asker(msg, offer):
                    return Verdict("accept" if affirmative else "decline", offer=offer, offer_ts=offer.offer_ts)
                return Verdict("refuse", text=NOT_ASKER) if affirmative else None

        if not affirmative:
            return None
        # A yes aimed at an offer that is no longer live must not become a model-answered ordinary
        # "yes" — otherwise the model may appear to redo something without the raised cap.
        if msg.quote is not None:
            if (self.cfg.is_bot(msg.quote.author_uuid, msg.quote.author_number)
                    and OFFER_MARK in self._quoted_text(msg.quote, chat)):
                return Verdict("refuse", text=EXPIRED)
            return None
        if self._bare_eligible(msg) and normalized not in WEAK_BARE:
            latest = self._latest_bot_row(chat)
            if latest and OFFER_MARK in latest["text"]:
                return Verdict("refuse", text=EXPIRED)
        return None

    def _prune(self) -> None:
        now = self.clock()
        for chat, offer in list(self._offers.items()):
            if offer.expires <= now or self.store.chat_state(chat)["state"] != "active":
                del self._offers[chat]

    @staticmethod
    def _is_asker(msg: Message, offer: Offer) -> bool:
        return bool(sender_ids(msg) & offer.askers)

    def _bare_eligible(self, msg: Message) -> bool:
        """Bare yes is unambiguous in a DM; in a group it needs a real mention (quotes correlate instead)."""
        return msg.group_id is None or any(self.cfg.is_bot(m.uuid, m.number) for m in msg.mentions)

    def _latest_bot_row(self, chat: str) -> dict | None:
        for row in reversed(self.store.recent(chat, SCAN)):
            if row["is_bot"]:
                return row
        return None

    def _latest_is(self, chat: str, offer_ts: int) -> bool:
        row = self._latest_bot_row(chat)
        return row is not None and row["ts"] == offer_ts

    def _quoted_text(self, quote: Quote, chat: str) -> str:
        row = self.store.get_message(quote.timestamp, chat)
        return row["text"] if row else quote.text
