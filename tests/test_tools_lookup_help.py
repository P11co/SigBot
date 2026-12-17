"""lookup_help: the read-only operational guide the reply model consults before explaining Sigbot.
Everything is offline — the tool must never write, never read live values, never echo the query."""
from datetime import UTC, datetime

import httpx
import pytest
from fakes import FakeLLM, FakeSignal, make_cfg

import sigbot.main as main
from sigbot.bot import COMMAND_VERBS
from sigbot.settings import DEFINITIONS
from sigbot.tools import ToolContext, ToolRegistry
from sigbot.tools.lookup_help import lookup_help_tool
from sigbot.tui.commands import COMMANDS
from sigbot.version import VERSION

BOT_MENTION = [{"uuid": "uuid-bot", "number": "+15555550100", "start": 0, "length": 1}]


def ctx(group=True):
    return ToolContext("G==" if group else "uuid-alice", "uuid-alice", "Alice", datetime.now(UTC), is_group=group)


async def ask(tool, topic, group=True):
    return await tool.fn(ctx(group), {"topic": topic})


@pytest.fixture
def cfg(store):
    return make_cfg(store)


@pytest.fixture
def tool(cfg):
    return lookup_help_tool(cfg, cfg.store)


def test_command_index_covers_every_command_plus_help_and_version():
    documented = {verb for verb, _ in COMMANDS}
    assert documented == set(COMMAND_VERBS) | {"/help", "/version"}


async def test_every_command_resolves_to_a_specific_useful_doc(tool):
    for verb, _about in COMMANDS:
        out = await ask(tool, verb)
        assert "I don't have a help page" not in out, verb
        assert len(out) < 1500, verb
    # subcommands ride along to the command's topic
    assert "/model <number>" in await ask(tool, "/model page 2")
    assert "/cancel" in await ask(tool, "/cancel 4")
    # distinct commands don't all collapse onto one text
    assert len({await ask(tool, v) for v, _ in COMMANDS}) >= 8


async def test_every_setting_key_yields_static_metadata(tool):
    for key in DEFINITIONS:
        out = await ask(tool, f"setting {key}")
        assert out.startswith(f"{key} — "), key
        assert DEFINITIONS[key].description in out
        assert len(out) < 1500, key
        # bare exact keys resolve too, except the ambiguous everyday words
        bare = await ask(tool, key)
        if key in ("model", "models", "persona"):
            continue
        assert bare.startswith(f"{key} — "), key


async def test_model_command_keys_point_at_model_not_settings(tool):
    for key, verb in (("model.chat", "/model"), ("model.think", "/model think"), ("model.voice", "/model voice")):
        out = await ask(tool, f"setting {key}")
        assert "/settings set" not in out
        assert f"{verb} <number>" in out


async def test_secret_keys_never_encourage_posting_values(tool):
    out = await ask(tool, "setting search_api_keys")
    assert "never" in out and "secret" in out
    assert "/settings set" not in out


async def test_chat_writable_keys_offer_member_syntax(tool):
    out = await ask(tool, "setting persona_extra")
    assert "/settings set persona_extra" in out
    out = await ask(tool, "setting max_searches_per_reply")
    assert "/settings set max_searches_per_reply" in out
    assert "0-20" in out


async def test_restart_keys_mention_the_restart(tool):
    out = await ask(tool, "setting think_models")
    assert "restart" in out


async def test_natural_questions_and_aliases(tool):
    for question in ("how do I change my model?", "which models can I use", "what free models are there",
                     "my model is missing", "how do I split the bill?", "can you see photos",
                     "when do you reply in groups", "what do you remember about us",
                     "how do reminders work", "what version are you"):
        out = await ask(tool, question)
        assert "I don't have a help page" not in out, question
    # exact tokens, not substrings: 'models' is not 'model', an unknown word matches nothing
    assert "I don't have a help page" in await ask(tool, "remodeling my kitchen")
    assert "I don't have a help page" in await ask(tool, "xyzzy")


async def test_reminders_guide_mentions_group_member_lists(tool):
    out = await ask(tool, "reminders")
    assert "member list" in out and "random" in out


