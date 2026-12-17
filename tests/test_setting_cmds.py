"""The settings command surfaces: /settings in any chat, /admin in private chat, sigbot config —
one engine, one validation path."""
import json

import pytest
from fakes import make_cfg, make_msg

from sigbot.setting_cmds import do_get, do_reset, do_set, listing, parse_value
from sigbot.settings import DEFINITIONS


def test_parse_by_kind():
    assert parse_value(DEFINITIONS["persona_extra"], "Keep The Case") == ("Keep The Case", "")
    assert parse_value(DEFINITIONS["overnight_receipts"], "off") == (False, "")
    assert parse_value(DEFINITIONS["daily_cap"], "42") == (42, "")
    assert parse_value(DEFINITIONS["models"], "a/b, c/d") == (["a/b", "c/d"], "")
    assert parse_value(DEFINITIONS["models"], '["a/b"]') == (["a/b"], "")
    value, error = parse_value(DEFINITIONS["daily_cap"], "lots")
    assert value is None and "whole number" in error
    value, error = parse_value(DEFINITIONS["overnight_receipts"], "perhaps")
    assert value is None and "on or off" in error


def test_set_writes_and_reports_the_change():
    cfg = make_cfg()
    reply = do_set(cfg, "daily_cap", "150")
    assert "daily_cap: 200 → 150" in reply
    assert cfg.daily_cap == 150


def test_keys_that_add_or_remove_a_tool_say_a_restart_finishes_the_job():
    cfg = make_cfg()
    for key, raw in (("link_reader", "tavily"), ("search_provider", "tavily"), ("think_models", "x/strong")):
        assert do_set(cfg, key, raw).endswith("fully applies after a restart")
    assert "restart" not in do_set(cfg, "daily_cap", "150")


def test_an_invalid_write_changes_nothing():
    cfg = make_cfg()
    reply = do_set(cfg, "journal_hour", "25")
    assert "0-23" in reply and cfg.journal_hour == 4
    assert "unknown setting" in do_set(cfg, "nonsense", "1")


def test_member_writes_are_chat_scoped():
    cfg = make_cfg()
    reply = do_set(cfg, "overnight_receipts", "off", chat="G==")
    assert "for this chat" in reply
    assert cfg.chat_value("G==", "overnight_receipts") is False
    assert cfg.chat_value("H==", "overnight_receipts") is True  # everywhere else: deployment default
    assert cfg.overnight_receipts is True


def test_members_tune_the_search_cap_for_the_whole_chat():
    cfg = make_cfg()
    assert cfg.max_searches_per_reply == 2
    reply = do_set(cfg, "max_searches_per_reply", "1", chat="G==")
    assert "max_searches_per_reply for this chat: 2 → 1" in reply
    assert cfg.chat_value("G==", "max_searches_per_reply") == 1
    assert cfg.chat_value("H==", "max_searches_per_reply") == 2
    assert cfg.max_searches_per_reply == 2  # the deployment default did not move
    assert "web searches one reply may run" in do_get(cfg, "max_searches_per_reply", "G==")
    reply = do_reset(cfg, "max_searches_per_reply", "G==")
    assert "reset — now 2" in reply and cfg.chat_value("G==", "max_searches_per_reply") == 2


def test_the_search_cap_is_zero_to_twenty_for_members_and_operators():
    cfg = make_cfg()
    for chat in ("G==", None):
        for raw in ("-1", "21"):
            reply = do_set(cfg, "max_searches_per_reply", raw, chat=chat)
            assert "must be 0-20" in reply
        assert "whole number" in do_set(cfg, "max_searches_per_reply", "2.5", chat=chat)
        assert do_set(cfg, "max_searches_per_reply", "0", chat=chat).endswith("→ 0")
        assert do_set(cfg, "max_searches_per_reply", "20", chat=chat).endswith("→ 20")
        if chat:
            assert cfg.max_searches_per_reply == 2  # member writes never moved the default
            do_reset(cfg, "max_searches_per_reply", chat)
        else:
            do_reset(cfg, "max_searches_per_reply")
    assert cfg.max_searches_per_reply == 2


def test_member_listing_shows_the_search_cap_and_its_chat_marker():
    cfg = make_cfg()
    do_set(cfg, "max_searches_per_reply", "7", chat="G==")
    member = listing(cfg, "G==")
    assert "max_searches_per_reply: 7  ·this chat" in member
    operator = listing(cfg)
    assert "max_searches_per_reply: 2" in operator


