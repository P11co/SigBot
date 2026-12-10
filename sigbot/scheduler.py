from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import datetime
from zoneinfo import ZoneInfo

from sigbot.bot import post
from sigbot.config import Config
from sigbot.formatting import to_signal
from sigbot.models import utf16_len
from sigbot.recurrence import next_occurrence
from sigbot.signal_client import SignalClient, group_recipient
from sigbot.store import Store
from sigbot.tools.reminders import receipt

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sigbot.tasks import Outcome

log = logging.getLogger(__name__)

LATE_AFTER = 120  # seconds
# A reminder that still can't be sent after this many tries and this long past due is given up.
MAX_ATTEMPTS = 20
GIVE_UP_AFTER = 24 * 3600  # seconds

# What to do for a due task (its outcome), or None to ask again next tick: sigbot.tasks.Tasks.result
TaskRunner = Callable[[dict], Awaitable["Outcome | None"]]


async def send_due(
    cfg: Config, store: Store, signal: SignalClient, now: float, tasks: TaskRunner | None = None
) -> int:
    sent = 0
    # Plain reminders first: a task takes a while to run and shouldn't hold them up.
    for r in sorted(store.due_reminders(now), key=lambda r: r["task"]):
        if store.chat_state(r["chat"])["state"] in ("removed", "erasing"):
            continue  # removal freezes work in place — nothing fires, nothing is marked done
        failed = False
        late = "(late) " if now - r["due"] > LATE_AFTER else ""
        body = f"⏰ {late}{to_signal(r['text'])}"  # after the @mention, so its offsets stay right
        is_group = bool(r["is_group"]) or cfg.serves(r["chat"])
        if is_group and not cfg.serves(r["chat"]):
            log.warning("reminder #%s is for a group the bot no longer serves; dropping it", r["id"])
            store.mark_done(r["id"], failed=True)
            continue
        if r["task"] and tasks is None:  # its text is an instruction: never post that as the reminder
            log.warning("reminder #%s is a task and nothing here runs tasks; leaving it", r["id"])
            continue
        if is_group:
            # A creator who has since left the group is not @mentioned into it —
            # their name still renders in the text, but nothing reaches them.
            known = cfg.group_members.get(r["chat"]) or []
            departed = bool(known) and r["creator"] not in known
            mention = f"@{cfg.members.get(r['creator'], 'someone')}"
            recipient, text = group_recipient(r["chat"]), f"{mention} {body}"
            mentions = [] if departed else [(0, utf16_len(mention), r["creator"])]
        else:
            recipient, text, mentions = r["chat"], body, []
        end_series = False
        try:
            if r["task"]:
                outcome = await tasks(r)
                if outcome is None:  # the run failed; it's tried again next tick
                    continue
                if not store.reminder_pending(r["id"], r["due"]):  # a run takes minutes
                    log.info("task #%s was cancelled while it ran; its answer isn't posted", r["id"])
                    continue
                # Posted like a reply (split, and logged so people can reply to it), with nobody @mentioned.
                # finish ends a repeating series by choice; cant ends it because the job can't be done
                end_series = outcome.kind in ("finish", "cant")
                failed = outcome.kind == "cant"
                # a series that ends says so in code, like creation and cancellation do;
                # a one-off was always going to end here, so only repeats get the line
                ended = ""
                if end_series and r["repeat"]:
                    ended = "\n\n" + receipt(r, datetime.fromtimestamp(now, ZoneInfo(cfg.timezone)), state="ended")
                if outcome.kind != "skip":  # skip: the run decided there is nothing to post this time
                    await post(signal, store, cfg, recipient, r["chat"], f"⏰ {outcome.text}{ended}")
                else:
                    log.info("task #%s skipped this time", r["id"])
            else:
                await signal.send(recipient, text, mentions=mentions)
        except Exception:
            attempts = store.reminder_failed(r["id"])
            if attempts >= MAX_ATTEMPTS and now - r["due"] > GIVE_UP_AFTER:
                log.error("reminder #%s failed %d times; giving up", r["id"], attempts)
                store.mark_done(r["id"], failed=True)
                line = receipt(r, datetime.fromtimestamp(now, ZoneInfo(cfg.timezone)), state="never delivered")
                store.add_pending_receipt(r["chat"], line, int(now))
            elif attempts == 1:
                log.exception("reminder #%s failed; will retry", r["id"])
            else:
                log.debug("reminder #%s failed again (attempt %d)", r["id"], attempts)
            continue
        sent += 1
        if not r["repeat"] or end_series:
            store.mark_done(r["id"], failed=failed)
            continue
        # Next occurrence after now: a series missed while the bot was down is sent once (late), not in a burst.
        tz = ZoneInfo(cfg.timezone)
        try:
            nxt = next_occurrence(datetime.fromtimestamp(r["due"], tz), r["repeat"], after=datetime.fromtimestamp(now, tz))
        except Exception:
            log.exception("reminder #%s has a broken repeat rule; ending the series", r["id"])
            store.mark_done(r["id"])
            line = receipt(r, datetime.fromtimestamp(now, ZoneInfo(cfg.timezone)), state="ended")
            store.add_pending_receipt(r["chat"], line, int(now))
            continue
        store.reschedule(r["id"], int(nxt.timestamp()))
    return sent


async def run_scheduler(
    cfg: Config, store: Store, signal: SignalClient, tasks: TaskRunner | None = None, interval: float = 30
) -> None:
    while True:
        try:
            await send_due(cfg, store, signal, time.time(), tasks)
        except Exception:
            log.exception("scheduler tick failed")
        await asyncio.sleep(interval)
