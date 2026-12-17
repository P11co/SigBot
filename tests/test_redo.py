"""Redo offers: deterministic acceptance, one-shot execution, privacy deletion and cap override."""
import asyncio
import time
from dataclasses import replace

import pytest
from fakes import FakeLLM, FakeSignal, make_msg

from sigbot.bot import Bot, post
from sigbot.brain import Brain
from sigbot.models import Mention, Quote
from sigbot.redo import (
    EXPIRED,
    GONE,
    NOT_ASKER,
    OFFER_MARK,
    OFFER_SECONDS,
    Offer,
    Offers,
    normalize,
    offer_text,
    sender_ids,
)
from sigbot.router import Router
from sigbot.signal_client import group_recipient
from sigbot.tools import Tool, ToolRegistry

from test_brain import NOW, make_brain


def bot_mention(cfg):
    return (Mention(cfg.bot_uuid, cfg.bot_number, 0, 1),)


def make_offer(store, cfg, chat="G==", offer_ts=2, clock=None, original=None):
    original = original or make_msg(timestamp=1, text="@sigbot what happened?")
    if not store.get_message(original.timestamp, chat):
        store.add_message(ts=original.timestamp, chat=chat, sender=original.sender,
                          sender_name=original.sender_name, text="@sigbot what happened?")
    store.add_message(ts=offer_ts, chat=chat, sender=cfg.bot_uuid, sender_name=cfg.bot_name,
                      text=offer_text(2), is_bot=True)
    now = time.monotonic() if clock is None else clock
    offer = Offer(chat=chat, offer_ts=offer_ts, batch=[(original, chat, "@sigbot what happened?")],
                  sources={original.timestamp: 0}, askers=frozenset(sender_ids(original)),
                  expires=now + OFFER_SECONDS)
    return offer


def quoted_yes(cfg, offer, text="yes", **overrides):
    values = dict(timestamp=3, text=text,
                  quote=Quote(offer.offer_ts, cfg.bot_uuid, cfg.bot_number, offer_text(2)))
    values.update(overrides)
    return make_msg(**values)


def test_normalize_exact_answers(cfg):
    assert normalize("@sigbot Yes!", cfg.bot_name) == "yes"
    assert normalize("  PLEASE   do. ", cfg.bot_name) == "please do"
    assert normalize("@sigbot 네", cfg.bot_name) == "네"
    assert normalize("yes, and also compare them", cfg.bot_name) != "yes"


def test_offer_text_marks_twenty_searches_and_pluralizes():
    assert OFFER_MARK in offer_text(2)
    assert "limit of 2 web searches" in offer_text(2)
    assert "limit of 1 web search" in offer_text(1)


def test_quoted_yes_accepts_for_the_asker(cfg, store):
    clock = 0.0
    offers = Offers(store, cfg, clock=lambda: clock)
    offer = make_offer(store, cfg, clock=clock)
    offers.put(offer)
    verdict = offers.classify(quoted_yes(cfg, offer), "G==", "yes")
    assert verdict and verdict.kind == "accept" and verdict.offer is offer


def test_quoted_yes_refuses_another_member(cfg, store):
    offers = Offers(store, cfg)
    offer = make_offer(store, cfg)
    offers.put(offer)
    bob = quoted_yes(cfg, offer, sender_uuid="uuid-bob", sender_number="+15555550122", sender_name="Bob")
    verdict = offers.classify(bob, "G==", "yes")
    assert verdict and verdict.kind == "refuse" and verdict.text == NOT_ASKER


def test_quoted_no_drops_only_for_the_asker(cfg, store):
    offers = Offers(store, cfg)
    offer = make_offer(store, cfg)
    offers.put(offer)
    no = quoted_yes(cfg, offer, text="no")
    verdict = offers.classify(no, "G==", "no")
    assert verdict and verdict.kind == "decline"
    bob = quoted_yes(cfg, offer, text="no", sender_uuid="uuid-bob", sender_number="+15555550122")
    assert offers.classify(bob, "G==", "no") is None


def test_bare_yes_needs_a_group_mention_and_the_offer_to_be_latest(cfg, store):
    offers = Offers(store, cfg)
    offer = make_offer(store, cfg)
    offers.put(offer)
    bare = make_msg(timestamp=3, text="@sigbot yes", mentions=bot_mention(cfg))
    verdict = offers.classify(bare, "G==", "@sigbot yes")
    assert verdict and verdict.kind == "accept"
    unmentioned = make_msg(timestamp=4, text="yes")
    assert offers.classify(unmentioned, "G==", "yes") is None

    store.add_message(ts=5, chat="G==", sender=cfg.bot_uuid, sender_name=cfg.bot_name,
                      text="/tasks answer", is_bot=True)
    assert offers.classify(bare, "G==", "@sigbot yes") is None  # now ambiguous
    assert offers.classify(quoted_yes(cfg, offer), "G==", "yes").kind == "accept"  # quotes still correlate