def test_operator_owned_keys_refuse_member_writes():
    cfg = make_cfg()
    reply = do_set(cfg, "daily_cap", "3", chat="G==")
    assert "operator-owned" in reply and cfg.chat_value("G==", "daily_cap") == 200


def test_reset_restores_the_layering():
    cfg = make_cfg()
    do_set(cfg, "overnight_receipts", "off", chat="G==")
    reply = do_reset(cfg, "overnight_receipts", "G==")
    assert "now on" in reply and cfg.chat_value("G==", "overnight_receipts") is True


def test_listing_separates_the_tiers():
    cfg = make_cfg()
    member = listing(cfg, "G==")
    assert "overnight_receipts" in member and "persona_extra" in member
    assert "daily_cap" not in member  # operator machinery stays out of the member listing
    operator = listing(cfg)
    assert "daily_cap" in operator and "persona_extra" not in operator  # chat-only keys stay out


# --- the bot surfaces ---

async def send(bot_make, text, group=True):
    bot, signal, msg = bot_make(text, group)
    return bot, signal, msg


@pytest.fixture
def bot_make(cfg, store):
    from fakes import FakeSignal
    from sigbot.bot import Bot

    def make():
        signal = FakeSignal()

        async def responder(msg, chat, text):
            return "ok"

        return Bot(cfg, store, signal, responder), signal

    return make


async def test_member_settings_in_a_group(bot_make):
    bot, signal = bot_make()
    await bot.handle(make_msg(text="@sigbot /settings set overnight_receipts off"), "G==", "/settings set overnight_receipts off")
    _, text, _, _ = signal.sent[-1]
    assert "overnight_receipts for this chat" in text and "→ off" in text


async def test_member_search_cap_command_in_a_group(bot_make):
    bot, signal = bot_make()
    await bot.handle(make_msg(text="@sigbot /settings set max_searches_per_reply 3"), "G==",
                     "/settings set max_searches_per_reply 3")
    assert "max_searches_per_reply for this chat" in signal.sent[-1][1] and "→ 3" in signal.sent[-1][1]
    await bot.handle(make_msg(text="@sigbot /settings set max_searches_per_reply 21"), "G==",
                     "/settings set max_searches_per_reply 21")
    assert "must be 0-20" in signal.sent[-1][1]


async def test_member_settings_listing(bot_make):
    bot, signal = bot_make()
    await bot.handle(make_msg(text="@sigbot /settings"), "G==", "/settings")
    _, text, _, _ = signal.sent[-1]
    assert "overnight_receipts" in text and "persona_extra" in text


async def test_admin_refuses_group_chats(bot_make):
    bot, signal = bot_make()
    await bot.handle(make_msg(text="@sigbot /admin settings"), "G==", "/admin settings")
    assert "private chat" in signal.sent[-1][1]


async def test_admin_in_private_chat(cfg, store, bot_make):
    bot, signal = bot_make()
    dm = make_msg(group_id=None, text="/admin settings set daily_cap 99")
    await bot.handle(dm, dm.sender_uuid, "/admin settings set daily_cap 99")
    assert "daily_cap: 200 → 99" in signal.sent[-1][1]
    assert cfg.daily_cap == 99


async def test_case_is_preserved_through_the_bot(bot_make, cfg):
    bot, signal = bot_make()
    text = "/settings set persona_extra You Are The Chaotic Gremlin"
    await bot.handle(make_msg(text=text), "G==", text)  # raw, as it arrives
    assert cfg.chat_value("G==", "persona_extra") == "You Are The Chaotic Gremlin"


async def test_settings_never_reaches_the_llm(bot_make):
    bot, signal = bot_make()
    await bot.handle(make_msg(text="@sigbot /settings"), "G==", "/settings")
    # the answer comes from the command, not the responder — no model was involved
    assert "overnight_receipts" in signal.sent[-1][1]


# --- persona ---

async def test_persona_set_show_reset_in_a_group(bot_make, cfg):
    bot, signal = bot_make()
    await bot.handle(make_msg(text="/persona"), "G==", "/persona")
    assert "baseline personality" in signal.sent[-1][1]
    await bot.handle(make_msg(text="/persona set You Are Sarcastic Here"), "G==", "/persona set You Are Sarcastic Here")
    assert cfg.chat_value("G==", "persona_extra") == "You Are Sarcastic Here"  # case preserved
    await bot.handle(make_msg(text="/persona"), "G==", "/persona")
    assert "You Are Sarcastic Here" in signal.sent[-1][1]
    await bot.handle(make_msg(text="/persona reset"), "G==", "/persona reset")
    assert cfg.chat_value("G==", "persona_extra") == ""


