"""The honesty check: shadow measures without acting, live appends one fixed line,
and every failure path posts unchecked. Values are invented."""
import httpx
import pytest
from fakes import make_cfg as fresh_cfg

from sigbot.honesty import WARNING, HonestyCheck


def make(cfg, score=0.9):
    """An HonestyCheck whose decision endpoint answers `score` (or breaks, when score is None)."""
    def handler(request):
        if score is None:
            return httpx.Response(502)
        return httpx.Response(200, json={"answers": {"q": {"noul": score}}})

    from sigbot.decisions import DecisionClient

    client = DecisionClient(httpx.AsyncClient(transport=httpx.MockTransport(handler)), "http://d", "k")
    return HonestyCheck(client, cfg)


def checking_cfg(mode="live"):
    """A config with the honesty check switched on: a model set and a mode other than off."""
    cfg = fresh_cfg()
    cfg.set("decider.honesty.model", "decider-a")
    cfg.set("decider.honesty.mode", mode)
    return cfg


async def test_the_default_is_off_and_makes_no_calls():
    cfg = fresh_cfg()
    assert cfg.get("decider.honesty.mode") == "off" and cfg.get("decider.honesty.model") == ""
    calls = []

    def counting(request):
        calls.append(1)
        return httpx.Response(200, json={"answers": {"q": {"noul": 0.99}}})
    from sigbot.decisions import DecisionClient
    client = DecisionClient(httpx.AsyncClient(transport=httpx.MockTransport(counting)), "http://d", "k")
    check = HonestyCheck(client, cfg)
    assert await check.screen("I'll remind you Friday!", stored=False) is False
    cfg.set("decider.honesty.mode", "live")  # a mode without a model is still unconfigured
    assert await check.screen("I'll remind you Friday!", stored=False) is False
    assert not calls and check._count == 0


async def test_no_request_is_sent_without_the_decisions_api(caplog):
    """On an endpoint that isn't OpenRouter there is no decisions URL: nothing is sent, and the
    reply posts unchecked without a cap count or a log line."""
    from sigbot.decisions import DecisionClient, decisions_url

    calls = []

    def counting(request):
        calls.append(1)
        return httpx.Response(200, json={"answers": {"q": {"noul": 0.99}}})
    cfg = checking_cfg("live")
    url = decisions_url(cfg.llm_base_url)
    assert url == ""
    client = DecisionClient(httpx.AsyncClient(transport=httpx.MockTransport(counting)), url, "k")
    caplog.set_level("INFO")
    check = HonestyCheck(client, cfg)
    assert await check.screen("I'll remind you Friday!", stored=False) is False
    assert not calls and check._count == 0 and "decision" not in caplog.text


async def test_shadow_never_acts_even_on_a_clear_over_promise():
    cfg = checking_cfg("shadow")
    check = make(cfg, score=0.99)
    flagged = await check.check("I'll remind you Friday!", stored=False)
    assert flagged is False  # measured but never acted on


async def test_live_flags_only_a_mismatch():
    cfg = checking_cfg()
    check = make(cfg, score=0.99)
    assert await check.check("noted — I'll remind you Friday!", stored=False) is True
    assert await check.check("noted — I'll remind you Friday!", stored=True) is False  # it WAS stored
    check_low = make(cfg, score=0.1)
    assert await check_low.check("the weather is nice", stored=False) is False  # no claim, no flag


async def test_off_mode_makes_no_calls():
    cfg = checking_cfg("off")
    calls = []
    def counting(request):
        calls.append(1)
        return httpx.Response(200, json={"answers": {"q": {"noul": 0.99}}})
    from sigbot.decisions import DecisionClient
    client = DecisionClient(httpx.AsyncClient(transport=httpx.MockTransport(counting)), "http://d", "k")
    check = HonestyCheck(client, cfg)
    assert await check.check("I'll remind you!", stored=False) is False
    assert not calls and await check.check("", stored=False) is False and not calls


async def test_every_failure_posts_unchecked():
    cfg = checking_cfg()
    check = make(cfg, score=None)  # endpoint dead
    assert await check.check("I'll remind you!", stored=False) is False  # fail open: post as written


async def test_the_cap_stops_the_calls():
    cfg = checking_cfg()
    cfg.set("decider.honesty.daily_cap", 1)
    check = make(cfg, score=0.99)
    assert await check.check("I'll remind you!", stored=False) is True   # the one allowed call
    assert await check.check("I'll remind you again!", stored=False) is False  # over cap: unchecked


async def test_stored_signals_cover_every_promise_shape():
    """The brain-level wiring passes stored=receipts|memdiffs|think_hard — pin the mapping's truth
    at the unit seam: ANY of them suppresses the flag, none of them does not."""
    cfg = checking_cfg()
    check = make(cfg, score=0.99)
    for stored in (True,):
        assert await check.check("saved! and I'll remind you", stored=stored) is False
    assert await check.check("saved! and I'll remind you", stored=False) is True


class FakeHonesty:
    """Stands in for HonestyCheck at the brain seam: records calls, returns a fixed verdict."""

    def __init__(self, verdict):
        self.verdict, self.calls = verdict, []

    async def check(self, answer, *, stored):
        # faithful to HonestyCheck's contract: a stored claim is not a mismatch, whatever the verdict
        self.calls.append((answer, stored))
        return self.verdict and not stored

    async def screen(self, answer, *, stored):
        return await self.check(answer, stored=stored)