def test_dm_bare_yes_accepts_while_the_offer_is_latest(cfg, store):
    chat = "uuid-alice"
    offers = Offers(store, cfg)
    offer = make_offer(store, cfg, chat=chat, original=make_msg(timestamp=1, group_id=None))
    offers.put(offer)
    yes = make_msg(timestamp=3, group_id=None, text="yes")
    verdict = offers.classify(yes, chat, "yes")
    assert verdict and verdict.kind == "accept"


def test_stale_yes_gets_expired_instead_of_a_model_answer(cfg, store):
    offers = Offers(store, cfg)
    offer = make_offer(store, cfg)
    offers.put(offer)
    assert offers.take("G==", offer.offer_ts) is not None
    verdict = offers.classify(quoted_yes(cfg, offer), "G==", "yes")
    assert verdict and verdict.kind == "refuse" and verdict.text == EXPIRED


def test_expiry_prunes_the_offer(cfg, store):
    clock = 0.0
    offers = Offers(store, cfg, clock=lambda: clock)
    offer = make_offer(store, cfg, clock=clock)
    offers.put(offer)
    clock = OFFER_SECONDS + 1
    verdict = offers.classify(quoted_yes(cfg, offer), "G==", "yes")
    assert verdict and verdict.kind == "refuse" and verdict.text == EXPIRED


def test_a_newer_offer_replaces_the_older_one(cfg, store):
    offers = Offers(store, cfg)
    first = make_offer(store, cfg, offer_ts=2)
    second = make_offer(store, cfg, offer_ts=4)
    offers.put(first)
    offers.put(second)
    assert offers.take("G==", first.offer_ts) is None
    assert offers.take("G==", second.offer_ts) is second


def test_deletion_forgets_by_original_or_edit_timestamp(cfg, store):
    offers = Offers(store, cfg)
    offer = make_offer(store, cfg)
    offer.sources[1] = 99  # an edited source: deletion may target the edit event
    offers.put(offer)
    offers.forget_message("G==", 99)
    assert offers.take("G==", offer.offer_ts) is None


def _search_tool(ran):
    async def search(ctx, args):
        ran.append(args.get("q", ""))
        return f"results for {args.get('q', '')}"
    return Tool("web_search", "search", {"type": "object", "properties": {"q": {"type": "string"}}}, search)


async def _run(router, msg):
    await router.on_message(msg)
    await router.workers.idle()


def redo_wire(cfg, store, llm, tools, gate=None):
    brain = make_brain(cfg, store, llm, tools)
    signal = FakeSignal()
    offers = Offers(store, cfg)
    bot = Bot(cfg, store, signal, brain.reply, offers=offers)
    router = Router(cfg, store, bot.handle, gate=gate, process_batch=bot.respond_batch, offers=offers)
    return router, signal, offers


async def test_end_to_end_yes_redoes_the_original_with_twenty_searches(cfg, store):
    cfg.set("max_searches_per_reply", 2, chat="G==")
    ran = []
    web = _search_tool(ran)
    llm = FakeLLM(
        [("web_search", {"q": "a"})],
        [("web_search", {"q": "b"}), ("web_search", {"q": "c"})],
        "incomplete answer",
        [("web_search", {"q": "a2"})],
        [("web_search", {"q": "b2"})],
        [("web_search", {"q": "c2"})],
        "complete answer",
    )
    router, signal, offers = redo_wire(cfg, store, llm, [web])
    original = make_msg(timestamp=1000, text="@sigbot compare these three current things",
                        mentions=bot_mention(cfg))
    await _run(router, original)

    assert ran == ["a", "b"]
    assert len(signal.sent) == 2  # the limited answer, then the code-posted offer
    assert signal.sent[0][1] == "incomplete answer"
    assert OFFER_MARK in signal.sent[1][1]
    offer_row = store.recent("G==", 10)[-1]
    assert offer_row["is_bot"] and OFFER_MARK in offer_row["text"]

    yes = make_msg(timestamp=2000, text="yes",
                   quote=Quote(offer_row["ts"], cfg.bot_uuid, cfg.bot_number, offer_row["text"]))
    await _run(router, yes)

    assert ran == ["a", "b", "a2", "b2", "c2"]  # the redo could pass the old cap of 2
    assert len(signal.sent) == 3 and signal.sent[-1][1] == "complete answer"
    assert signal.sent[-1][2] is original  # the redo quotes the redone request, not the yes
    assert not any(OFFER_MARK in sent[1] for sent in signal.sent[2:])  # no second offer

    redo_prompt = llm.calls[3]["messages"][1]["content"]
    assert any(part["type"] == "text" and "being redone" in part["text"] for part in redo_prompt)
    user_text = redo_prompt[0]["text"]
    assert "incomplete answer" not in user_text and "yes" not in user_text  # clean pre-request context


async def test_end_to_end_gate_cannot_drop_a_quoted_acceptance(cfg, store):
    cfg.set("max_searches_per_reply", 1, chat="G==")
    ran = []
    llm = FakeLLM(
        [("web_search", {"q": "a"})], [("web_search", {"q": "b"})], "short",
        [("web_search", {"q": "again"})], "redone",
    )
    async def skip_gate(*args):
        return False

    router, signal, offers = redo_wire(cfg, store, llm, [_search_tool(ran)], gate=skip_gate)
    original = make_msg(timestamp=1000, text="@sigbot current question", mentions=bot_mention(cfg))
    await _run(router, original)
    offer_row = store.recent("G==", 10)[-1]
    yes = make_msg(timestamp=2000, text="yes",
                   quote=Quote(offer_row["ts"], cfg.bot_uuid, cfg.bot_number, offer_row["text"]))
    await _run(router, yes)
    assert signal.sent[-1][1] == "redone"  # the deterministic acceptance bypassed the gate