async def test_persona_flavor_reaches_the_prompt(cfg, store):
    from fakes import FakeLLM
    from tests.test_brain import make_brain

    cfg.set("persona_extra", "the chaotic gremlin", chat="G==")
    brain = make_brain(cfg, store, FakeLLM("ok"))
    system = brain.system_prompt("Alice", __import__("datetime").datetime.now(), chat="G==")
    assert "You are a test persona." in system  # constructor fallback with an unseeded setting
    assert "chaotic gremlin" not in system  # flavor is voice, not cognition: it lives only in the render pass


async def test_admin_persona_overrides_the_bootstrap_baseline(cfg, store):
    from fakes import FakeLLM
    from tests.test_brain import make_brain

    cfg.set("persona", "You are the operator's new baseline.")
    brain = make_brain(cfg, store, FakeLLM("ok"))
    system = brain.system_prompt("Alice", __import__("datetime").datetime.now(), chat="G==")
    assert "operator's new baseline" in system and "test persona" not in system


async def test_admin_persona_command(cfg, store, bot_make):
    bot, signal = bot_make()
    dm = make_msg(group_id=None, text="/admin persona set Be terse always")
    await bot.handle(dm, dm.sender_uuid, "/admin persona set Be terse always")
    assert cfg.get("persona") == "Be terse always"
    dm2 = make_msg(group_id=None, text="/admin persona")
    await bot.handle(dm2, dm2.sender_uuid, "/admin persona")
    assert "Be terse always" in signal.sent[-1][1]


# --- decider registry ---

async def test_admin_deciders_renders_the_shape(bot_make):
    bot, signal = bot_make()
    dm = make_msg(group_id=None, text="/admin deciders")
    await bot.handle(dm, dm.sender_uuid, "/admin deciders")
    text = signal.sent[-1][1]
    assert "question (fixed in code)" in text and "mode: live" in text and "threshold" in text and "daily cap" in text
    assert "Decisions API" in text and "NOT available here" in text  # the test bot's endpoint isn't OpenRouter
    assert "inactive (no model set)" in text


def test_deciders_listing_reports_availability_and_the_bot_name(cfg):
    from sigbot.setting_cmds import deciders_listing

    cfg.bot_name = "Alfred"
    cfg.llm_base_url = "https://openrouter.ai/api/v1"
    cfg.set("decider.reply_gate.model", "decider-a")
    text = deciders_listing(cfg)
    assert "available here (LLM_BASE_URL is OpenRouter)" in text
    assert "reply to Alfred's message" in text and "Should Alfred" in text
    assert "reply gate — should a reply to Alfred's message get an answer? active" in text
    assert "honesty check — does a reply promise in prose what it never stored? inactive (no model set)" in text


async def test_gate_modes(cfg, store):
    import httpx
    from sigbot.decisions import DecisionClient
    from sigbot.reply_gate import ReplyGate

    calls = []

    def handler(request):
        calls.append(json.loads(request.content)["model"])
        return httpx.Response(200, json={"answers": {"q": {"type": "noul", "noul": 0.0}}})  # always "skip"

    client = DecisionClient(httpx.AsyncClient(transport=httpx.MockTransport(handler)), "https://x/decisions", "k")
    cfg.set("decider.reply_gate.model", "decider-a")
    gate = ReplyGate(client, cfg)

    assert await gate.should_answer("x", "Chris", "y") is False  # live: the verdict is acted on
    cfg.set("decider.reply_gate.mode", "shadow")
    assert await gate.should_answer("x", "Chris", "y") is True  # shadow: measured, never acted on
    assert len(calls) == 2
    cfg.set("decider.reply_gate.mode", "off")
    assert await gate.should_answer("x", "Chris", "y") is True
    assert len(calls) == 2  # off: no decider call at all


async def test_shadow_logs_the_verdict(cfg, caplog):
    import httpx
    from sigbot.decisions import DecisionClient
    from sigbot.reply_gate import ReplyGate

    def handler(request):
        return httpx.Response(200, json={"answers": {"q": {"type": "noul", "noul": 0.9}}})

    client = DecisionClient(httpx.AsyncClient(transport=httpx.MockTransport(handler)), "https://x/decisions", "k")
    cfg.set("decider.reply_gate.model", "decider-a")
    cfg.set("decider.reply_gate.mode", "shadow")
    caplog.set_level("INFO")
    assert await ReplyGate(client, cfg).should_answer("x", "Chris", "y") is True
    assert "mode=shadow" in caplog.text and "verdict=answer" in caplog.text