async def test_partial_or_unknown_input_gets_the_index_without_echo(tool):
    out = await ask(tool, "sentinel-xyzzy-unlisted")
    assert "Topics:" in out
    assert "sentinel" not in out and "xyzzy" not in out


async def test_blank_and_malformed_topics_are_safe_errors(tool):
    for bad in ("", "   ", None, 42):
        with pytest.raises(ValueError):
            await tool.fn(ctx(), {"topic": bad})


async def test_admin_syntax_never_appears_in_groups(tool):
    for topic in ("/admin", "admin", "setting model", "setting models", "/model", "models", "settings",
                  "permissions", "setting search_api_keys", "commands", "web search",
                  "setting max_searches_per_reply"):
        out = await ask(tool, topic, group=True)
        assert "/admin" not in out, (topic, out)
    out = await ask(tool, "/admin", group=True)
    assert "private chat" in out


async def test_secret_keys_have_no_write_syntax_even_in_private(tool):
    out = await ask(tool, "setting search_api_keys", group=False)
    assert "/admin settings set" not in out and "/settings set" not in out
    assert "never post" in out and "console" in out


async def test_private_context_shows_operator_instructions(tool):
    out = await ask(tool, "/admin", group=False)
    assert "/admin settings" in out
    assert "not a permission" in out


async def test_model_guide_is_operational_and_constants_driven(store):
    tool = lookup_help_tool(make_cfg(store), store)
    out = await ask(tool, "/model")
    for fragment in ("/model <number>", "/model page 2", "10 per page", "50 minutes", "60 minutes",
                     "/model reset", "/model voice", "/model think", "provider", "falls back to the default"):
        assert fragment in out, fragment
    # discovery off here (the test endpoint is not OpenRouter); on for the real endpoint
    assert "discovery is off" in out
    on = lookup_help_tool(make_cfg(store, llm_base_url="https://openrouter.ai/api/v1"), store)
    assert "discovery is on" in await ask(on, "/model")
    # and the deployment opt-out flips it back off
    off = make_cfg(store, llm_base_url="https://openrouter.ai/api/v1")
    off.set("offer_free_models", False)
    assert "discovery is off" in await ask(lookup_help_tool(off, store), "/model")


async def test_plain_model_is_ambiguous_guide_plus_setting_hint(tool):
    out = await ask(tool, "model")
    assert "/model <number>" in out  # the operational guide
    assert "setting model" in out  # plus the hint that it's also a setting


async def test_photo_modes_follow_chat_model_resolution():
    """vision_model is deployment-scope, so each variant gets its own store — writes would otherwise leak."""
    from sigbot.store import Store
    # default test config: no separate vision model, reply model sees photos
    plain = make_cfg(Store(":memory:"))
    out = await ask(lookup_help_tool(plain, plain.store), "photos")
    assert "sees photos directly" in out and "inspect_image" in out
    # a separate vision model configured
    separate = make_cfg(Store(":memory:"))
    separate.set("vision_model", "other/vision")
    assert "separate vision model" in await ask(lookup_help_tool(separate, separate.store), "photos")
    # photos off entirely: an early off-message, never advertising inspect_image
    off = make_cfg(Store(":memory:"))
    off.set("vision_model", "none")
    out = await ask(lookup_help_tool(off, off.store), "photos")
    assert "not available" in out and "inspect_image" not in out


async def test_source_topic_lists_expanded_reviewed_areas(tool):
    out = await ask(tool, "inspect source")
    for fragment in ("quoted receipt photos", "image processing", "photo routing",
                     "catalogue refresh", "evidence, not proof"):
        assert fragment in out


async def test_version_comes_from_the_build(tool):
    out = await ask(tool, "version")
    assert VERSION in out and len(out) < 1500