async def test_no_offer_after_a_receipt_or_action(cfg, store):
    cfg.set("max_searches_per_reply", 1, chat="G==")

    async def write(ctx, args):
        ctx.receipts.append("💾 MEMORY.md · saved")
        return "saved"

    memory_write = Tool("memory_write", "write", {"type": "object"}, write)
    llm = FakeLLM(
        [("web_search", {"q": "a"})],
        [("web_search", {"q": "b"}), ("memory_write", {})],
        "looked and saved",
    )
    router, signal, offers = redo_wire(cfg, store, llm, [_search_tool([]), memory_write])
    await _run(router, make_msg(timestamp=1000, text="@sigbot look this up and remember it",
                                mentions=bot_mention(cfg)))
    assert len(signal.sent) == 1
    assert not any(OFFER_MARK in sent[1] for sent in signal.sent)


async def test_redo_refuses_when_the_original_was_deleted(cfg, store):
    cfg.set("max_searches_per_reply", 1, chat="G==")
    ran = []
    llm = FakeLLM([("web_search", {"q": "a"})], [("web_search", {"q": "b"})], "short")
    router, signal, offers = redo_wire(cfg, store, llm, [_search_tool(ran)])
    original = make_msg(timestamp=1000, text="@sigbot current question", mentions=bot_mention(cfg))
    await _run(router, original)
    offer_row = store.recent("G==", 10)[-1]
    store.delete_message("G==", original.timestamp, original.sender)
    offers.forget_message("G==", original.timestamp)  # what the router's deletion hook does
    yes = make_msg(timestamp=2000, text="yes",
                   quote=Quote(offer_row["ts"], cfg.bot_uuid, cfg.bot_number, offer_row["text"]))
    await router.on_message(yes)
    await router.workers.idle()
    assert signal.sent[-1][1] == EXPIRED  # the privacy hook drops it before a redo can even be taken


async def test_deleted_original_without_the_hook_says_gone(cfg, store):
    cfg.set("max_searches_per_reply", 1, chat="G==")
    llm = FakeLLM([("web_search", {"q": "a"})], [("web_search", {"q": "b"})], "short")
    router, signal, offers = redo_wire(cfg, store, llm, [_search_tool([])])
    original = make_msg(timestamp=1000, text="@sigbot current question", mentions=bot_mention(cfg))
    await _run(router, original)
    offer_row = store.recent("G==", 10)[-1]
    store.delete_message("G==", original.timestamp, original.sender)  # hook deliberately not called here
    yes = make_msg(timestamp=2000, text="yes",
                   quote=Quote(offer_row["ts"], cfg.bot_uuid, cfg.bot_number, offer_row["text"]))
    await _run(router, yes)
    assert signal.sent[-1][1] == GONE


# --- Bot-level offer rules and burst splitting (the responder simulates what Brain records) ---

def bot_with_responder(cfg, store, responder):
    signal = FakeSignal()
    offers = Offers(store, cfg)
    bot = Bot(cfg, store, signal, responder, offers=offers)
    return bot, signal, offers


async def run_one(bot, store, msg, text="question", chat="G=="):
    if not store.get_message(msg.timestamp, chat):
        store.add_message(ts=msg.timestamp, chat=chat, sender=msg.sender,
                          sender_name=msg.sender_name, text=text)
    await bot.respond_batch([(msg, chat, text)])


def activity_responder(cap=2, refused=1, side_effects=False, error=None, reply="answer"):
    async def respond(msg, chat, text, batch=None):
        activity = __import__("sigbot.brain", fromlist=["current_activity"]).current_activity.get()
        activity.search_cap_used = cap
        activity.searches_refused = refused
        activity.side_effects = side_effects
        if error is not None:
            raise error
        return reply
    return respond


async def test_bot_posts_exactly_one_offer_after_a_cap_hit(cfg, store):
    bot, signal, offers = bot_with_responder(cfg, store, activity_responder(cap=2, refused=1))
    msg = make_msg(timestamp=10)
    await run_one(bot, store, msg)
    assert [sent[1] for sent in signal.sent] == ["answer", offer_text(2)]
    verdict = offers.classify(quoted_yes(cfg, offers._offers["G=="], timestamp=11), "G==", "yes")
    assert verdict and verdict.kind == "accept"


@pytest.mark.parametrize("cap,refused,side_effects", [
    (2, 0, False),    # exactly used the cap, but never asked for more
    (0, 1, False),    # zero is a deliberate off switch, not a failure to search
    (20, 1, False),   # there is nothing higher to offer; this is also the redo itself
    (2, 1, True),     # actions/receipts make a replay unsafe or duplicative
])
async def test_bot_offer_suppression_rules(cfg, store, cap, refused, side_effects):
    bot, signal, offers = bot_with_responder(
        cfg, store, activity_responder(cap=cap, refused=refused, side_effects=side_effects))
    await run_one(bot, store, make_msg(timestamp=10))
    assert [sent[1] for sent in signal.sent] == ["answer"]
    assert "G==" not in offers._offers