# --- overnight receipts toggle ---

async def test_receipts_post_by_default_and_drop_when_off(cfg, store, bot_make):
    # memory receipt rows use the journal's real line format: mem:<path> +<added> −<removed>
    store.add_pending_receipt("G==", "mem:pals/today.md +2 −0", 1000)
    bot, signal = bot_make()
    await bot.handle(make_msg(text="@sigbot hi"), "G==", "hi")
    assert "💾" in signal.sent[-1][1]  # default: receipts ride the next reply

    store.add_pending_receipt("G==", "mem:pals/today.md +1 −0", 1001)
    cfg.set("overnight_receipts", False, chat="G==")
    await bot.handle(make_msg(text="@sigbot hi again", timestamp=2), "G==", "hi again")
    assert "💾" not in signal.sent[-1][1]  # off: dropped, not stockpiled
    assert store.pending_receipts("G==") == []

    store.add_pending_receipt("G==", "mem:pals/today.md +3 −1", 1002)
    cfg.set("overnight_receipts", True, chat="G==")
    await bot.handle(make_msg(text="@sigbot once more", timestamp=3), "G==", "once more")
    text = signal.sent[-1][1]
    assert text.count("💾") == 1 and "3" in text  # re-enabled: only the new receipt, no flood


async def test_the_toggle_never_drops_reminder_notices(cfg, store, bot_make):
    """⏰ lines share the pending_receipts table but aren't the journal's bookkeeping."""
    cfg.set("overnight_receipts", False, chat="G==")
    store.add_pending_receipt("G==", "⏰ the reminder didn't go out: the chat was quiet", 1000)
    store.add_pending_receipt("G==", "mem:pals/today.md +1 −0", 1001)
    bot, signal = bot_make()
    await bot.handle(make_msg(text="@sigbot hi"), "G==", "hi")
    text = signal.sent[-1][1]
    assert "⏰" in text and "didn't go out" in text  # the notice still posts
    assert "💾" not in text  # only the memory line was dropped


# --- command correctness ---

def test_members_cannot_read_operator_owned_settings():
    """/settings get in a group must refuse operator keys, same as writes."""
    cfg = make_cfg()
    cfg.set("dm_allowlist", ["uuid-secret-member"])
    reply = do_get(cfg, "dm_allowlist", chat="G==")
    assert "operator-owned" in reply and "uuid-secret-member" not in reply
    assert "operator-owned" in do_get(cfg, "persona", chat="G==")
    assert "operator-owned" in do_get(cfg, "group_ids", chat="G==")
    assert "overnight_receipts" in do_get(cfg, "overnight_receipts", chat="G==")  # chat-owned is fine
    assert "dm_allowlist" in do_get(cfg, "dm_allowlist")  # the operator read still works


def test_a_missing_value_writes_nothing_for_any_kind():
    """'set dm_allowlist' with no value must not empty the list."""
    cfg = make_cfg()
    cfg.set("dm_allowlist", ["uuid-a"])
    reply = do_set(cfg, "dm_allowlist", "")
    assert "needs a value" in reply
    assert cfg.dm_allowlist == ["uuid-a"]  # unchanged — the allowlist survived
    assert "needs a value" in do_set(cfg, "group_ids", "")
    assert "needs a value" in do_set(cfg, "daily_cap", "")
    assert "needs a value" in do_set(cfg, "persona", "")


def test_explicit_empty_is_reachable_and_parsed_not_literal():
    """Some documented form empties a text setting; quotes never store literally."""
    cfg = make_cfg()
    assert parse_value(DEFINITIONS["decider.reply_gate.fallback_model"], '""') == ("", "")
    reply = do_set(cfg, "decider.reply_gate.fallback_model", '""')
    assert cfg.get("decider.reply_gate.fallback_model") == ""
    reply = do_set(cfg, "decider.reply_gate.fallback_model", '""x')
    assert cfg.get("decider.reply_gate.fallback_model") == '""x'  # only the bare form is special
    assert parse_value(DEFINITIONS["models"], "[]") == ([], "")  # lists empty the json way


def test_an_empty_chat_key_cannot_impersonate_the_deployment_scope():
    """Chat="" is deployment scope, with the tier rules that come with it —
    never a silent bypass."""
    cfg = make_cfg()
    reply = do_set(cfg, "overnight_receipts", "off", chat="")
    assert "operator-owned" not in reply  # layered keys still write — but to the deployment row
    assert cfg.chat_value("G==", "overnight_receipts") is False  # visible everywhere, not one chat


