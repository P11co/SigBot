from __future__ import annotations

import asyncio
import json
import contextlib
import logging
import math
import time
from collections.abc import Awaitable, Callable
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
import openai

from sigbot.brain import Activity, EmptyReply, StreamSilence, current_activity
from sigbot.config import Config
from sigbot.console import ConsoleError, resolve_identity
from sigbot.formatting import to_signal
from sigbot.links import Links
from sigbot.model_choice import (chat_models, choice, ignores_photos, offered, text_only_pick, think_model,
                                 thinker_configured)
from sigbot.models import Message
from sigbot.recurrence import MONTHS, cadence
from sigbot.redo import (EXPIRED, GONE, OFFER_SECONDS, REDO_SEARCH_CAP, SEARCH_OFF, Offer, Verdict,
                         offer_text, sender_ids)
from sigbot import model_catalogue
from sigbot.checks import model_label
from sigbot.signal_client import SignalClient, SignalSendError, recipient_for
from sigbot.store import Store
from sigbot.voice import Audio, Voice, spoken_text, voice_request

log = logging.getLogger(__name__)

SIGNAL_LIMIT = 1800  # stay under Signal's ~2000 char "long message" threshold
SHOWN = 120  # characters of a reminder's text in /tasks and /cancel

# Module import happens seconds after process start; the container only ever (re)starts for a
# deploy or the watchdog, so this is the honest "when did the running version go live" answer.
STARTED = datetime.now().astimezone()

def help_text(cfg, private: bool = False) -> str:
    """The /help lines, claiming only what's enabled: no voice-note line with hearing off,
    no photo or voice-reply lines when those features are off. The /admin line shows only in
    private chat — that's the operator's surface and groups shouldn't even see it exists."""
    name = cfg.bot_name
    lines = [f"hi, I'm {name} 👋 mention me (@{name}) or reply to my message, and ask anything."]
    if cfg.vision_model != "none":
        lines.append("• send or reply to a photo — I can see it")
    lines.append(f"• send a PDF or text file with @{name} — I'll read it")
    if cfg.transcribe_models:
        lines.append("• send a voice note — I can transcribe it")
    lines.append("""• "remember …" / "forget …" — I keep notes for this chat only
• "remind us Friday 6pm to …" — reminders (one-off or repeating)
• "every morning at 8, post the top headlines" — scheduled jobs: I look it up then and post it
• the ⏰ line under my answer is the receipt: no ⏰ line means nothing was actually scheduled
• the 💾 line is the memory receipt: no 💾 line means nothing was saved — and it says how many lines changed
• send a receipt + "split this" — I'll ask who had what, then do the exact maths
• the 🧾 line is the split's receipt: no 🧾 line means the numbers were not computed by code
• "summarize today" — I can read back through the chat
• "what did I miss?" — a catch-up just for you
• "find the photo/message where …" — I'll quote it so you can jump to it""")
    if cfg.search_provider:
        lines.append("• if an answer runs out of web searches, I'll offer to redo it with up to 20 — "
                     'reply "yes" to the offer')
    if cfg.voice_models and cfg.voice_words:
        first, *others = cfg.voice_words
        also = f" (or {', '.join(others)})" if others else ""
        lines.append(f'• "@{name} {first} …"{also} — I\'ll answer with audio too')
    lines.append("""commands: /help · /version · /model (see or switch the AI models, for this chat only)
/tasks (what's scheduled here) · /cancel <id> (cancel one) · /settings (tune this chat, e.g. web searches per reply)
/usage (this month's tokens and searches, and how full my head is here)
/persona (see or shape my personality in this chat)
private chat only: /link · /link <group> · /unlink <group> · /model <group> (a group's models)""")
    if private:
        lines.append("operator: /admin settings — every deployment setting, no restart needed")
    return "\n".join(lines)

def version_label(bot_name: str, version: str) -> str:
    """"sigbot 0.1.0", or "Alfred (sigbot 0.1.0)" when the bot goes by another name."""
    if not bot_name or bot_name.lower() == "sigbot":
        return f"sigbot {version}"
    return f"{bot_name} (sigbot {version})"


def _fmt_tokens(n: int) -> str:
    """1.2k / 31k / 1.1M — token counts past a thousand round to two significant digits."""
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1000:
        return f"{n / 1000:.1f}k"
    return str(n)


def usage_text(cfg, store, chat: str) -> str:
    """The /usage answer: monthly token and search totals, plus how full this chat's rolling context
    was at its last reply. Every figure is a count — no names, no message text, nothing private."""
    tz = ZoneInfo(cfg.timezone)
    now = datetime.now(tz)
    month_start = int(datetime(now.year, now.month, 1, tzinfo=tz).timestamp())
    month_end = int(datetime(now.year + (now.month == 12), now.month % 12 + 1, 1, tzinfo=tz).timestamp())
    totals = store.monthly_usage(month_start, month_end)
    lines = [
        f"usage — {now.strftime('%B %Y')}",
        f"tokens this month: {_fmt_tokens(totals['prompt'])} in · {_fmt_tokens(totals['completion'])} out",
        f"web searches this month: {totals['searches']}",
    ]
    last = store.last_reply_usage(chat)
    if last is None:
        lines.append("this chat: no reply metered yet — ask me something first")
    else:
        windows = {}
        for entry in cfg.get("model_contexts") or []:
            name, sep, size = str(entry).partition("=")
            if sep and size.strip().isdigit():
                windows[name.strip()] = int(size.strip())
        tokens = last["prompt_tokens"] + last["completion_tokens"]
        guess = " (rough estimate)" if last["estimated"] else ""
        if window := windows.get(last["model"]):
            pct = tokens / window * 100
            lines.append(f"this chat: {_fmt_tokens(tokens)} of {_fmt_tokens(window)} tokens in context "
                         f"({pct:.0f}% full){guess}")
        else:
            lines.append(f"this chat: {_fmt_tokens(tokens)} tokens in context{guess}")
    return "\n".join(lines)