async def test_bot_offers_after_empty_reply_but_not_after_a_model_death(cfg, store):
    from sigbot.brain import EmptyReply
    bot, signal, offers = bot_with_responder(
        cfg, store, activity_responder(cap=2, refused=1, error=EmptyReply("blank")))
    await run_one(bot, store, make_msg(timestamp=10))
    assert "empty answer" in signal.sent[0][1]
    assert OFFER_MARK in signal.sent[-1][1]

    bot, signal, offers = bot_with_responder(
        cfg, store, activity_responder(cap=2, refused=1, error=RuntimeError("model died")))
    await run_one(bot, store, make_msg(timestamp=20))
    assert len(signal.sent) == 1 and "request failed" in signal.sent[0][1]
    assert "G==" not in offers._offers


async def test_no_offer_when_the_answer_itself_was_not_delivered(cfg, store):
    from sigbot.signal_client import SignalSendError

    bot, signal, offers = bot_with_responder(cfg, store, activity_responder())

    async def fail_send(*args, **kwargs):
        raise SignalSendError("send failed")

    signal.send = fail_send
    await run_one(bot, store, make_msg(timestamp=10))
    assert not signal.sent and "G==" not in offers._offers


async def test_batch_yes_redoes_first_and_other_messages_follow_normally(cfg, store):
    calls = []

    async def responder(msg, chat, text, batch=None):
        calls.append((text, [item[2] for item in batch] if batch else None))
        return "redo answer" if "original" in text else "ordinary answer"

    bot, signal, offers = bot_with_responder(cfg, store, responder)
    original = make_msg(timestamp=1, text="@sigbot original question")
    offer = make_offer(store, cfg, original=original)
    offer.batch = [(original, "G==", "original question")]
    offers.put(offer)
    yes = quoted_yes(cfg, offer, timestamp=10)
    question = make_msg(timestamp=11, text="@sigbot another question", mentions=bot_mention(cfg))
    store.add_message(ts=yes.timestamp, chat="G==", sender=yes.sender, sender_name=yes.sender_name, text="yes")
    store.add_message(ts=question.timestamp, chat="G==", sender=question.sender,
                      sender_name=question.sender_name, text="another question")

    offers.admit("G==", yes.timestamp, offer.offer_ts)  # what the router recorded when the yes arrived
    await bot.respond_batch([(yes, "G==", "yes"), (question, "G==", "another question")])

    assert calls == [("original question", None), ("another question", None)]
    assert [sent[1] for sent in signal.sent] == ["redo answer", "ordinary answer"]
    assert signal.sent[0][2] is original


async def test_batch_several_yeses_redo_once_and_decline_posts_nothing(cfg, store):
    calls = []

    async def responder(msg, chat, text, batch=None):
        calls.append(text)
        return "redone"

    bot, signal, offers = bot_with_responder(cfg, store, responder)
    original = make_msg(timestamp=1, text="@sigbot original question")
    offer = make_offer(store, cfg, original=original)
    offer.batch = [(original, "G==", "original question")]
    offers.put(offer)
    yes1 = quoted_yes(cfg, offer, timestamp=10)
    yes2 = quoted_yes(cfg, offer, timestamp=11)
    offers.admit("G==", yes1.timestamp, offer.offer_ts)
    offers.admit("G==", yes2.timestamp, offer.offer_ts)
    await bot.respond_batch([(yes1, "G==", "yes"), (yes2, "G==", "yes")])
    assert calls == ["original question"]

    # A fresh offer declined in a burst produces no model call and no visible answer.
    calls.clear()
    signal.sent.clear()
    second = make_offer(store, cfg, offer_ts=20, original=original)
    second.batch = [(original, "G==", "original question")]
    offers.put(second)
    no = quoted_yes(cfg, second, timestamp=21, text="no")
    await bot.handle(no, "G==", "no")  # declines are decided before generation traffic is queued
    assert calls == [] and signal.sent == []


async def test_refusal_is_code_answered_without_the_model(cfg, store):
    calls = []

    async def responder(msg, chat, text, batch=None):
        calls.append(text)
        return "model answer"

    bot, signal, offers = bot_with_responder(cfg, store, responder)
    original = make_msg(timestamp=1, text="@sigbot original question")
    offer = make_offer(store, cfg, original=original)
    offers.put(offer)
    offers.take("G==", offer.offer_ts)  # the yes below is now aimed at a used offer
    yes = quoted_yes(cfg, offer, timestamp=10)
    await bot.handle(yes, "G==", "yes")
    assert calls == [] and signal.sent[-1][1] == EXPIRED


# --- Router admission rules ---