async def test_every_topic_round_trips(tool):
    from sigbot.tools.lookup_help import TEXTS
    probes = {"admin": "/admin", "bills": "bills", "commands": "commands", "fallback": "fallback",
              "files": "files", "links": "links", "memory": "memory", "models": "models",
              "permissions": "permissions", "persona": "persona", "photos": "photos", "privacy": "privacy",
              "reminders": "reminders", "reply gate": "reply gate", "settings": "settings",
              "terminal": "terminal", "usage": "usage", "version": "version", "voice": "voice", "source": "inspect source",
              "web search": "web search"}
    assert set(probes) == set(TEXTS)  # the index can't drift from what resolves
    for key, question in probes.items():
        out = await ask(tool, question)
        assert "I don't have a help page" not in out, key
        assert len(out) < 1500, key




async def test_web_search_guide_covers_the_chat_cap_and_redo_offer(tool, cfg):
    cfg.set("max_searches_per_reply", 19)
    cfg.set("search_provider", "brave")
    out = await ask(tool, "web search")
    for fragment in ("max_searches_per_reply", "0-20", "applies to everyone",
                     "/settings set max_searches_per_reply", "0 turns web search off",
                     "one-shot redo", "up to 20", "within 10 minutes", "original asker"):
        assert fragment in out, fragment
    assert "19" not in out and "brave" not in out  # the guide is static: no live deployment values
    for alias in ("web searches", "search the web", "search limit", "searches per reply",
                  "redo", "redo offer", "reprocess"):
        assert "I don't have a help page" not in await ask(tool, alias), alias


async def test_model_guide_scope_split(tool):
    group = await ask(tool, "/model", group=True)
    assert "/model <group name>" not in group
    assert "Ask an authorized operator" in group
    dm = await ask(tool, "/model", group=False)
    assert "/model <group name>" in dm and "no /link needed" in dm
    assert "/admin settings set model <id>" in dm


async def test_subcommand_key_forms(tool):
    out = await ask(tool, "/settings get overnight_receipts")
    assert out.startswith("overnight_receipts — ")
    out = await ask(tool, "/admin settings get model", group=False)
    assert out.startswith("model — ")
    assert "/settings set" not in out  # operator-owned


async def test_set_with_value_resolves_the_key_not_the_value(tool):
    # /settings set persona_extra model — 'model' is the value, the key is persona_extra
    out = await ask(tool, "/settings set persona_extra model")
    assert out.startswith("persona_extra — ")
    out = await ask(tool, "/settings reset recent_context")
    assert out.startswith("recent_context — ")


async def test_group_admin_subcommand_stays_generic(tool):
    # in a group, /admin settings get model must not parse keys or show operator syntax
    out = await ask(tool, "/admin settings get model", group=True)
    assert not out.startswith("model — ")
    assert "/admin" not in out and "private chat" in out
    # in private it resolves the key as static metadata
    out = await ask(tool, "/admin settings get model", group=False)
    assert out.startswith("model — ")


async def test_punctuation_and_embedded_commands(tool):
    assert "/model <number>" in await ask(tool, "how do I use /model?")
    assert "@mention" in await ask(tool, "why didn't you answer me?")
    out = await ask(tool, "Version.")
    assert VERSION in out


async def test_usage_links_and_reply_gate_accuracy(tool):
    usage = await ask(tool, "usage")
    assert "deployment-wide" in usage and "this chat" in usage
    links = await ask(tool, "links")
    assert "read-only" in links and "revokes" in links and "not group management" in links
    gate = await ask(tool, "reply gate")
    assert "not a mention" in gate and "bypass" in gate and "fails open" not in gate
    assert "lets the reply through" in gate


async def test_bare_models_is_operational_with_setting_hint(tool):
    out = await ask(tool, "models")
    assert "/model <number>" in out and "setting model" in out
    # but the prefixed form is the setting's metadata
    out = await ask(tool, "setting models")
    assert out.startswith("models — ")


async def test_no_live_values_or_deployment_details_leak(store):
    """Sentinel values written into the deployment must never appear in any help text — the guide
    is static metadata and derived booleans only."""
    cfg = make_cfg(store)
    cfg.set("search_api_keys", ["sk-sentinel-secret"])
    cfg.set("model", "sentinel/model-id")
    cfg.set("persona", "sentinel-persona-text")
    tool = lookup_help_tool(cfg, cfg.store)
    for topic in ("models", "settings", "setting search_api_keys", "setting model", "photos", "voice",
                  "xyzzy unknown", "commands", "privacy"):
        out = await ask(tool, topic)
        for sentinel in ("sk-sentinel-secret", "sentinel/model-id", "uuid-alice", "+15555550100",
                         "http://llm", "openrouter.ai/api", "Asia/Seoul", "G==", "sentinel-persona-text"):
            assert sentinel not in out, (topic, sentinel)