PRIVATE_ONLY = "that only works in a private chat with me"
# Same answer for "no such group" and "you're not in it", so /link never reveals other groups.
LINK_NOT_FOUND = "I can't find a group with that name that we're both in. send /link to see your groups"
UNLINK_NOT_FOUND = "you have no linked group with that name. send /link to see your groups"
SAME_NAME = "you're in more than one group with that name, rename one first"
SIGNAL_DOWN = "I can't check your groups right now, try again in a bit"
NOTHING_SCHEDULED = "nothing scheduled here"
CANCEL_USAGE = "/cancel <id> cancels a reminder or scheduled job in this chat. send /tasks to see the ids"
# Same answer for "no such id" and "it's in another chat", so /cancel never reveals other chats.
NOT_SCHEDULED = "nothing scheduled here with #{id}, send /tasks to see what is"

Responder = Callable[..., Awaitable[str]]  # (msg, chat, text, batch=...) — batch is a list of (msg, chat, text)

FREE_MODELS_PER_PAGE = 10

MODEL_USAGE = """/model shows this chat's models and the choices
/model <number> — replies and photos
/model think <number> — think_hard
/model voice <number> — voice replies
/model reset — back to the defaults (/model think reset, /model voice reset: just that one)
in a private chat: /model <group> … does the same for a group you're in"""

# Sent once (quoting the request) when a reply takes ack_seconds; picked by the tool running at that moment.
ACKS = {
    "web_search": "looking it up 🔎",
    "search_history": "scrolling back through the chat 📜",
    "catch_up": "scrolling back through the chat 📜",
    "point_to_message": "scrolling back through the chat 📜",
    "read_file": "reading the file 📄",
    "inspect_image": "looking closer at the photo 🔍",
    "transcribe": "listening to the voice note 🎧",
    "read_link": "reading the link 🔗",
    "speak": "recording a voice note 🎙️",
}
ACK_DEFAULT = "on it, give me a sec ⏳"
# Added to the reply when a chat's /model pick can't see the photos it was sent.
UNSEEN_PHOTOS = "(I can't see photos: this chat uses {model}, which takes text only. switch with /model)"


def ack_text(tool: str | None) -> str:
    return ACKS.get(tool or "", ACK_DEFAULT)


def failure_reply(e: BaseException) -> str:
    """What the chat sees when a reply fails: that it failed and why, without raw error text."""
    return f"request failed: {failure_reason(e)}"


def failure_reason(e: BaseException) -> str:
    if isinstance(e, EmptyReply):
        reason = "the model sent back an empty answer"
    elif isinstance(e, StreamSilence):
        reason = "the AI service stopped answering mid-reply"
    elif isinstance(e, openai.APITimeoutError):
        reason = "the AI service took too long to answer"
    elif isinstance(e, openai.APIConnectionError):
        reason = "couldn't reach the AI service"
    elif isinstance(e, openai.RateLimitError):
        reason = "the AI service is rate-limiting us (429), try again in a minute"
    elif isinstance(e, openai.AuthenticationError):
        reason = "the AI service rejected the API key (401)"
    elif isinstance(e, openai.APIStatusError) and e.status_code == 402:
        reason = "out of AI credits (402)"
    elif isinstance(e, SignalSendError):
        reason = f"Signal refused the message ({e.status_code})"
    elif isinstance(e, openai.APIStatusError):
        reason = f"the AI service returned an error ({e.status_code})"
    else:
        reason = f"internal error ({type(e).__name__})"
    return reason


def command_of(text: str, bot_name: str) -> str:
    """The message with a leading @mention of the bot removed, whitespace-normalized and
    lowercased, e.g. "help"."""
    return " ".join(raw_command(text, bot_name).split()).lower()


# Every slash verb answered from pure code (the instant lane), besides /help and /version. The console's
# command menu (sigbot/tui/commands.py) lists exactly these; a test keeps the two equal.
COMMAND_VERBS = ("/link", "/unlink", "/model", "/settings", "/admin", "/persona", "/tasks", "/cancel",
                 "/privacy", "/usage")


def is_command(text: str, bot_name: str) -> bool:
    """True when handle() would answer this from pure code — no model call. The router uses it to
    keep commands on the instant lane: they never queue behind a generation and never cost money."""
    command = command_of(text, bot_name)
    if command in ("help", "/help", "version", "/version"):
        return True
    verb = command.partition(" ")[0]
    return verb in COMMAND_VERBS


def raw_command(text: str, bot_name: str) -> str:
    """The command with the mention removed but everything else verbatim — /settings, /admin
    and /persona payloads (persona text especially) keep their case AND their newlines."""
    words = text.split(None, 1)
    if words and words[0].lower() == f"@{bot_name}".lower():
        return words[1] if len(words) > 1 else ""
    return text


def scheduled_item(r: dict, now: datetime) -> tuple[str, str, str]:
    """A pending reminder as /tasks and /cancel word it: its kind, when it goes out (in `now`'s timezone,
    with the year only when it isn't this one) and its text on one line, cut to SHOWN characters."""
    due = datetime.fromtimestamp(r["due"], now.tzinfo)
    day = f"{due:%a} {due.day} {MONTHS[due.month - 1]}" + f" {due.year}" * (due.year != now.year)
    when = f"{day}, {due:%H:%M}"
    if r["repeat"]:
        # a cadence alone hides the first run — "every weekday, 08:00" created Saturday doesn't say
        # Monday, and a skipped day is invisible. Every non-daily repeat shows the next date.
        nxt = f" (next {day})" if r["repeat"].get("freq") != "daily" or r["repeat"].get("interval", 1) > 1 else ""
        when = f"{cadence(r['repeat'], due)}, {due:%H:%M}{nxt}"
    text = " ".join(r["text"].split())
    return "task" if r["task"] else "reminder", when, text if len(text) <= SHOWN else text[:SHOWN].rstrip() + "…"


def split_reply(text: str, limit: int = SIGNAL_LIMIT) -> list[str]:
    text = text.strip() or "🤷"
    parts = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = text.rfind(" ", 0, limit)
        if cut <= 0:
            cut = limit
        parts.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    parts.append(text)
    return parts