async def test_acceptance_counts_once_against_the_daily_cap(cfg, store):
    calls = []

    async def responder(msg, chat, text, batch=None):
        calls.append(text)
        return "redone"

    signal = FakeSignal()
    offers = Offers(store, cfg)
    bot = Bot(cfg, store, signal, responder, offers=offers)
    router = Router(cfg, store, bot.handle, process_batch=bot.respond_batch, offers=offers)
    cfg.daily_cap = 1
    original = make_msg(timestamp=1, text="@sigbot original question")
    offer = make_offer(store, cfg, original=original)
    offer.batch = [(original, "G==", "original question")]
    offers.put(offer)
    yes = quoted_yes(cfg, offer, timestamp=10)
    await _run(router, yes)
    assert calls == ["original question"] and router._count == 1

    # The cap is now full: even a fresh mention is a generation message and is dropped.
    await _run(router, make_msg(timestamp=11, text="@sigbot another", mentions=bot_mention(cfg)))
    assert calls == ["original question"]


async def test_refusals_and_declines_do_not_count_against_the_daily_cap(cfg, store):
    async def responder(msg, chat, text, batch=None):
        return "answer"

    signal = FakeSignal()
    offers = Offers(store, cfg)
    bot = Bot(cfg, store, signal, responder, offers=offers)
    router = Router(cfg, store, bot.handle, process_batch=bot.respond_batch, offers=offers)
    original = make_msg(timestamp=1, text="@sigbot original question")
    offer = make_offer(store, cfg, original=original)
    offers.put(offer)

    no = quoted_yes(cfg, offer, timestamp=10, text="no")
    await _run(router, no)
    assert router._count == 0 and signal.sent == []

    yes = quoted_yes(cfg, offer, timestamp=11)
    await _run(router, yes)
    assert router._count == 0 and signal.sent[-1][1] == EXPIRED  # stale refusal is instant and free


async def test_router_deletion_event_forgets_the_offer(cfg, store):
    from sigbot.models import Deletion

    async def responder(msg, chat, text, batch=None):
        return "answer"

    signal = FakeSignal()
    offers = Offers(store, cfg)
    bot = Bot(cfg, store, signal, responder, offers=offers)
    router = Router(cfg, store, bot.handle, process_batch=bot.respond_batch, offers=offers)
    original = make_msg(timestamp=1, text="@sigbot original question")
    offer = make_offer(store, cfg, original=original)
    offers.put(offer)
    await router.on_event(Deletion(chat="G==", target_ts=original.timestamp, author=original.sender))
    assert offers.take("G==", offer.offer_ts) is None
    assert store.get_message(original.timestamp, "G==") is None


def test_a_quote_of_anything_else_is_never_an_acceptance(cfg, store):
    offers = Offers(store, cfg)
    offer = make_offer(store, cfg)
    offers.put(offer)
    other = make_msg(timestamp=3, text="yes", quote=Quote(999, cfg.bot_uuid, cfg.bot_number, "an ordinary answer"))
    assert offers.classify(other, "G==", "yes") is None


def test_a_bare_yes_after_restart_gets_expired_from_the_stored_offer_text(cfg, store):
    offers = Offers(store, cfg)  # empty process memory, as after a restart
    store.add_message(ts=2, chat="G==", sender=cfg.bot_uuid, sender_name=cfg.bot_name,
                      text=offer_text(2), is_bot=True)
    yes = make_msg(timestamp=3, text="@sigbot yes", mentions=bot_mention(cfg))
    verdict = offers.classify(yes, "G==", "@sigbot yes")
    assert verdict and verdict.kind == "refuse" and verdict.text == EXPIRED


def test_any_sender_in_the_original_batch_may_accept(cfg, store):
    offers = Offers(store, cfg)
    alice = make_msg(timestamp=1, text="@sigbot first part")
    bob = make_msg(timestamp=2, sender_uuid="uuid-bob", sender_number="+15555550122",
                   sender_name="Bob", text="@sigbot second part")
    store.add_message(ts=1, chat="G==", sender=alice.sender, sender_name=alice.sender_name, text=alice.text)
    store.add_message(ts=2, chat="G==", sender=bob.sender, sender_name=bob.sender_name, text=bob.text)
    store.add_message(ts=4, chat="G==", sender=cfg.bot_uuid, sender_name=cfg.bot_name,
                      text=offer_text(2), is_bot=True)
    offer = Offer(chat="G==", offer_ts=4, batch=[(alice, "G==", alice.text), (bob, "G==", bob.text)],
                  sources={1: 0, 2: 0}, askers=frozenset(sender_ids(alice) | sender_ids(bob)),
                  expires=time.monotonic() + OFFER_SECONDS)
    offers.put(offer)
    yes = make_msg(timestamp=5, sender_uuid="uuid-bob", sender_number="+15555550122", sender_name="Bob",
                   text="yes", quote=Quote(4, cfg.bot_uuid, cfg.bot_number, offer_text(2)))
    verdict = offers.classify(yes, "G==", "yes")
    assert verdict and verdict.kind == "accept"