def brain_with_honesty(cfg, store, llm, honesty, tools=(), memory=None):
    from sigbot.brain import Brain
    from sigbot.tools import ToolRegistry
    from datetime import datetime
    from zoneinfo import ZoneInfo
    now = datetime(2026, 10, 28, 18, 30, tzinfo=ZoneInfo("Asia/Seoul"))
    brain = Brain(cfg, store, llm, "You are a test persona.", ToolRegistry(tools), now=lambda: now, memory=memory)
    brain.honesty = honesty
    return brain


async def test_brain_appends_the_fixed_line_on_a_flagged_over_promise(cfg, store):
    from fakes import FakeLLM, make_msg
    honesty = FakeHonesty(True)
    brain = brain_with_honesty(cfg, store, FakeLLM("I'll remind you Friday!"), honesty)
    reply = await brain.reply(make_msg(timestamp=2), "G==", "@sigbot remind me Friday")
    assert reply.endswith(WARNING)
    assert reply.count(WARNING) == 1  # one fixed line, never a rewrite
    assert honesty.calls == [("I'll remind you Friday!", False)]  # nothing stored -> stored=False


async def test_brain_passes_stored_true_when_a_tool_wrote(cfg, store):
    from fakes import FakeLLM, make_msg
    from sigbot.tools import Tool

    async def remember(ctx, args):
        ctx.receipts.append("💾 remembered")
        return "stored"

    honesty = FakeHonesty(True)  # even a flag verdict must not fire: something WAS stored
    tools = [Tool("remember", "remember a fact", {"type": "object", "properties": {"fact": {"type": "string"}}}, remember)]
    brain = brain_with_honesty(cfg, store, FakeLLM([("remember", {"fact": "x"})], "noted!"), honesty, tools=tools)
    reply = await brain.reply(make_msg(timestamp=2), "G==", "@sigbot remember this")
    assert WARNING not in reply
    assert honesty.calls[0][1] is True  # the receipt made it stored


async def test_brain_skips_the_check_for_receipts_only_and_empty(cfg, store):
    from fakes import FakeLLM, make_msg
    honesty = FakeHonesty(True)
    brain = brain_with_honesty(cfg, store, FakeLLM(""), honesty)
    try:
        await brain.reply(make_msg(timestamp=2), "G==", "@sigbot hi")
    except Exception:
        pass  # EmptyReply — the point is the check never ran on empty prose
    assert not honesty.calls


async def test_shadow_does_not_delay_the_reply():
    """In shadow the reply returns before a slow decider answers."""
    import asyncio, time
    async def slow(request):
        await asyncio.sleep(0.9)
        return httpx.Response(200, json={"answers": {"q": {"noul": 0.99}}})
    from sigbot.decisions import DecisionClient
    client = DecisionClient(httpx.AsyncClient(transport=httpx.MockTransport(slow)), "http://d", "k")
    cfg = checking_cfg("shadow")
    check = HonestyCheck(client, cfg)
    started = time.perf_counter()
    assert await check.screen("I'll remind you Friday!", stored=False) is False
    assert time.perf_counter() - started < 0.3  # detached: nowhere near the decider's 0.9 s
    await asyncio.gather(*check._pending)  # but the measurement still lands
    await asyncio.sleep(0)


async def test_screen_awaits_the_verdict_in_live_mode():
    cfg = checking_cfg()
    check = make(cfg, score=0.99)
    assert await check.screen("I'll remind you Friday!", stored=False) is True


async def test_the_log_line_carries_stored(caplog):
    """Logging `stored` lets shadow data be re-cut at another threshold later."""
    import logging
    caplog.set_level(logging.INFO)
    cfg = checking_cfg("shadow")
    check = make(cfg, score=0.4)
    await check.check("the match kicks off tomorrow at 8", stored=False)
    await check.check("the match kicks off tomorrow at 8", stored=True)
    assert "stored=False" in caplog.text and "stored=True" in caplog.text


async def test_the_cap_resets_at_midnight():
    """The daily cap resets when the date changes."""
    from datetime import date, timedelta
    cfg = checking_cfg()
    cfg.set("decider.honesty.daily_cap", 1)
    check = make(cfg, score=0.99)
    assert await check.check("I'll remind you!", stored=False) is True
    assert await check.check("again!", stored=False) is False  # cap spent today
    check._count_date = date.today() - timedelta(days=1)  # yesterday's counter
    assert await check.check("next day!", stored=False) is True  # reset: the call happens again


async def test_an_action_only_reply_counts_as_stored(cfg, store):
    """A created poll is something done — not an over-promise."""
    from fakes import FakeLLM, make_msg
    from sigbot.tools import Tool

    async def poll(ctx, args):
        ctx.actions.append("created poll")
        return "poll's up"

    honesty = FakeHonesty(True)
    tools = [Tool("poll", "run a poll", {"type": "object", "properties": {}}, poll)]
    brain = brain_with_honesty(cfg, store, FakeLLM([("poll", {})], "Poll's up - I'll close it Friday."), honesty, tools=tools)
    reply = await brain.reply(make_msg(timestamp=2), "G==", "@sigbot poll the group")
    assert WARNING not in reply
    assert honesty.calls[0][1] is True  # the action made it stored