async def test_the_tool_never_writes(tool, cfg):
    before = cfg.store.db.total_changes
    for topic in ("/model", "settings", "model", "xyzzy", "photos", "setting model"):
        await ask(tool, topic)
    assert cfg.store.db.total_changes == before


def test_lookup_help_is_a_reply_tool_never_a_task_tool(store, memory):
    http = httpx.AsyncClient()
    assert "lookup_help" in {t.name for t in main.build_tools(make_cfg(), store, http, memory)}
    assert "lookup_help" not in {t.name for t in main.build_task_tools(make_cfg(), store, http, memory)}


async def test_capabilities_guide_the_model_to_lookup_help(store, memory):
    http = httpx.AsyncClient()
    tools = ToolRegistry(main.build_tools(make_cfg(), store, http, memory, rehearse=False))
    brain = main.Brain(make_cfg(), store, FakeLLM(), "persona", tools, memory=memory)
    caps = brain.capabilities(private=False, chat="G==")
    assert "lookup_help" in caps
    # inspect_source is registered by build_tools, so the advice covers it instead of denying it
    assert "inspect_source" in caps and "cannot inspect your source" not in caps


async def test_capabilities_deny_source_inspection_without_the_tool(store, memory):
    tools = ToolRegistry(t for t in main.build_tools(make_cfg(), store, httpx.AsyncClient(), memory, rehearse=False)
                         if t.name != "inspect_source")
    brain = main.Brain(make_cfg(), store, FakeLLM(), "persona", tools, memory=memory)
    caps = brain.capabilities(private=False, chat="G==")
    assert "cannot inspect your source" in caps


def event(ts, text, mentions=(), group="G==", sender="uuid-alice"):
    data = {"timestamp": ts, "message": text, "mentions": list(mentions), "attachments": []}
    if group:
        data["groupInfo"] = {"groupId": group}
    return {"envelope": {"sourceUuid": sender, "sourceNumber": "+15555550111", "sourceName": "Alice", "dataMessage": data}}


async def test_a_reply_loop_lookup_reaches_the_model_as_instructions(store, memory):
    """End to end: a how-do-you-work question makes the model call lookup_help, the answer it gives
    follows the tool's instructions, and the tool output in the prompt is the static guide."""
    cfg = make_cfg()
    signal, http = FakeSignal(), httpx.AsyncClient()
    llm = FakeLLM(
        [("lookup_help", {"topic": "/model"})],
        "type /model and pick a number — it only changes this chat",
    )
    router = main.build_router(cfg, store, llm, "persona", signal, http, memory)
    await router.on_message(main.parse_envelope(event(1000, "￼ how do I switch models here?", mentions=BOT_MENTION)))
    await router.workers.idle()
    tool_messages = [m["content"] for m in llm.calls[1]["messages"] if m["role"] == "tool"]
    assert any("/model <number>" in m and "page 2" in m for m in tool_messages), tool_messages
    # the system prompt told it to consult the tool before explaining
    system = llm.calls[0]["messages"][0]["content"]
    assert "lookup_help" in system
    assert signal.sent[-1][1] == "type /model and pick a number — it only changes this chat"


async def test_without_the_tool_there_is_no_guidance_in_the_prompt(store, memory):
    """A registry without lookup_help must not claim it — capabilities derive from the tools present."""
    tools = ToolRegistry(t for t in main.build_tools(make_cfg(), store, httpx.AsyncClient(), memory, rehearse=False)
                         if t.name != "lookup_help")
    brain = main.Brain(make_cfg(), store, FakeLLM(), "persona", tools, memory=memory)
    assert "lookup_help" not in brain.capabilities(private=False, chat="G==")