async def test_bot_built_offer_unions_every_asker_in_a_batch(cfg, store):
    bot, signal, offers = bot_with_responder(cfg, store, activity_responder(cap=2, refused=1))
    alice = make_msg(timestamp=10, text="@sigbot first")
    bob = make_msg(timestamp=11, sender_uuid="uuid-bob", sender_number="+15555550122",
                   sender_name="Bob", text="@sigbot second")
    store.add_message(ts=10, chat="G==", sender=alice.sender, sender_name=alice.sender_name, text="first")
    store.add_message(ts=11, chat="G==", sender=bob.sender, sender_name=bob.sender_name, text="second")
    await bot.respond_batch([(alice, "G==", "first"), (bob, "G==", "second")])
    offer = offers._offers["G=="]
    assert sender_ids(alice) <= offer.askers and sender_ids(bob) <= offer.askers


async def test_edited_original_is_not_redone(cfg, store):
    cfg.set("max_searches_per_reply", 1, chat="G==")
    llm = FakeLLM([("web_search", {"q": "a"})], [("web_search", {"q": "b"})], "short")
    router, signal, offers = redo_wire(cfg, store, llm, [_search_tool([])])
    original = make_msg(timestamp=1000, text="@sigbot current question", mentions=bot_mention(cfg))
    await _run(router, original)
    offer_row = store.recent("G==", 10)[-1]
    store.apply_edit("G==", original.timestamp, original.sender, "edited question", (), (), edit_ts=1500)
    yes = make_msg(timestamp=2000, text="yes",
                   quote=Quote(offer_row["ts"], cfg.bot_uuid, cfg.bot_number, offer_row["text"]))
    await _run(router, yes)
    assert signal.sent[-1][1] == GONE


async def test_turning_search_off_before_acceptance_stops_the_redo(cfg, store):
    cfg.set("max_searches_per_reply", 1, chat="G==")
    ran = []
    llm = FakeLLM([("web_search", {"q": "a"})], [("web_search", {"q": "b"})], "short")
    router, signal, offers = redo_wire(cfg, store, llm, [_search_tool(ran)])
    original = make_msg(timestamp=1000, text="@sigbot current question", mentions=bot_mention(cfg))
    await _run(router, original)
    offer_row = store.recent("G==", 10)[-1]
    cfg.set("max_searches_per_reply", 0, chat="G==")
    yes = make_msg(timestamp=2000, text="yes",
                   quote=Quote(offer_row["ts"], cfg.bot_uuid, cfg.bot_number, offer_row["text"]))
    await _run(router, yes)
    from sigbot.redo import SEARCH_OFF
    assert signal.sent[-1][1] == SEARCH_OFF
    assert ran == ["a"]  # the replay never started


async def test_redo_logs_never_carry_the_request_or_answer_text(cfg, store, caplog):
    import logging
    cfg.set("max_searches_per_reply", 1, chat="G==")
    secret_request = "compare the secret heirloom turnip prices"
    secret_answer = "the turnip ledger is complete"
    ran = []
    llm = FakeLLM(
        [("web_search", {"q": "turnips"})], [("web_search", {"q": "more turnips"})], "short",
        [("web_search", {"q": "turnips again"})], secret_answer,
    )
    router, signal, offers = redo_wire(cfg, store, llm, [_search_tool(ran)])
    original = make_msg(timestamp=1000, text=f"@sigbot {secret_request}", mentions=bot_mention(cfg))
    with caplog.at_level(logging.INFO):
        await _run(router, original)
        offer_row = store.recent("G==", 10)[-1]
        yes = make_msg(timestamp=2000, text="yes",
                       quote=Quote(offer_row["ts"], cfg.bot_uuid, cfg.bot_number, offer_row["text"]))
        await _run(router, yes)
    assert signal.sent[-1][1] == secret_answer  # the redo really ran inside the logged window
    assert secret_request not in caplog.text and "turnips" not in caplog.text
    assert secret_answer not in caplog.text
    offer_text_sent = signal.sent[1][1]
    assert secret_request not in offer_text_sent and "turnips" not in offer_text_sent


async def wait_for(cond):
    for _ in range(500):
        if cond():
            return
        await asyncio.sleep(0)
    raise AssertionError("condition never became true")


async def test_router_acceptance_stays_an_acceptance_when_a_reply_posts_first(cfg, store):
    """Alice's accepted yes can sit behind Bob's turn. Bob's answer must not make it ordinary text."""
    calls = []
    bob_started = asyncio.Event()
    release_bob = asyncio.Event()

    async def responder(msg, chat, text, batch=None):
        calls.append(text)
        if "bob question" in text:
            bob_started.set()
            await release_bob.wait()
            return "bob answer"
        return "redo answer" if "original" in text else "model answer"

    signal = FakeSignal()
    offers = Offers(store, cfg)
    bot = Bot(cfg, store, signal, responder, offers=offers)
    router = Router(cfg, store, bot.handle, process_batch=bot.respond_batch, offers=offers)
    original = make_msg(timestamp=1, text="@sigbot original question")
    offer = make_offer(store, cfg, original=original)
    offer.batch = [(original, "G==", "original question")]
    offers.put(offer)

    bob = make_msg(timestamp=10, text="\ufffc bob question", mentions=bot_mention(cfg))
    yes = make_msg(timestamp=11, text="\ufffc yes", mentions=bot_mention(cfg))
    await router.on_message(bob)
    await wait_for(bob_started.is_set)
    await router.on_message(yes)   # accepted while the offer is still the latest bot message
    release_bob.set()              # Bob's answer posts before the yes executes
    await router.workers.idle()

    assert "original question" in calls
    assert not any("yes" in call for call in calls)
    assert [sent[1] for sent in signal.sent] == ["bob answer", "redo answer"]