def test_model_keys_are_not_member_writable():
    """/model is the surface for model picks — a direct write would confirm a
    pick that /model's catalogue checks never vetted."""
    cfg = make_cfg()
    reply = do_set(cfg, "model.chat", "x/y", chat="G==")
    assert "operator-owned" in reply
    assert cfg.chat_value("G==", "model.chat") == ""


async def test_a_two_line_persona_keeps_its_newlines_end_to_end(cfg, bot_make):
    """raw_command must not collapse whitespace: persona payloads keep case AND newlines."""
    bot, _ = bot_make()
    text = "/persona set first line\nsecond line"
    await bot.handle(make_msg(text=text), "G==", text)
    assert cfg.chat_value("G==", "persona_extra") == "first line\nsecond line"


def test_every_listed_key_belongs_to_a_named_section():
    """A new setting without a GROUPS assignment must fail loudly here, not silently land in other."""
    from sigbot.setting_cmds import GROUPS

    assigned = {key for _, keys in GROUPS for key in keys}
    visible = [key for key, defn in DEFINITIONS.items() if defn.scope != "chat"]
    assert set(visible) - assigned == set()


def test_long_values_never_become_paragraphs():
    cfg = make_cfg()
    cfg.set("persona", "x" * 300)
    for line in listing(cfg).splitlines():
        assert len(line) < 90, line
    assert "(empty)" not in listing(cfg).split("🎭 persona")[1].splitlines()[1]
    cfg.set("persona", "short")
    assert "persona: short" in listing(cfg)
    assert "persona: (empty)" in listing(make_cfg())


def test_member_listing_shows_resolved_models_read_only(cfg):
    """Members see which models actually serve their chat — resolved through picks and fallbacks,
    never writable through /settings."""
    text = listing(cfg, "G==")
    assert "ℹ️ models in this chat" in text
    assert f"replies: {cfg.model}" in text
    assert "think_hard:" in text and "voice replies:" in text
    assert "change with /model" in text
    assert "models in this chat" not in listing(cfg)  # operator view doesn't need it


def test_the_model_section_reflects_picks_and_off_states(cfg):
    cfg.set("models", ["a/x", "b/y"])
    cfg.store.set_chat_model("G==", "chat", "b/y")
    text = listing(cfg, "G==")
    assert "replies: b/y" in text  # the pick wins over the deployment default
    assert "photos: b/y (the reply model sees them)" in text
    cfg.set("vision_model", "v/x")
    assert "photos: v/x" in listing(cfg, "G==")  # a set vision model sees for the chat
    cfg.set("vision_model", "none")
    assert "photos: off" in listing(cfg, "G==")  # none means blind everywhere
    cfg.set("voice_models", [])
    assert "voice replies: off" in listing(cfg, "G==")
    cfg.set("think_models", [])
    cfg.think_url = ""  # no thinker container at all
    assert "think_hard: off" in listing(cfg, "G==")


def test_text_only_pick_is_reflected_in_the_photos_line(cfg):
    """A text-only pick with no vision model means photos are dropped — the line must say so."""
    cfg.set("models", ["a/x", "b/y"])
    cfg.set("text_only_models", ["b/y"])
    cfg.store.set_chat_model("G==", "chat", "b/y")
    assert "photos: off" in listing(cfg, "G==")


def test_the_models_section_shows_think_hard_off_when_toggled(cfg):
    cfg.think_url = "http://thinker:8090/"
    cfg.set("think_models", ["gemini-x"])
    assert "think_hard: gemini-x" in listing(cfg, "G==")
    cfg.set("think_hard", False)
    assert "think_hard: off" in listing(cfg, "G==")  # the toggle, not just a missing thinker


def test_secret_reset_failure_is_generic_even_when_the_post_reset_read_fails(cfg, monkeypatch):
    from sigbot.setting_cmds import reset_value

    cfg.set("search_api_keys", ["reset-secret"])
    real_get = cfg.get
    reads = 0

    def flaky_get(key, chat=None):
        nonlocal reads
        reads += 1
        if reads == 2:
            raise RuntimeError("reset-secret leaked by the failing read")
        return real_get(key, chat)

    monkeypatch.setattr(cfg, "get", flaky_get)
    result = reset_value(cfg, "search_api_keys")
    assert not result.ok
    assert result.message == "search_api_keys: could not reset secret value"
    assert "reset-secret" not in repr(result)
    assert reads == 2  # the failure came from the post-reset read, which is inside the protected block