async def post(
    signal: SignalClient, store: Store, cfg: Config, recipient: str, chat: str, text: str, *,
    quote: Message | None = None, attachment: Audio | None = None,
) -> int | None:
    """Send text as styled Signal messages (the first part carries the quote and attachment);
    the log keeps it as written. Returns the first stored bot timestamp."""
    first_ts = None
    for i, part in enumerate(split_reply(text)):
        files = [(attachment.content_type, attachment.filename, attachment.data)] if attachment and i == 0 else []
        part_quote = quote if i == 0 else None
        try:
            ts = await signal.send(recipient, to_signal(part), quote=part_quote, attachments=files)
        except SignalSendError:
            if part_quote is None and not files:
                raise
            log.info("retrying the send without quote/attachment")
            ts = await signal.send(recipient, to_signal(part))
        ts = ts or int(time.time() * 1000)
        if first_ts is None:
            first_ts = ts
        store.add_message(
            ts=ts,
            chat=chat,
            sender=cfg.bot_uuid,
            sender_name=cfg.bot_name,
            text=part,
            is_bot=True,
        )
    return first_ts


class Bot:
    def __init__(
        self, cfg: Config, store: Store, signal: SignalClient, responder: Responder, links: Links | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep, voice: Voice | None = None,
        now: Callable[[], datetime] | None = None, model_http=None, model_state=None, offers=None,
    ):
        self.cfg = cfg
        self.store = store
        self.signal = signal
        self.responder = responder
        self.links = links or Links(store, signal)
        self.sleep = sleep  # injectable so tests can run the keep-alive on a fake clock
        self.voice = voice  # None = voice replies off
        self._learning: set[str] = set()  # groups with lazy member discovery in flight
        self._learning_tasks: set[asyncio.Task] = set()
        self.now = now or (lambda: datetime.now(ZoneInfo(cfg.timezone)))
        self.model_http = model_http  # shared web client for the free-model catalogue; None = never refresh
        self.model_state = model_state or model_catalogue.RefreshState()  # one fetch in flight, failures back off
        self.offers = offers  # shared redo-offer state; None in tests of the pre-offer pipeline

    async def handle(self, msg: Message, chat: str, text: str, verdict: Verdict | None = None) -> None:
        if msg.group_id and msg.group_id not in self.cfg.group_names and msg.group_id not in self._learning:
            # a group just added to group_ids: learn its name and members now, not after a restart
            self._learning.add(msg.group_id)
            task = asyncio.create_task(self._learn_group(msg.group_id))
            self._learning_tasks.add(task)
            task.add_done_callback(self._learning_tasks.discard)
        recipient = recipient_for(msg, chat)
        if self.offers:
            if verdict is None:
                verdict = self.offers.classify(msg, chat, text)
            if verdict is not None:
                if verdict.kind == "refuse":
                    await self.say(recipient, chat, verdict.text, quote=msg)
                    return
                if verdict.kind == "accept":
                    # The sequential test/console path reaches generation through handle rather than
                    # respond_batch. Record the decision at the same moment it is made, as the router does.
                    self.offers.admit(chat, msg.timestamp, verdict.offer_ts or verdict.offer.offer_ts)
                elif verdict.kind == "decline":
                    self.offers.drop(chat)
                    return
        command = command_of(text, self.cfg.bot_name)
        if command in ("help", "/help"):
            await self.say(recipient, chat, help_text(self.cfg, private=msg.group_id is None), quote=msg)
            return
        if command in ("version", "/version"):
            from sigbot.version import PUBLIC_BASELINE, VERSION

            since = STARTED.strftime("%Y-%m-%d %H:%M") + (f" {STARTED.tzname()}" if STARTED.tzname() else "")
            label = f"{version_label(self.cfg.bot_name, VERSION)} — running since {since}"
            if VERSION != PUBLIC_BASELINE:
                label += f"\nPublic baseline: {PUBLIC_BASELINE}"
            await self.say(recipient, chat, label, quote=msg)
            return
        if command in ("usage", "/usage"):
            await self.say(recipient, chat, usage_text(self.cfg, self.store, chat), quote=msg)
            return
        verb, _, name = command.partition(" ")
        if verb in ("/link", "/unlink"):  # parsed here, never by the LLM: only a human can grant access
            if msg.group_id is not None:
                reply = PRIVATE_ONLY
            else:
                reply = await self.link_command(chat, (msg.sender_uuid, msg.sender_number), verb, name.strip())
            await self.say(recipient, chat, reply, quote=msg)
            return
        if verb == "/model":  # parsed here, never by the LLM; anyone in the chat may change it
            ids = (msg.sender_uuid, msg.sender_number) if msg.group_id is None else ()
            await self.say(recipient, chat, await self.model_command(chat, name.split(), ids), quote=msg)
            return
        if verb == "/privacy":  # generated from live settings — the answer can never go stale
            from sigbot.disclosure import privacy_text
            await self.say(recipient, chat, privacy_text(self.cfg, self.store, chat, msg.group_id is not None), quote=msg)
            return
        if verb in ("/settings", "/admin", "/persona"):  # parsed here, never by the LLM; validated by the registry
            raw = raw_command(text, self.cfg.bot_name)
            words = raw.split()
            if verb == "/admin" and len(words) > 1 and words[1].lower() in ("removed", "archive", "erase", "notice"):
                await self.say(recipient, chat, await self.admin_lifecycle(msg, chat, words[1].lower(), words[2] if len(words) > 2 else ""), quote=msg)
                return
            reply = self.settings_command(msg, chat, verb, raw)
            await self.say(recipient, chat, reply, quote=msg)
            return
        if verb in ("/tasks", "/cancel"):  # parsed here, never by the LLM; anyone in the chat may cancel
            reply = self.scheduled(chat) if verb == "/tasks" else self.cancel_command(chat, name.split())
            await self.say(recipient, chat, reply, quote=msg)
            return
        await self.respond_batch([(msg, chat, text)])

    async def respond_batch(self, batch: list[tuple[Message, str, str]]) -> None:
        """One generation turn over a batch of 1..N messages, all in one chat, oldest first.

        An accepted redo is peeled off and replays its original batch; every ordinary remainder is
        then answered as one normal batch. Without redo state this is exactly the generation path it
        always was."""
        if self.offers is None:
            await self._respond(batch)
            return

        verdicts = []
        for msg, chat, _text in batch:
            admitted = self.offers.take_admission(chat, msg.timestamp)
            # The router already made the yes/no decision when this message arrived. Later bot posts,
            # expiry or a replacement offer must not reinterpret the queued message: only a recorded
            # acceptance is special here, and every other queued message stays ordinary.
            verdicts.append(Verdict("accept", offer_ts=admitted) if admitted is not None else None)
        if not any(verdicts):
            await self._respond(batch)
            return

        rest = []
        actions = []
        redone: set[tuple[int, str]] = set()
        for item, verdict in zip(batch, verdicts):
            if verdict is not None:
                if verdict.kind == "accept":
                    actions.append(("redo", item, verdict))
                elif verdict.kind == "decline":
                    actions.append(("decline", item, verdict))
                elif verdict.kind == "refuse":
                    actions.append(("refuse", item, verdict))
            else:
                rest.append(item)

        for kind, item, verdict in actions:
            msg, chat, _text = item
            if kind == "redo":
                offer_ts = verdict.offer_ts if verdict.offer_ts is not None else (
                    verdict.offer.offer_ts if verdict.offer else None)
                if offer_ts is None:
                    continue
                key = (offer_ts, chat)
                if key not in redone:  # a burst of several yeses still redoes the request once
                    redone.add(key)
                    await self._redo(offer_ts, msg, chat)
            elif kind == "decline":
                self.offers.drop(chat)
            elif kind == "refuse":
                await self.say(recipient_for(msg, chat), chat, verdict.text, quote=msg)
        if rest:
            await self._respond(rest)

    async def _redo(self, offer_ts: int, accept_msg: Message, chat: str) -> None:
        """Consume an accepted offer and replay its original batch, or say exactly why it can't run."""
        recipient = recipient_for(accept_msg, chat)
        taken = self.offers.take(chat, offer_ts)
        if taken is None:
            await self.say(recipient, chat, EXPIRED, quote=accept_msg)
            return
        if not self._sources_intact(taken):
            await self.say(recipient, chat, GONE, quote=accept_msg)
            return
        reader = getattr(self.cfg, "chat_value", None)
        current = reader(chat, "max_searches_per_reply") if reader else self.cfg.max_searches_per_reply
        if current <= 0:
            await self.say(recipient, chat, SEARCH_OFF, quote=accept_msg)
            return
        await self._respond(taken.batch, search_cap=REDO_SEARCH_CAP)

    def _sources_intact(self, offer: Offer) -> bool:
        """Every source row still exists and is unedited; deletion, pruning and erasure all fail closed."""
        for ts, edit_ts in offer.sources.items():
            row = self.store.get_message(ts, offer.chat)
            if row is None or row["edit_ts"] != edit_ts:
                return False
        return True

    async def _respond(self, batch: list[tuple[Message, str, str]], search_cap: int | None = None) -> None:
        """One generation turn over a batch of 1..N messages, all in one chat, oldest first.

        A burst that arrived while the previous reply was generating is answered as ONE reply, not
        N — the batch is the unit of work. The last message is the trigger: it drives the voice
        detection, the quote, and the responder call, but the responder receives the whole batch so
        every message in it is answered. Typing and the keep-alive ack wrap the batch once."""
        msg, chat, text = batch[-1]
        if msg.group_id and msg.group_id not in self.cfg.group_names and msg.group_id not in self._learning:
            # a group just added to group_ids: learn its name and members now, not after a restart
            self._learning.add(msg.group_id)
            task = asyncio.create_task(self._learn_group(msg.group_id))
            self._learning_tasks.add(task)
            task.add_done_callback(self._learning_tasks.discard)
        recipient = recipient_for(msg, chat)
        voice_on = self.voice is not None and bool(self.cfg.voice_models)  # live read: no restart to toggle
        spoken = voice_request(text, self.cfg.bot_name, self.cfg.voice_words) if voice_on else None
        if spoken is not None:
            text = spoken  # the voice word is a command, not part of the question
        voice_answer = spoken is not None or (
            voice_on and self.cfg.voice_reply_to_voice and any(a.is_voice_note for a in msg.attachments)
        )
        await self.signal.typing(recipient, True)
        activity = Activity(voice=voice_answer, search_cap=search_cap)
        audio, note = None, ""
        error = None
        token = current_activity.set(activity)  # the Brain records the running tool in it
        keep_alive = asyncio.create_task(self.keep_alive(recipient, msg, activity))
        try:
            # batch only when there is one: a single message needs no batch rendering, and simple
            # responders (test echoes) keep their plain (msg, chat, text) shape.
            reply = await self.responder(msg, chat, text, batch=batch) if len(batch) > 1 \
                else await self.responder(msg, chat, text)
            if activity.voice and reply:
                audio, note = await self.voice_version(reply, activity, chat)
        except Exception as e:
            error = e
            log.exception("responder failed")
            reply = failure_reply(e)
        finally:
            current_activity.reset(token)
            keep_alive.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await keep_alive
            await self.signal.typing(recipient, False)
        if activity.unseen_photos:
            warning = UNSEEN_PHOTOS.format(model=activity.unseen_photos)
            note = f"{note}\n{warning}" if note else warning
        out = "\n".join(part for part in (reply, note) if part)  # an answer that was only an action keeps its note
        delivered = False
        if out:  # "" = the answer was only an action (a reaction, poll or pin)
            # receipts for writes nobody was there for ride the next reply in this chat,
            # merged per file, below the reply's own receipts — and apart from ctx.receipts,
            # so the honesty check's stored/not-stored comparison never mistakes last night's save for this reply's.
            rows = self.store.pending_receipts(chat)
            if rows and not self.cfg.chat_value(chat, "overnight_receipts"):
                # the chat opted out of MEMORY receipts: mem: rows are dropped when they would post,
                # never stockpiled. Everything else sharing the table — a reminder never delivered,
                # a series that ended — is not the journal's quiet bookkeeping and still posts.
                memory_rows = [r for r in rows if r["line"].startswith("mem:")]
                if memory_rows:
                    self.store.delete_pending_receipts([r["id"] for r in memory_rows])
                rows = [r for r in rows if not r["line"].startswith("mem:")]
            if rows:
                from sigbot.tools.memory import render_pending
                carrying = render_pending(rows, self.local_now())
                if carrying:
                    out = f"{out}\n\n{carrying}"
            delivered = await self.say(recipient, chat, out, quote=msg if len(batch) == 1 else None,
                                       attachment=audio,
                                       trigger_ts=msg.timestamp if msg.group_id is None else None)
            if rows and delivered:  # deleted only once they were actually shown: a failed send keeps them
                self.store.delete_pending_receipts([r["id"] for r in rows])
        if delivered and self.offers is not None:
            await self._post_redo_offer(batch, recipient, chat, activity, error)

    async def _post_redo_offer(
        self, batch: list[tuple[Message, str, str]], recipient: str, chat: str,
        activity: Activity, error: Exception | None,
    ) -> None:
        """Post and remember the one-shot redo offer when the turn earned one. The offer is auxiliary:
        once the answer itself was delivered, a failed offer never breaks the worker."""
        if activity.search_cap is not None:  # a redo never offers another redo
            return
        if error is not None and not isinstance(error, EmptyReply):
            return
        if not (0 < activity.search_cap_used < REDO_SEARCH_CAP):
            return
        if activity.searches_refused <= 0 or activity.side_effects:
            return
        sources = {}
        for source_msg, _chat, _text in batch:
            row = self.store.get_message(source_msg.timestamp, chat)
            if row is None or row["edit_ts"]:
                return  # conservative: a missing or already-edited source is never worth a replay offer
            sources[source_msg.timestamp] = row["edit_ts"]
        try:
            offer_ts = await post(self.signal, self.store, self.cfg, recipient, chat,
                                  offer_text(activity.search_cap_used))
        except (SignalSendError, httpx.RequestError) as e:
            log.warning("redo offer posting failed (%s)", type(e).__name__)
            return
        if offer_ts is None:
            return
        for ts, edit_ts in sources.items():
            row = self.store.get_message(ts, chat)
            if row is None or row["edit_ts"] != edit_ts:
                return  # deleted or edited while the offer itself was being sent; never retain the text
        askers = set()
        for source_msg, _chat, _text in batch:
            askers |= sender_ids(source_msg)
        self.offers.put(Offer(chat=chat, offer_ts=offer_ts, batch=list(batch), sources=sources,
                              askers=frozenset(askers), expires=self.offers.clock() + OFFER_SECONDS))
        log.info("redo offer posted (cap %d)", activity.search_cap_used)

    async def voice_version(self, reply: str, activity: Activity, chat: str) -> tuple[Audio | None, str]:
        """The answer as speech, or None and a note for the text saying why there is none."""
        assert self.voice is not None
        if not self.voice.take(datetime.now(ZoneInfo(self.cfg.timezone)).date()):
            return None, f"(no voice version: today's {self.cfg.voice_daily_cap} voice replies are used up)"
        activity.tool = "speak"
        try:
            return await self.voice.speak(spoken_text(reply), first=choice(self.cfg, self.store, chat, "voice")), ""
        except Exception as e:
            log.warning("voice reply failed (%s)", type(e).__name__)
            return None, f"(couldn't make the voice version: {failure_reason(e)})"
        finally:
            activity.tool = None

    async def keep_alive(self, recipient: str, msg: Message, activity: Activity) -> None:
        """While a reply is worked on: re-send typing every typing_refresh_seconds and, once ack_seconds
        have passed (0 = never), send one short "on it" quoting the request. The ack isn't logged, so it
        never fills the recent context. Runs until cancelled; failures are only logged."""
        refresh, ack = self.cfg.typing_refresh_seconds, self.cfg.ack_seconds
        elapsed = 0.0
        next_typing = refresh if refresh > 0 else math.inf
        ack_at = ack if ack > 0 else math.inf
        while (due := min(next_typing, ack_at)) < math.inf:
            await self.sleep(due - elapsed)
            elapsed = due
            if elapsed >= ack_at:
                ack_at = math.inf
                try:
                    await self.signal.send(recipient, to_signal(ack_text(activity.tool)), quote=msg)
                except Exception as e:
                    log.warning("couldn't send the ack (%s)", type(e).__name__)
            if elapsed >= next_typing:
                next_typing += refresh
                try:
                    await self.signal.typing(recipient, True)
                except Exception as e:
                    log.debug("typing refresh failed: %s", e)

    async def link_command(self, chat: str, ids: tuple[str | None, ...], verb: str, name: str) -> str:
        """/link lists the sender's groups, /link <name> grants this private chat read-only access to
        that group's memory, /unlink <name> removes it. Only groups the sender is in right now are
        ever named or linked."""
        if verb == "/unlink":
            return await self.unlink(chat, ids, name)
        try:
            groups = await (self.links.find(ids, name) if name else self.links.member_groups(ids))
        except Exception as e:
            log.warning("couldn't list groups for /link (%s)", type(e).__name__)
            return SIGNAL_DOWN
        if not name:
            if not groups:
                return "you're not in any group with me"
            linked = {link["group_chat"] for link in self.store.links(chat)}
            names = [f"• {g['name'] or 'unnamed group'}{' (linked)' * (g['internal_id'] in linked)}" for g in groups]
            return "\n".join(["your groups with me:", *names, "link one with /link <name> (read-only)"])
        if len(groups) != 1:
            return LINK_NOT_FOUND if not groups else SAME_NAME
        group = groups[0]
        self.store.add_link(chat, group["internal_id"], group["name"])
        log.info("private chat linked a group")
        return f"linked {group['name']} (read-only)"

    async def unlink(self, chat: str, ids: tuple[str | None, ...], name: str) -> str:
        """Matches the name the group had when linked, or its current name (live, if reachable)."""
        want = name.lower()
        grants = self.store.links(chat)
        hits = [link for link in grants if link["name"].strip().lower() == want] if want else []
        if want and not hits and grants:
            try:
                ids_now = {g["internal_id"] for g in await self.links.find(ids, name)}
            except Exception:
                ids_now = set()
            hits = [link for link in grants if link["group_chat"] in ids_now]
        if not hits:
            return UNLINK_NOT_FOUND
        for link in hits:
            self.store.remove_link(chat, link["group_chat"])
        return f"unlinked {hits[0]['name']}"

    def settings_command(self, msg: Message, chat: str, verb: str, raw: str) -> str:
        """/settings for members (chat-owned flavor in this chat), /admin for the operator
        (deployment settings, private chat only — the router already restricts those to the
        dm_allowlist). Payloads keep their case; only verbs are case-insensitive."""
        from sigbot.setting_cmds import do_get, do_reset, do_set, listing

        words = raw.split(None, 2)  # [/settings, op, "key value…"] — the tail keeps its case
        op = words[1].lower() if len(words) > 1 else ""
        tail = words[2] if len(words) > 2 else ""
        if verb == "/persona":
            key, flavor = "persona_extra", self.cfg.chat_value(chat, "persona_extra")
            if not op or op == "show":
                return (f"this chat's flavor: {flavor}" if flavor.strip()
                        else "this chat uses the baseline personality — /persona set <text> flavors it here")
            if op == "set" and tail.strip():
                return do_set(self.cfg, key, tail, chat)
            if op == "reset":
                return do_reset(self.cfg, key, chat)
            return "/persona — show this chat's flavor · /persona set <text> · /persona reset"
        if verb == "/admin":
            if msg.group_id is not None:
                return PRIVATE_ONLY
            usage = ("/admin settings — every deployment setting with its value\n"
                     "/admin settings get|set|reset <key> …\n"
                     "/admin persona show|set|reset · /admin deciders\n"
                     "/admin removed — groups and their handles · /admin notice <handle> — re-post the join notice\n"
                     "/admin archive|erase <handle> — a removed group's data\n"
                     "same as `sigbot config` where the bot runs (Docker: docker compose exec bot sigbot config …)")
            if op == "deciders":
                from sigbot.setting_cmds import deciders_listing

                return deciders_listing(self.cfg)
            if op == "persona":
                words = tail.split(None, 1)
                sub = words[0].lower() if words else ""
                payload = words[1] if len(words) > 1 else ""
                if not sub or sub == "show":
                    return f"deployment persona:\n{self.cfg.get('persona') or '(empty)'}"
                if sub == "set" and payload.strip():
                    return do_set(self.cfg, "persona", payload)
                if sub == "reset":
                    return do_reset(self.cfg, "persona")
                return "/admin persona show · /admin persona set <text> · /admin persona reset"
            if op != "settings":
                return usage
            words = tail.split(None, 1)  # [get|set|reset, "key value…"]
            op = words[0].lower() if words else ""
            tail = words[1] if len(words) > 1 else ""
            if not op:
                return listing(self.cfg)
            key, _, value = tail.partition(" ")
            if op == "get" and key:
                return do_get(self.cfg, key)
            if op == "set" and key:
                return do_set(self.cfg, key, value)
            if op == "reset" and key:
                return do_reset(self.cfg, key)
            return usage
        usage = ("/settings — what this chat can tune, with current values\n"
                 "/settings set <key> <value> · /settings reset <key>")
        if not op:
            return listing(self.cfg, chat)
        key, _, value = tail.partition(" ")
        if op == "get" and key:
            return do_get(self.cfg, key, chat)
        if op == "set" and key:
            return do_set(self.cfg, key, value, chat)
        if op == "reset" and key:
            return do_reset(self.cfg, key, chat)
        return usage

    async def admin_lifecycle(self, msg: Message, chat: str, op: str, handle: str) -> str:
        """The /admin removal-lifecycle verbs: removed lists, archive and erase act on one
        removed group, notice re-posts the join notice. Archive and erase are restricted to the
        configured operator — anyone else on the allowlist can look but not destroy."""
        import time as _time
        from sigbot import groups as gl

        if msg.group_id is not None:
            return PRIVATE_ONLY
        if op in ("archive", "erase"):
            operator = (self.cfg.get("operator") or "").strip()
            if operator and operator not in (msg.sender_uuid, msg.sender_number):
                return f"/admin {op} is restricted to the configured operator"
        if op == "removed":
            rows = [st for st in self.store.chat_states() if st["state"] != "active" or st["first_seen_at"]]
            if not rows:
                return "no group lifecycle state yet"
            lines = []
            now = int(_time.time())
            for st in rows:
                label, handle = gl.group_label(self.store, st["chat"]), gl.handle_of(st["chat"])
                if st["state"] == "removed":
                    left = gl.GRACE_SECONDS - (now - st["removed_at"])
                    lines.append(f"{label} ({handle}) — removed, erasure in {max(0, left) // 86400}d {(max(0, left) % 86400) // 3600}h")
                else:
                    lines.append(f"{label} ({handle}) — {st['state']}")
            return "group lifecycle:\n" + "\n".join(lines)
        chat_id = gl.resolve_handle(self.store, handle)
        if chat_id is None:
            return f"no group matches {handle!r} — /admin removed lists the handles"
        st = self.store.chat_state(chat_id)
        if op == "notice":
            from sigbot.disclosure import join_notice
            from sigbot.signal_client import group_recipient
            await post(self.signal, self.store, self.cfg, group_recipient(chat_id), chat_id, join_notice(self.cfg))
            self.store.mark_notice_sent(chat_id, int(_time.time()))
            return f"join notice posted in {gl.group_label(self.store, chat_id)} ({handle})"
        if st["state"] != "removed":
            return f"/admin {op} refuses: that group is {st['state']}, not removed — erasure only follows a real removal"
        now = int(_time.time())
        if op == "archive":
            archive_dir = (self.cfg.get("archive_dir") or "").strip()
            if not archive_dir:
                return "no archive directory configured — /admin settings set archive_dir <path> first"
            try:
                self.store.mark_erasing(chat_id)
                dest = gl.archive_chat(self.store, self.cfg.memory_dir, chat_id, archive_dir, now)
                self.store.mark_archived(chat_id, now)
                gl.finish_erasure(self.store, self.cfg.memory_dir, chat_id,
                                  self.cfg.get("attachments_dir") or None, "data/events")
                return f"archived to {dest} and erased — nothing live remains for that group"
            except Exception as e:
                return f"archive failed ({type(e).__name__}) — nothing was erased; the sweep keeps the countdown"
        # erase
        self.store.mark_erasing(chat_id)
        gl.finish_erasure(self.store, self.cfg.memory_dir, chat_id,
                          self.cfg.get("attachments_dir") or None, "data/events")
        return ("erased — nothing live remains for that group. Copies in any backups you keep are out of "
                "my reach until your own retention removes them.")

    async def _learn_group(self, group_id: str) -> None:
        try:
            import time as _time
            from sigbot.groups import reconcile

            await reconcile(self.cfg, self.store, self.signal, int(_time.time()))
        except Exception as e:
            log.warning("couldn't learn group %s on the fly (%s)", group_id[:6], type(e).__name__)
        finally:
            self._learning.discard(group_id)

    async def model_command(self, chat: str, args: list[str], ids: tuple[str | None, ...] = ()) -> str:
        """/model shows this chat's models and what it may pick; /model [think|voice] <number or id> picks one
        for this chat only, from the configured lists and eligible catalogue entries (ids match in any case); /model reset drops the picks.
        From a private chat (`ids`: the sender's), /model <group> … does the same to a group the sender is in;
        words that already make a command for the private chat keep meaning it. Nothing is posted in the group."""
        note = ""

        async def refresh_catalogue() -> None:
            nonlocal note
            if note or self.model_http is None:
                return
            try:
                note = await model_catalogue.refresh(self.cfg, self.model_http, self.model_state)
            except Exception:
                note = model_catalogue.UNAVAILABLE

        # a bare model id (ids carry a slash) may be a free catalogue model: refreshing first keeps it
        # a command for this chat instead of a hopeless group lookup. Everything else resolves the
        # group first, so think/voice/reset aimed at a group never wait on the catalogue.
        if len(args) == 1 and "/" in args[0]:
            await refresh_catalogue()
        group = ""  # the name of the group acted on from a private chat; "" = the chat the command was sent in
        if ids and not self.own_model_command(args):
            try:
                groups, rest = await self.groups_named(ids, args)
            except Exception as e:
                log.warning("couldn't list groups for /model (%s)", type(e).__name__)
                return SIGNAL_DOWN
            if len(groups) > 1:
                return SAME_NAME
            if groups:  # no such group, or the sender isn't in it: answered like any other mistyped /model
                chat, args, group = groups[0]["internal_id"], rest, groups[0]["name"].strip()
        where, command = (group, f"/model {group}") if group else ("this chat", "/model")
        if self._chat_model_action(args):
            await refresh_catalogue()
        page_form = len(args) == 2 and args[0] == "page" and args[1].isascii() and args[1].isdigit() \
            and len(args[1]) <= 8
        if not args or page_form:
            page = int(args[1]) if page_form else 1
            return self.model_listing(chat, where, command, page=page, note=note)
        if args[0] == "page":
            return f"usage: {command} page <number> — send {command} to see the list"
        if args == ["reset"]:
            self.store.clear_chat_models(chat)
            return f"{group} is back to the default models" if group else "back to the default models"
        kind = args[0] if args[0] in ("think", "voice") else "chat"
        if kind != "chat" and args[1:] == ["reset"]:
            self.store.clear_chat_models(chat, kind)
            what = "think_hard" if kind == "think" else "voice replies"
            return f"{what} in {group} back to the default" if group else f"{what} back to the default"
        rest = args[1:] if kind != "chat" else args
        if len(rest) != 1:
            return MODEL_USAGE
        options = offered(self.cfg, kind)
        if kind == "chat" and not options:
            return "there are no models to choose from"
        if kind == "think" and not options:
            return "there are no think_hard models to choose from"
        if kind == "voice" and not (self.voice and options):
            return "voice replies are off"
        pick = rest[0]
        if pick.isascii() and pick.isdigit():
            if len(pick) > 8:
                return f"pick a number from the list (send {command} to see it)"
            if not 1 <= int(pick) <= len(options):
                return f"pick a number from the list (send {command} to see it)"
            chosen = options[int(pick) - 1]
            if kind == "chat":
                menu_raw = self.store.read_chat_setting(chat, "_meta.model_menu")
                if menu_raw is not None:
                    try:
                        stored = json.loads(menu_raw)
                    except ValueError:
                        stored = None
                    number = int(pick)
                    if not isinstance(stored, list) or len(stored) < number or stored[number - 1] != chosen:
                        return (f"the model list changed since the last listing — send {command} "
                                "again and pick from the new list")
                elif chosen not in list(self.cfg.models):
                    return f"send {command} first, then pick a number from that list"
            pick = chosen
        elif (pick := {m.lower(): m for m in options}.get(pick.lower(), pick)) not in options:
            return f"{pick} isn't on the list, send {command} to see it"
        self.store.set_chat_model(chat, kind, pick)
        log.info("/model: a chat switched its %s model to %s%s", kind, pick, " (from a private chat)" * bool(group))
        if kind == "chat" and ignores_photos(self.cfg, pick):
            there = "there" if group else "here"
            return f"replies in {where} now use {pick}. ⚠️ it takes text only: photos sent {there} will be ignored"
        what = {"chat": "replies and photos", "think": "think_hard", "voice": "voice replies"}[kind]
        return f"{what} in {where} now use {pick}"

    @staticmethod
    def _chat_model_action(args: list[str]) -> bool:
        """Whether the words could list or pick reply models — the only /model forms that may refresh
        the free-model catalogue (reset, think and voice never do)."""
        return args != ["reset"] and (not args or args[0] not in ("think", "voice"))

    def own_model_command(self, args: list[str]) -> bool:
        """Whether /model's words already make a command for the chat they were sent in."""
        if args in ([], ["reset"]) or (args and args[0] == "page"):
            return True
        kind = args[0] if args[0] in ("think", "voice") else "chat"
        rest = args[1:] if kind != "chat" else args
        if len(rest) != 1:
            return False
        pick = rest[0].lower()
        return (pick == "reset" and kind != "chat") or (pick.isascii() and pick.isdigit()) \
            or pick in (m.lower() for m in offered(self.cfg, kind))

    async def groups_named(self, ids: tuple[str | None, ...], args: list[str]) -> tuple[list[dict], list[str]]:
        """The sender's groups (those sigbot serves) named by the longest run of /model's leading words, and
        the words after the name. Only groups the sender is in right now are ever matched."""
        groups = [g for g in await self.links.member_groups(ids) if self.cfg.serves(g["internal_id"])]
        for n in range(len(args), 0, -1):
            want = " ".join(args[:n]).lower()
            if hits := [g for g in groups if " ".join(g["name"].lower().split()) == want]:
                return hits, args[n:]
        return [], args

    def model_listing(self, chat: str, where: str = "this chat", command: str = "/model",
                      page: int = 1, note: str = "") -> str:
        model, vision = chat_models(self.cfg, self.store, chat)
        current = {"chat": model, "think": think_model(self.cfg, self.store, chat),
                   "voice": choice(self.cfg, self.store, chat, "voice") or next(iter(offered(self.cfg, "voice")), None)}
        photos = "" if vision in ("", model) else f" (photos: {'off' if vision == 'none' else vision})"
        if text_only_pick(self.cfg, self.store, chat):
            photos = " (text only: photos are ignored)"
        lines = [f"models in {where}:", f"replies: {model}{photos}"]
        if thinker_configured(self.cfg):
            lines.append(f"think_hard: {current['think'] or "the thinker's default"}")
        if self.voice:
            lines.append(f"voice: {current['voice']}")
        headings = {"chat": f"{command} <number> (replies and photos):", "think": f"{command} think <number>:",
                    "voice": f"{command} voice <number>:"}
        for kind, heading in headings.items():
            options = offered(self.cfg, kind)
            if not options and kind != "chat" or (kind == "voice" and not self.voice):
                continue
            if kind != "chat":
                lines += ["", heading, *(f"{i}. {m}{' (text only)' * ignores_photos(self.cfg, m)}"
                                         f"{' ←' * (m == current[kind])}" for i, m in enumerate(options, 1))]
                continue
            configured = list(self.cfg.models)
            dynamic = options[len(configured):]
            pages = max(1, -(-len(dynamic) // FREE_MODELS_PER_PAGE))
            if not 1 <= page <= pages:
                return f"no page {page} — the list has {pages} page(s); send {command} to see it"
            catalogue = model_catalogue.entries(self.cfg)
            rows = []
            for i, m in enumerate(configured, 1):
                entry = catalogue.get(m)  # catalogue facts label a configured row, but only on a hit
                rows.append(f"{i}. {model_label(entry) if entry else m}{' (text only)' * ignores_photos(self.cfg, m)}"
                            f"{' ←' * (m == current[kind])}")
            if rows or dynamic:
                lines += ["", heading, *rows]
            if not dynamic:
                # a fresh configured-only listing supersedes any stale menu, so old snapshots
                # can never block configured picks once discovery is off, expired or empty
                self.store.delete_chat_setting(chat, "_meta.model_menu")
            else:
                slice_ = dynamic[(page - 1) * FREE_MODELS_PER_PAGE: page * FREE_MODELS_PER_PAGE]
                first = len(configured) + (page - 1) * FREE_MODELS_PER_PAGE
                rows = []
                for offset, m in enumerate(slice_):
                    entry = catalogue.get(m)
                    rows.append(f"{first + offset + 1}. {model_label(entry) if entry else m}"
                                f"{' ←' * (m == current[kind])}")
                lines += ["", "free OpenRouter models (free text, tool calling):", *rows]
                self.store.write_chat_setting(chat, "_meta.model_menu", json.dumps(options))
                if page < pages:
                    lines.append(f"more free models: {command} page {page + 1}")
        if note:
            lines += ["", note]
        lines += ["", f"{command} reset: back to the defaults"]
        return "\n".join(lines)

    def scheduled(self, chat: str) -> str:
        """/tasks: this chat's pending reminders and tasks, with the ids /cancel takes."""
        rows = self.store.pending_reminders(chat)
        if not rows:
            return NOTHING_SCHEDULED
        now, items = self.local_now(), []
        for r in rows:
            kind, when, text = scheduled_item(r, now)
            items.append(f"**#{r['id']}** · {kind} · {when}\n{text}")
        return "\n\n".join(["scheduled in this chat:", *items, f"to cancel one: /cancel {rows[0]['id']}"])

    def cancel_command(self, chat: str, args: list[str]) -> str:
        """/cancel <id> (or #<id>) cancels one of this chat's pending reminders or tasks; for a repeating
        one that ends the series."""
        rid = args[0].removeprefix("#") if len(args) == 1 else ""
        if not (rid.isascii() and rid.isdigit()):
            return CANCEL_USAGE
        row = next((r for r in self.store.pending_reminders(chat) if r["id"] == int(rid)), None)
        if row is None or not self.store.cancel_reminder(row["id"], chat):
            return NOT_SCHEDULED.format(id=int(rid))
        log.info("/cancel: a chat cancelled #%s", row["id"])
        kind, when, text = scheduled_item(row, self.local_now())
        return f"cancelled #{row['id']} ({kind}, {when}): {text}"

    def local_now(self) -> datetime:
        return self.now().astimezone(ZoneInfo(self.cfg.timezone))

    def _trace_send_failure(self, chat: str, msg_ts: int | None, message: str) -> None:
        """Best-effort operator-console diagnostic for a generated reply Signal could not deliver."""
        if msg_ts is None:
            return
        try:
            _, _, operator_chat = resolve_identity(self.store, self.cfg)
            if chat == operator_chat:
                self.store.trace_add(chat, msg_ts, "send_failure", {"message": message})
        except Exception:
            pass

    async def say(
        self, recipient: str, chat: str, text: str, *, quote: Message | None = None, attachment: Audio | None = None,
        trigger_ts: int | None = None,
    ) -> bool:
        """True when the text itself was sent. False means the chat got a failure notice instead —
        callers carrying pending receipts must not treat that as delivery."""
        msg_ts = trigger_ts if trigger_ts is not None else quote.timestamp if quote else None
        try:
            reply_ts = await post(self.signal, self.store, self.cfg, recipient, chat, text,
                                  quote=quote, attachment=attachment)
        except SignalSendError as e:
            self._trace_send_failure(chat, msg_ts, f"the reply was generated but Signal refused it ({e.status_code})")
            notice = failure_reply(e)
            if text != notice:
                try:
                    await post(self.signal, self.store, self.cfg, recipient, chat, notice)
                except SignalSendError:
                    pass
            return False
        except httpx.RequestError:
            self._trace_send_failure(chat, msg_ts, "the Signal service could not be reached; the reply was not delivered")
            raise
        else:
            if trigger_ts is not None and reply_ts is not None:
                try:
                    if chat == resolve_identity(self.store, self.cfg)[2]:
                        self.store.trace_link_reply(chat, trigger_ts, reply_ts)
                except ConsoleError:
                    pass
                except Exception as e:
                    log.warning("console trace reply link failed (%s)", type(e).__name__)
            return True