async def test_a_yes_sent_before_the_offer_cannot_grow_into_an_acceptance(cfg, store):
    """A yes queued behind the very turn that posts the offer stays an ordinary message."""
    calls = []
    first_started = asyncio.Event()
    release_first = asyncio.Event()

    async def responder(msg, chat, text, batch=None):
        calls.append(text)
        if len(calls) == 1:
            activity = __import__("sigbot.brain", fromlist=["current_activity"]).current_activity.get()
            activity.search_cap_used = 1
            activity.searches_refused = 1
            first_started.set()
            await release_first.wait()
            return "limited answer"
        return f"model answer: {text}"

    signal = FakeSignal()
    offers = Offers(store, cfg)
    bot = Bot(cfg, store, signal, responder, offers=offers)
    router = Router(cfg, store, bot.handle, process_batch=bot.respond_batch, offers=offers)
    first = make_msg(timestamp=10, text="\ufffc first question", mentions=bot_mention(cfg))
    yes = make_msg(timestamp=11, text="\ufffc yes", mentions=bot_mention(cfg))

    await router.on_message(first)
    await wait_for(first_started.is_set)
    await router.on_message(yes)   # no offer exists yet, so this is ordinary generation traffic
    release_first.set()            # the first turn now posts its answer and the offer
    await router.workers.idle()

    assert len(calls) == 2 and "yes" in calls[1]  # no replay of the first question
    assert OFFER_MARK in signal.sent[1][1]
    assert signal.sent[-1][1].startswith("model answer:")


async def test_no_offer_is_posted_when_a_source_row_is_already_gone(cfg, store):
    """Deleting the request while the first answer is being generated must not create a dead offer."""

    async def responder(msg, chat, text, batch=None):
        activity = __import__("sigbot.brain", fromlist=["current_activity"]).current_activity.get()
        activity.search_cap_used = 1
        activity.searches_refused = 1
        store.delete_message(chat, msg.timestamp, msg.sender)
        return "limited answer"

    bot, signal, offers = bot_with_responder(cfg, store, responder)
    msg = make_msg(timestamp=20, text="@sigbot what happened?")
    store.add_message(ts=msg.timestamp, chat="G==", sender=msg.sender, sender_name=msg.sender_name,
                      text=msg.text)
    await bot.respond_batch([(msg, "G==", "what happened?")])

    assert [sent[1] for sent in signal.sent] == ["limited answer"]
    assert offers.classify(make_msg(text="yes", timestamp=21), "G==", "yes") is None


async def test_handle_treats_a_decline_as_code_even_if_the_offer_expires_immediately(cfg, store):
    clock = 0.0

    async def responder(msg, chat, text, batch=None):
        raise AssertionError("a decline must never start a generation")

    signal = FakeSignal()
    offers = Offers(store, cfg, clock=lambda: clock)
    bot = Bot(cfg, store, signal, responder, offers=offers)
    offer = make_offer(store, cfg, clock=clock)
    offer.batch = [(make_msg(timestamp=1), "G==", "question")]
    offers.put(offer)
    no = quoted_yes(cfg, offer, timestamp=10)
    no = replace(no, text="no")
    verdict = offers.classify(no, "G==", "no")
    clock = OFFER_SECONDS + 1  # state can cross expiry between admission and the direct handler

    await bot.handle(no, "G==", "no", verdict=verdict)

    assert signal.sent == []
    assert offers.classify(no, "G==", "no") is None


def test_casual_bare_acknowledgements_do_not_accept_but_quoted_ones_do(cfg, store):
    chat = "uuid-alice"
    offers = Offers(store, cfg)
    offer = make_offer(store, cfg, chat=chat, original=make_msg(timestamp=1, group_id=None))
    offers.put(offer)
    bare_ok = make_msg(timestamp=3, group_id=None, text="ok")
    assert offers.classify(bare_ok, chat, "ok") is None
    quoted_ok = quoted_yes(cfg, offer, text="ok", group_id=None)
    verdict = offers.classify(quoted_ok, chat, "ok")
    assert verdict and verdict.kind == "accept"


async def test_no_offer_after_a_signal_action_even_when_no_receipt_was_written(cfg, store):
    cfg.set("max_searches_per_reply", 1, chat="G==")

    async def act(ctx, args):
        ctx.actions.append("reacted 👍")
        return "reacted"

    action = Tool("react", "react", {"type": "object"}, act)
    llm = FakeLLM(
        [("web_search", {"q": "a"})],
        [("web_search", {"q": "b"}), ("react", {})],
        "looked and reacted",
    )
    router, signal, offers = redo_wire(cfg, store, llm, [_search_tool([]), action])
    await _run(router, make_msg(timestamp=1000, text="@sigbot look this up and react",
                                mentions=bot_mention(cfg)))
    assert len(signal.sent) == 1
    assert not any(OFFER_MARK in sent[1] for sent in signal.sent)


