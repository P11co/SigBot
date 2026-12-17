from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable

from sigbot.config import Config
from sigbot.hearing import dominant_script, wake_match
from dataclasses import replace

from sigbot.models import Deletion, Edit, Mention, Message, PollEvent, Reaction, render_mentions
from sigbot.store import Store
from sigbot.workers import Batch, ChatWorkers

log = logging.getLogger(__name__)

# (message, chat key, text with mentions rendered as @Name)
Handler = Callable[[Message, str, str], Awaitable[None]]
# (sigbot's message, sender name, reply text) -> answer it? See sigbot.reply_gate.
Gate = Callable[[str, str, str], Awaitable[bool]]


class Router:
    def __init__(
        self, cfg: Config, store: Store, handler: Handler, clock: Callable[[], float] = time.time,
        gate: Gate | None = None,
        transcriber=None,
        process_batch=None,
        poster=None,
        offers=None,
    ):
        self.cfg = cfg
        self.store = store
        self.handler = handler  # the instant lane: commands, which never queue and never cost model calls
        self.gate = gate  # None: every reply to sigbot is answered
        self.transcriber = transcriber  # hearing for group voice replies/wake words; None or off = text only
        self.clock = clock
        self._day = -1
        self._count = 0
        # Generation messages never run inline: they queue on their chat's worker, which drains
        # bursts as one batched turn. Tests that don't inject process_batch get sequential handling.
        if process_batch is None:
            async def sequential(batch: Batch) -> None:
                for msg, chat, text in batch:
                    await handler(msg, chat, text)
            process_batch = sequential
        self.workers = ChatWorkers(process_batch)
        self.poster = poster  # async (chat, text) — for the one-time timer disclosure; None in tests
        self.offers = offers  # redo-offer state shared with the generation worker; None in older tests

    def chat_for(self, msg: Message) -> str | None:
        """Chat key for allowed messages, None for anything we should ignore.

        Group messages count only from the configured group; direct messages only from
        senders on cfg.dm_allowlist. Each chat key gets its own history and memory.
        """
        if msg.group_id is not None:
            return msg.group_id if self.cfg.serves(msg.group_id) else None
        if any(i in self.cfg.dm_allowlist for i in (msg.sender_uuid, msg.sender_number) if i):
            return msg.sender
        return None

    def display_name(self, msg: Message) -> str:
        return self.cfg.name_of(msg.sender_uuid, msg.sender_number) or msg.sender_name or "someone"

    def _mention_name(self, m: Mention) -> str:
        if self.cfg.is_bot(m.uuid, m.number):
            return self.cfg.bot_name
        return self.cfg.name_of(m.uuid, m.number) or "someone"

    async def on_event(self, event) -> None:
        """Store Signal feedback events; only messages and mention-adding edits enter the reply path."""
        if isinstance(event, Message):
            await self.on_message(event)
            return
        chat = event.chat
        if event.chat in self.cfg.group_ids:
            pass
        elif event.chat not in self.cfg.group_ids:
            # Direct-message feedback uses the sender id as its chat, just like direct messages.
            # Events carry only the UUID while the allowlist may hold phone numbers, so resolve through
            # pairings learned from messages — otherwise forgetting silently breaks for number-allowlists.
            if event.chat not in self.cfg.dm_allowlist:
                number = self.store.number_for(event.chat)
                if not number or number not in self.cfg.dm_allowlist:
                    return
        if isinstance(event, Reaction):
            self.store.set_reaction(chat, event.target_ts, event.reactor, event.emoji, event.ts, event.removed)
            target = self.store.get_message(event.target_ts, chat)
            if target and target["is_bot"]:
                # Derived from the table, not memory: replacements, removals and restarts stay correct.
                counts = self.store.reaction_counts_on_bot_messages()
                summary = " ".join(f"{emoji} {count}" for emoji, count in sorted(counts.items()))
                log.info("reactions on sigbot's messages: %s", summary or "none")
            return
        if isinstance(event, Deletion):
            self.store.delete_message(chat, event.target_ts, event.author)
            if self.offers:
                self.offers.forget_message(chat, event.target_ts)
            return
        if isinstance(event, PollEvent):
            if event.kind == "create":
                self.store.add_poll(chat, event.poll_ts, event.question, event.options, author=event.actor)
                is_bot = self.cfg.is_bot(event.actor)
                sender_name = self.cfg.bot_name if is_bot else (
                    self.cfg.name_of(event.actor) or event.actor_name or "someone"
                )
                self.store.add_message(
                    ts=event.poll_ts, chat=chat, sender=event.actor, sender_name=sender_name,
                    text=f"[poll] {event.question} — {' / '.join(event.options)}", is_bot=is_bot,
                )
            elif event.kind == "vote":
                self.store.set_poll_vote(chat, event.poll_ts, event.actor, event.votes, event.ts)
            elif event.kind == "end":
                self.store.close_poll(chat, event.poll_ts, actor=event.actor)
            return
        if isinstance(event, Edit):
            old = self.store.get_message(event.target_ts, chat)
            text = render_mentions(event.message.text, event.message.mentions, self._mention_name)
            changed = self.store.apply_edit(
                chat, event.target_ts, event.author, text, event.message.attachments, event.message.previews,
                edit_ts=event.message.timestamp,
            )
            if not changed or old is None:
                return
            name = f"@{self.cfg.bot_name}".casefold()
            # Count-based: typing the name as plain text and then adding a real mention raises the
            # count, and converting plain text into a mention object is caught by the object check.
            added = text.casefold().count(name) > old["text"].casefold().count(name)
            has_mention = any(self.cfg.is_bot(m.uuid, m.number) for m in event.message.mentions)
            if has_mention and added:
                msg = replace(event.message, timestamp=event.target_ts)
                await self._admit(msg, chat, text)
            return

    async def on_message(self, msg: Message) -> None:
        if self.cfg.is_bot(msg.sender_uuid, msg.sender_number):
            return
        log.debug("from %s/%s mentions=%s", msg.sender_uuid, msg.sender_number, msg.mentions)
        chat = self.chat_for(msg)
        if chat is None:
            return
        self.store.learn_identity(msg.sender_uuid, msg.sender_number)
        if msg.sender_name and not self.cfg.name_of(msg.sender_uuid, msg.sender_number):
            log.info("new member %s", self.cfg.add_member(msg.sender, msg.sender_name))
        if msg.group_id is not None:
            self.cfg.add_group_member(chat, msg.sender)

        # Disappearing-timer awareness: the wire field is read for disclosure only — nothing is deleted.
        if msg.expires_in != self.store.chat_state(chat)["timer_seconds"]:
            self.store.set_timer_seconds(chat, msg.expires_in)
        if msg.expires_in and not self.store.chat_state(chat)["timer_notified_at"] and self.poster:
            from sigbot.disclosure import timer_notice
            try:
                await self.poster(chat, timer_notice())
                self.store.mark_timer_notified(chat, int(time.time()))
            except Exception:
                log.warning("timer disclosure posting failed for one chat; tried again on the next timed message")

        text = render_mentions(msg.text, msg.mentions, self._mention_name)
        self.store.add_message(
            ts=msg.timestamp,
            chat=chat,
            sender=msg.sender,
            sender_name=self.display_name(msg),
            text=text,
            attachments=msg.attachments,
            previews=msg.previews,
        )

        is_dm = msg.group_id is None
        mentioned = any(self.cfg.is_bot(m.uuid, m.number) for m in msg.mentions)
        voice_note = next((a for a in msg.attachments if a.is_voice_note), None)
        reply_to_bot = msg.quote is not None and self.cfg.is_bot(msg.quote.author_uuid, msg.quote.author_number)
        spoken = ""
        # Group voice notes are heard before routing only when the routing decision itself needs the
        # transcript: a reply to the bot (the gate judges it), or optional spoken wake words.
        if voice_note is not None and not is_dm and (reply_to_bot or self.cfg.voice_wake) and self.transcriber:
            # The voice note's own text is empty by definition, so the script hint must come from the
            # chat around it — otherwise the romanization guard never runs on the routing path.
            script = dominant_script(text, *(r["text"] for r in self.store.recent(chat, 10)))
            row = await self.transcriber(voice_note, script=script)
            spoken = row["text"] if row else ""
        effective = spoken if spoken and not text.strip() else text
        awake = bool(spoken and self.cfg.voice_wake and wake_match(spoken, self.cfg.voice_names))
        if self.offers and (verdict := self.offers.classify(msg, chat, effective)):
            if verdict.kind == "decline":
                self.offers.drop(chat)
                return
            if verdict.kind == "accept":
                self.offers.admit(chat, msg.timestamp, verdict.offer_ts or verdict.offer.offer_ts)
                queued = await self._admit(msg, chat, effective)  # counted and queued
                if not queued:
                    self.offers.forget_admission(chat, msg.timestamp)
            else:
                await self.handler(msg, chat, effective, verdict=verdict)  # pure code: instant and free
            return
        if not (is_dm or mentioned or awake or await self._reply_wants_answer(msg, chat, effective)):
            return
        await self._admit(msg, chat, effective)

    async def _admit(self, msg: Message, chat: str, text: str) -> bool:
        """Commands are the instant lane: pure code, no model call, so they answer immediately even
        mid-generation, never queue and never count against the daily cap. Everything else is a
        generation message: it queues on the chat's worker and is answered in-order, bursts as one
        batched turn. The daily cap is the only gate left — it is the money fuse. Returns True only
        when the message reached the queue."""
        from sigbot.bot import is_command
        if is_command(text, self.cfg.bot_name):
            await self.handler(msg, chat, text)
        elif self._under_cap(msg.timestamp, chat):
            self.workers.enqueue(msg, chat, text)
            return True
        return False

    async def _reply_wants_answer(self, msg: Message, chat: str, text: str) -> bool:
        """A group reply to one of sigbot's own messages counts as talking to it, unless the gate says
        it's only a reaction ("lol", "thanks") or meant for someone else."""
        q = msg.quote
        if q is None or not self.cfg.is_bot(q.author_uuid, q.author_number):
            return False
        if self.gate is None:
            return True
        quoted = self.store.get_message(q.timestamp, msg.group_id or msg.sender_uuid or msg.sender_number or "")
        return await self.gate(quoted["text"] if quoted else q.text, self.display_name(msg), text)

    def _trace_cap_drop(self, msg_ts: int, dropped_chat: str) -> None:
        """Tell the operator console why a generation message produced no reply; tracing never breaks routing."""
        try:
            from sigbot.console import resolve_identity
            _, _, chat = resolve_identity(self.store, self.cfg)
            if dropped_chat != chat:
                return
            self.store.trace_add(chat, msg_ts, "cap_drop", {
                "message": f"daily cap of {self.cfg.daily_cap} reached — the message was not answered"
            })
        except Exception:
            pass

    def _under_cap(self, msg_ts: int = 0, chat: str = "") -> bool:
        """The daily cap, counting only generation messages — the ones that cost model calls."""
        now = self.clock()
        day = int(now // 86400)
        if day != self._day:
            self._day, self._count = day, 0
        if self._count >= self.cfg.daily_cap:
            log.warning("daily cap of %d reached", self.cfg.daily_cap)
            self._trace_cap_drop(msg_ts, chat)
            return False
        self._count += 1
        return True