def test_an_offer_is_pruned_when_its_chat_leaves_the_active_state(cfg, store):
    offers = Offers(store, cfg)
    offer = make_offer(store, cfg)
    offers.put(offer)
    store.note_absent("G==", 1000)
    store.note_absent("G==", 1001)  # the second authoritative absence marks the group removed
    assert store.chat_state("G==")["state"] == "removed"
    assert offers.take("G==", offer.offer_ts) is None


async def test_no_offer_is_posted_when_a_source_was_edited_during_generation(cfg, store):
    """An edit before the answer lands is still an edit: the pre-edit text must not be replayable."""

    async def responder(msg, chat, text, batch=None):
        activity = __import__("sigbot.brain", fromlist=["current_activity"]).current_activity.get()
        activity.search_cap_used = 1
        activity.searches_refused = 1
        store.apply_edit(chat, msg.timestamp, msg.sender, "edited words", edit_ts=msg.timestamp + 1)
        return "limited answer"

    bot, signal, offers = bot_with_responder(cfg, store, responder)
    msg = make_msg(timestamp=20, text="@sigbot original words")
    store.add_message(ts=msg.timestamp, chat="G==", sender=msg.sender, sender_name=msg.sender_name,
                      text=msg.text)
    await bot.respond_batch([(msg, "G==", "original words")])

    assert [sent[1] for sent in signal.sent] == ["limited answer"]
    assert offers.classify(make_msg(text="yes", timestamp=21), "G==", "yes") is None


async def test_a_no_sent_before_the_offer_cannot_grow_into_a_decline(cfg, store):
    """A no queued behind the turn that posts the offer is ordinary text, and the offer stays live."""
    calls = []
    first_started = asyncio.Event()
    release_first = asyncio.Event()

    async def responder(msg, chat, text, batch=None):
        calls.append(text)
        if len(calls) == 1:
            activity = __import__("sigbot.brain", fromlist=["current_activity"]).current_activity.get()
            activity.search_cap_used = 1
            activity.searches_refused = 1
            first_started.set()
            await release_first.wait()
            return "limited answer"
        return "redo answer" if len(calls) == 3 else f"model answer: {text}"

    signal = FakeSignal()
    offers = Offers(store, cfg)
    bot = Bot(cfg, store, signal, responder, offers=offers)
    router = Router(cfg, store, bot.handle, process_batch=bot.respond_batch, offers=offers)
    first = make_msg(timestamp=10, text="\ufffc first question", mentions=bot_mention(cfg))
    no = make_msg(timestamp=11, text="\ufffc no", mentions=bot_mention(cfg))

    await router.on_message(first)
    await wait_for(first_started.is_set)
    await router.on_message(no)      # no offer exists yet, so this is ordinary generation traffic
    release_first.set()              # the first turn now posts its answer and the offer
    await router.workers.idle()

    assert len(calls) == 2 and "no" in calls[1]
    offer_row = next(row for row in reversed(store.recent("G==", 20)) if row["is_bot"] and OFFER_MARK in row["text"])
    yes = make_msg(timestamp=12, text="yes",
                   quote=Quote(offer_row["ts"], cfg.bot_uuid, cfg.bot_number, offer_row["text"]))
    await router.on_message(yes)     # still live: the pre-offer no did not silently decline it
    await router.workers.idle()
    assert len(calls) == 3 and "first question" in calls[2]
    assert signal.sent[-1][1] == "redo answer"


async def test_a_source_deleted_while_the_offer_is_sent_is_never_registered(cfg, store):
    """The hook can't forget an offer that does not exist yet, so posting re-checks before registering."""

    class DeletingSignal(FakeSignal):
        async def send(self, recipient, text, **kwargs):
            ts = await super().send(recipient, text, **kwargs)
            if OFFER_MARK in text:
                store.delete_message("G==", 20, "uuid-alice")
            return ts

    async def responder(msg, chat, text, batch=None):
        activity = __import__("sigbot.brain", fromlist=["current_activity"]).current_activity.get()
        activity.search_cap_used = 1
        activity.searches_refused = 1
        return "limited answer"

    offers = Offers(store, cfg)
    bot = Bot(cfg, store, DeletingSignal(), responder, offers=offers)
    msg = make_msg(timestamp=20, sender_uuid="uuid-alice", text="@sigbot what happened?")
    store.add_message(ts=msg.timestamp, chat="G==", sender=msg.sender, sender_name=msg.sender_name,
                      text=msg.text)
    await bot.respond_batch([(msg, "G==", "what happened?")])

    offer_row = next((row for row in reversed(store.recent("G==", 20))
                      if row["is_bot"] and OFFER_MARK in row["text"]), None)
    assert offer_row is not None  # the already-posted offer can't be unsent…
    yes = make_msg(timestamp=21, text="yes",
                   quote=Quote(offer_row["ts"], cfg.bot_uuid, cfg.bot_number, offer_row["text"]))
    verdict = offers.classify(yes, "G==", "yes")
    assert verdict and verdict.kind == "refuse" and verdict.text == EXPIRED  # …but it was never registered
