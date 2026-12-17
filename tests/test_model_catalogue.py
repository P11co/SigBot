"""Free OpenRouter model discovery in /model: snapshot, eligibility, ordering, picking and expiry.
Everything offline — the endpoint is httpx.MockTransport, the clock is controlled where it matters."""
import asyncio
import json
import time

import httpx
import pytest
from fakes import FakeSignal, make_cfg, make_msg

from sigbot import model_catalogue
from sigbot.bot import Bot
from sigbot.checks import Catalogue, CatalogueEntry, model_sort_key
from sigbot.model_catalogue import UNAVAILABLE, entries, enabled, remember, refresh
from sigbot.model_choice import chat_models, ignores_photos, offered

OPENROUTER = "https://openrouter.ai/api/v1"


def or_cfg(store=None, **overrides):
    overrides.setdefault("llm_base_url", OPENROUTER)
    overrides.setdefault("llm_api_key", "key")
    return make_cfg(store, **overrides)


def raw(model, *, tools=True, images=None, prompt="0", completion="0", pricing=True):
    """One OpenRouter /models row. images None = endpoint doesn't say; pricing False = no pricing object."""
    out = {"id": model, "name": model, "context_length": 128000}
    if tools is not None:
        out["supported_parameters"] = ["tools"] if tools else []
    if images is not None:
        out["architecture"] = {"input_modalities": ["text", "image"] if images else ["text"]}
    if pricing:
        out["pricing"] = {"prompt": prompt, "completion": completion}
    return out


def mock_http(rows=None, status=200, counting=None):
    def handler(request):
        if counting is not None:
            counting.append(request.url.path)
        if status != 200:
            return httpx.Response(status)
        return httpx.Response(200, json={"data": rows or []})
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))



def state():
    return model_catalogue.RefreshState()

@pytest.fixture
def signal():
    return FakeSignal()


async def echo(msg, chat, text):
    return f"echo: {text}"


async def in_group(bot, text, chat="G=="):
    await bot.handle(make_msg(text=text), chat, text)
    return bot.signal.sent[-1][1]


async def private(bot, text):
    await bot.handle(make_msg(group_id=None, text=text), "uuid-alice", text)
    return bot.signal.sent[-1][1]


def make_bot(cfg, store, signal, http):
    return Bot(cfg, store, signal, echo, model_http=http)


ROWS = [
    raw("cfg/model", images=True),                          # configured entry, for labels
    raw("zzz/free-text", tools=True, images=False),         # free, text only
    raw("aaa/free-vision", tools=True, images=True),        # free, sees images — sorts first
    raw("mmm/paid", tools=True, images=True, prompt="0.001"),   # paid — never offered
    raw("unknown/no-pricing", tools=True, images=True, pricing=False),  # price unknown — never offered
    raw("no-tools/free", tools=False, images=True),         # no tool calling — never offered
]


async def test_refresh_stores_snapshot_and_entries_are_eligible(store):
    cfg = or_cfg(store, model="cfg/model")
    cfg.set("models", ["cfg/model"])
    assert await refresh(cfg, mock_http(ROWS), state()) == ""
    found = entries(cfg)
    assert "aaa/free-vision" in found and "zzz/free-text" in found
    assert "mmm/paid" not in found and "unknown/no-pricing" not in found and "no-tools/free" not in found
    assert "cfg/model" in found  # configured entries are kept too, for labels


async def test_free_suffix_counts_but_paid_pricing_wins(store):
    cfg = or_cfg(store)
    rows = [raw("provider/model:free", pricing=False), raw("sneaky/x:free", prompt="0.5")]
    assert await refresh(cfg, mock_http(rows), state()) == ""
    found = entries(cfg)
    assert "provider/model:free" in found  # :free with no pricing object counts as free
    assert "sneaky/x:free" not in found    # explicit nonzero pricing beats the suffix


async def test_unknown_price_or_missing_tools_are_never_offered(store):
    cfg = or_cfg(store)
    await refresh(cfg, mock_http(ROWS), state())
    ids = offered(cfg, "chat")
    assert "mmm/paid" not in ids and "unknown/no-pricing" not in ids and "no-tools/free" not in ids


async def test_configured_models_come_first_then_sorted_extras(store):
    cfg = or_cfg(store, model="cfg/model")
    cfg.set("models", ["cfg/model", "paid/configured"])
    await refresh(cfg, mock_http(ROWS), state())
    ids = offered(cfg, "chat")
    assert ids[:2] == ["cfg/model", "paid/configured"]  # configured kept, even paid, in config order
    assert ids[2:] == ["aaa/free-vision", "zzz/free-text"]  # vision+tools sorts before text-only


async def test_model_sort_key_orders_tools_vision_before_text():
    vision = CatalogueEntry("v/x", 0, tools=True, images=True, free=True)
    text = CatalogueEntry("t/x", 1, tools=True, images=False, free=True)
    assert sorted([text, vision], key=model_sort_key) == [vision, text]


async def test_provider_prefix_collisions_are_excluded(store):
    cfg = or_cfg(store)
    await refresh(cfg, mock_http([raw("nim/free-model", images=True)]), state())
    assert "nim/free-model" in entries(cfg)
    # adding a colliding provider afterwards retires the entry on read, without a new fetch:
    # it would route there instead of the default endpoint, and the price there is unknown
    cfg.providers = {"nim": {"base_url": "https://nim.example/v1", "key_env": "NIM_KEY"}}
    assert "nim/free-model" not in entries(cfg)


async def test_case_insensitive_duplicates_and_configured_wins(store):
    cfg = or_cfg(store, model="cfg/model")
    cfg.set("models", ["AAA/free-vision"])
    await refresh(cfg, mock_http(ROWS), state())
    ids = offered(cfg, "chat")
    assert ids.count(next(i for i in ids if i.casefold() == "aaa/free-vision")) == 1
    assert ids[0] == "AAA/free-vision"  # the configured id wins over the catalogue's casing
    assert "aaa/free-vision" not in ids[1:]


async def test_unsafe_ids_are_never_stored(store):
    cfg = or_cfg(store)
    rows = [raw("bad id/x", images=True), raw("evil\nid/x", images=True), raw("12345", images=True),
            raw("good/id", images=True)]
    await refresh(cfg, mock_http(rows), state())
    assert list(entries(cfg)) == ["good/id"]


async def test_numbered_pick_flow(store, signal):
    cfg = or_cfg(store, model="cfg/model")
    cfg.set("models", ["cfg/model"])
    bot = make_bot(cfg, store, signal, mock_http(ROWS))

    out = await in_group(bot, "@sigbot /model")
    assert "1. cfg/model" in out
    assert "free OpenRouter models (free text, tool calling):" in out
    assert "2. aaa/free-vision" in out and "3. zzz/free-text" in out
    assert "mmm/paid" not in out and "unknown/no-pricing" not in out

    # picking the dynamic number 2 routes through chat_models for this chat only, and persists
    assert await in_group(bot, "@sigbot /model 2") == "replies and photos in this chat now use aaa/free-vision"
    assert chat_models(cfg, store, "G==")[0] == "aaa/free-vision"
    assert chat_models(cfg, store, "H==")[0] == "cfg/model"  # other chats untouched
    assert store.chat_models("G==")["chat"] == "aaa/free-vision"

    # the arrow marks it in the next listing, with the catalogue label
    out = await in_group(bot, "@sigbot /model")
    assert "2. aaa/free-vision — tools · sees images · free text ←" in out


async def test_dynamic_number_needs_a_prior_listing(store, signal):
    cfg = or_cfg(store, model="cfg/model")
    cfg.set("models", ["cfg/model"])
    http = mock_http(ROWS)
    await refresh(cfg, http, state())  # snapshot exists, but this chat never listed it
    bot = make_bot(cfg, store, signal, http)
    out = await in_group(bot, "@sigbot /model 2")
    assert out == "send /model first, then pick a number from that list"
    assert store.chat_models("G==") == {}


async def test_id_pick_needs_no_listing_and_matches_case_insensitively(store, signal):
    cfg = or_cfg(store, model="cfg/model")
    cfg.set("models", ["cfg/model"])
    bot = make_bot(cfg, store, signal, mock_http(ROWS))
    await in_group(bot, "@sigbot /model")  # fills the snapshot
    store.delete_chat_setting("G==", "_meta.model_menu")  # but no menu was ever seen here
    out = await in_group(bot, "@sigbot /model AAA/FREE-Vision")
    assert out == "replies and photos in this chat now use aaa/free-vision"


async def test_changed_list_refuses_a_stale_number(store, signal):
    cfg = or_cfg(store, model="cfg/model")
    cfg.set("models", ["cfg/model"])
    bot = make_bot(cfg, store, signal, mock_http(ROWS))
    await in_group(bot, "@sigbot /model")
    # the catalogue answer changes: the model that was number 2 is retired from the endpoint
    reordered = [row for row in ROWS if row["id"] != "aaa/free-vision"]
    await refresh(cfg, mock_http(reordered), state(), force=True)
    out = await in_group(bot, "@sigbot /model 2")
    assert "the model list changed" in out and "send /model again" in out
    assert store.chat_models("G==") == {}
    # re-listing re-synchronizes the menu and the same number picks again
    await in_group(bot, "@sigbot /model")
    out = await in_group(bot, "@sigbot /model 2")
    assert out.startswith("replies in this chat now use zzz/free-text")  # text-only warning included


async def test_expiry_fails_closed_to_configured(store):
    cfg = or_cfg(store, model="cfg/model")
    cfg.set("models", ["cfg/model"])
    await refresh(cfg, mock_http(ROWS), state())
    assert "aaa/free-vision" in offered(cfg, "chat")
    # age the snapshot beyond an hour
    data = json.loads(store.read_setting(model_catalogue.KEY))
    data["ts"] = time.time() - 3601
    store.write_setting(model_catalogue.KEY, json.dumps(data))
    assert entries(cfg) == {} and offered(cfg, "chat") == ["cfg/model"]  # never authorizes stale prices


async def test_fetch_failure_falls_back_with_a_concise_note(store, signal):
    cfg = or_cfg(store, model="cfg/model")
    cfg.set("models", ["cfg/model"])
    bot = make_bot(cfg, store, signal, mock_http(status=500))
    out = await in_group(bot, "@sigbot /model")
    assert UNAVAILABLE in out and "1. cfg/model" in out
    assert "500" not in out  # raw errors never reach the chat


async def test_fresh_cache_is_reused_without_a_fetch(store):
    cfg = or_cfg(store)
    counting = []
    http = mock_http(ROWS, counting=counting)
    assert await refresh(cfg, http, state()) == ""
    assert len(counting) == 1
    assert await refresh(cfg, http, state()) == ""  # fresh: no second call
    assert len(counting) == 1
    assert await refresh(cfg, http, state(), force=True) == ""  # the periodic loop forces
    assert len(counting) == 2


async def test_failure_cooldown_avoids_spam(store):
    cfg = or_cfg(store)
    counting = []
    http = mock_http(status=500, counting=counting)
    state = model_catalogue.RefreshState()
    assert await refresh(cfg, http, state) == UNAVAILABLE
    assert await refresh(cfg, http, state) == UNAVAILABLE
    assert len(counting) == 1  # second attempt within the cooldown never left the process


async def test_opt_out_and_non_openrouter(store):
    cfg = or_cfg(store)
    cfg.set("models", ["cfg/model"])
    await refresh(cfg, mock_http(ROWS), state())
    assert entries(cfg) != {}
    cfg.set("offer_free_models", False)
    assert not enabled(cfg) and entries(cfg) == {} and offered(cfg, "chat") == ["cfg/model"]
    cfg.set("offer_free_models", True)
    other = make_cfg(store, llm_base_url="http://localhost:11434/v1")  # same db, another endpoint
    assert not enabled(other)


async def test_endpoint_mismatch_reads_nothing(store):
    cfg = or_cfg(store)
    await refresh(cfg, mock_http(ROWS), state())
    other = make_cfg(store, llm_base_url="https://openrouter.ai/api/v2")
    assert entries(other) == {}  # the snapshot is scoped to the endpoint it was fetched from


async def test_text_only_dynamic_warns_and_vision_model_relaxes(store, signal):
    cfg = or_cfg(store, model="cfg/model")
    cfg.set("models", ["cfg/model"])
    bot = make_bot(cfg, store, signal, mock_http(ROWS))
    await in_group(bot, "@sigbot /model")
    out = await in_group(bot, "@sigbot /model zzz/free-text")
    assert "⚠️ it takes text only" in out
    assert ignores_photos(cfg, "zzz/free-text") and not ignores_photos(cfg, "aaa/free-vision")
    # with a vision_model configured, photos go to it instead of being ignored
    cfg.set("vision_model", "cfg/model")
    assert not ignores_photos(cfg, "zzz/free-text")
    cfg.set("vision_model", "")


async def test_reset_is_unchanged(store, signal):
    cfg = or_cfg(store, model="cfg/model")
    cfg.set("models", ["cfg/model"])
    bot = make_bot(cfg, store, signal, mock_http(ROWS))
    await in_group(bot, "@sigbot /model")
    await in_group(bot, "@sigbot /model 2")
    assert await in_group(bot, "@sigbot /model reset") == "back to the default models"
    assert store.chat_models("G==") == {}


async def test_pagination(store, signal):
    cfg = or_cfg(store, model="cfg/model")
    cfg.set("models", ["cfg/model"])
    rows = [raw(f"free/model{i:02}", images=True) for i in range(25)]
    bot = make_bot(cfg, store, signal, mock_http(rows))
    out = await in_group(bot, "@sigbot /model")
    assert "11. free/model09" in out and "12. free/model10" not in out  # 10 per page
    assert "more free models: /model page 2" in out
    page2 = await in_group(bot, "@sigbot /model page 2")
    assert "12. free/model10" in page2 and "11. free/model09" not in page2
    assert "more free models: /model page 3" in page2
    page3 = await in_group(bot, "@sigbot /model page 3")
    assert "22. free/model20" in page3 and "free/model24" in page3  # the last partial page
    assert "more free models" not in page3
    bad = await in_group(bot, "@sigbot /model page 9")
    assert bad.startswith("no page 9")
    usage = await in_group(bot, "@sigbot /model page")
    assert "usage: /model page <number>" in usage


async def test_remote_group_page_and_menu_are_per_chat(store, signal):
    cfg = or_cfg(store, model="cfg/model")
    cfg.set("models", ["cfg/model"])
    rows = [raw(f"free/model{i:02}", images=True) for i in range(12)]
    bot = make_bot(cfg, store, signal, mock_http(rows))
    bot.signal.group_list = [{"internal_id": "B==", "name": "Book Club", "members": ["uuid-alice", "uuid-bot"]}]
    cfg.set("group_ids", [*cfg.group_ids, "B=="])

    out = await private(bot, "/model book club page 2")
    assert "models in Book Club:" in out
    assert "12. free/model10" in out
    assert store.read_chat_setting("B==", "_meta.model_menu") is not None
    assert store.read_chat_setting("uuid-alice", "_meta.model_menu") is None  # the dm never listed


async def test_periodic_loop_waits_out_a_fresh_snapshot_without_fetching(store):
    cfg = or_cfg(store)
    counting = []
    http = mock_http(ROWS, counting=counting)
    assert await refresh(cfg, http, state(), force=True) == ""  # the startup seed, one fetch
    assert len(counting) == 1
    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)
        raise asyncio.CancelledError

    loop = model_catalogue.refresh_loop(cfg, http, model_catalogue.RefreshState(), sleep=fake_sleep)
    with pytest.raises(asyncio.CancelledError):
        await loop
    assert len(counting) == 1  # no duplicate startup refresh: the fresh snapshot is only waited out
    assert sleeps and sleeps[0] > model_catalogue.REFRESH_INTERVAL - 30


async def test_periodic_loop_fetches_when_stale_and_retries_failures(store):
    cfg = or_cfg(store)
    counting = []
    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)
        raise asyncio.CancelledError

    loop = model_catalogue.refresh_loop(cfg, mock_http(ROWS, counting=counting),
                                        model_catalogue.RefreshState(), sleep=fake_sleep)
    with pytest.raises(asyncio.CancelledError):
        await loop
    assert len(counting) == 1 and sleeps == [model_catalogue.REFRESH_INTERVAL]  # fetched once, long sleep

    # expire the snapshot: now the failing endpoint is tried, once, and the retry is soon
    data = json.loads(store.read_setting(model_catalogue.KEY))
    data["ts"] = time.time() - 3601
    store.write_setting(model_catalogue.KEY, json.dumps(data))
    sleeps.clear()
    counting.clear()
    loop = model_catalogue.refresh_loop(cfg, mock_http(status=500, counting=counting),
                                        model_catalogue.RefreshState(), sleep=fake_sleep)
    with pytest.raises(asyncio.CancelledError):
        await loop
    assert len(counting) == 1 and sleeps == [model_catalogue.RETRY_AFTER_FAILURE]


async def test_periodic_loop_pauses_when_disabled(store):
    cfg = or_cfg(store)
    cfg.set("offer_free_models", False)
    counting = []
    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)
        raise asyncio.CancelledError

    loop = model_catalogue.refresh_loop(cfg, mock_http(ROWS, counting=counting),
                                        model_catalogue.RefreshState(), sleep=fake_sleep)
    with pytest.raises(asyncio.CancelledError):
        await loop
    assert counting == []  # not a single call while opted out


async def test_periodic_loop_survives_database_errors(store):
    cfg = or_cfg(store)
    sleeps = []

    class BrokenStore:
        def read_setting(self, key):
            raise RuntimeError("db gone")

        def write_setting(self, key, value):
            raise RuntimeError("db gone")

    object.__setattr__(cfg, "store", BrokenStore())
    counting = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 2:
            raise asyncio.CancelledError

    loop = model_catalogue.refresh_loop(cfg, mock_http(ROWS, counting=counting),
                                        model_catalogue.RefreshState(), sleep=fake_sleep)
    with pytest.raises(asyncio.CancelledError):
        await loop  # two failure rounds, no crash
    assert sleeps == [model_catalogue.RETRY_AFTER_FAILURE, model_catalogue.RETRY_AFTER_FAILURE]


async def test_startup_seeding_from_a_fetched_catalogue(store):
    cfg = or_cfg(store)
    assert entries(cfg) == {}
    catalogue = await Catalogue.fetch(mock_http(ROWS), OPENROUTER, "key")
    remember(cfg, catalogue)  # what main does with the catalogue it already fetched at startup
    assert "aaa/free-vision" in entries(cfg)
    failed = Catalogue(OPENROUTER, None, "unreachable")
    store.delete_setting(model_catalogue.KEY)
    remember(cfg, failed)  # a failed fetch snapshots nothing
    assert store.read_setting(model_catalogue.KEY) is None


async def test_no_dynamic_means_no_menu_no_behavior_change(store, signal):
    cfg = or_cfg(store, model="cfg/model")
    cfg.set("models", ["cfg/model", "cfg/other"])
    bot = make_bot(cfg, store, signal, mock_http([]))  # empty catalogue: nothing dynamic
    out = await in_group(bot, "@sigbot /model")
    assert "free OpenRouter" not in out
    assert store.read_chat_setting("G==", "_meta.model_menu") is None
    # numeric picks of configured models work exactly as before, no listing needed
    assert await in_group(bot, "@sigbot /model 2") == "replies and photos in this chat now use cfg/other"


async def test_malformed_page_and_oversized_pick_never_crash(store, signal):
    cfg = or_cfg(store, model="cfg/model")
    cfg.set("models", ["cfg/model"])
    bot = make_bot(cfg, store, signal, mock_http(ROWS))
    assert (await in_group(bot, "@sigbot /model page bad")).startswith("usage: /model page <number>")
    assert (await in_group(bot, "@sigbot /model page 999999999")).startswith("usage: /model page <number>")
    assert await in_group(bot, "@sigbot /model 999999999") == "pick a number from the list (send /model to see it)"
    assert (await in_group(bot, "@sigbot /model page 2")).startswith("no page 2")  # few free rows: one page


async def test_configured_rows_get_catalogue_labels_on_a_hit(store, signal):
    cfg = or_cfg(store, model="cfg/model")
    cfg.set("models", ["cfg/model", "cfg/unlisted"])
    bot = make_bot(cfg, store, signal, mock_http(ROWS))
    out = await in_group(bot, "@sigbot /model")
    assert "1. cfg/model — tools · sees images · free text" in out  # hit: labelled with catalogue facts
    assert "2. cfg/unlisted\n" in out or out.count("cfg/unlisted") == 1  # no hit: the original bare syntax
    assert "2. cfg/unlisted —" not in out


async def test_opted_out_relist_clears_menu_and_configured_picks_work(store, signal):
    cfg = or_cfg(store, model="cfg/model")
    cfg.set("models", ["cfg/model", "cfg/other"])
    bot = make_bot(cfg, store, signal, mock_http(ROWS))
    await in_group(bot, "@sigbot /model")  # dynamic listing writes the menu
    assert store.read_chat_setting("G==", "_meta.model_menu") is not None
    cfg.set("offer_free_models", False)
    out = await in_group(bot, "@sigbot /model")  # re-listing configured-only clears the stale menu
    assert "free OpenRouter" not in out
    assert store.read_chat_setting("G==", "_meta.model_menu") is None
    assert await in_group(bot, "@sigbot /model 2") == "replies and photos in this chat now use cfg/other"


def test_partial_or_malformed_pricing_means_unknown_never_free():
    from sigbot.checks import _explicitly_free
    assert _explicitly_free("a/x", {"pricing": {"prompt": "0"}}) is None  # completion missing
    assert _explicitly_free("a/x", {"pricing": {"completion": "0"}}) is None  # prompt missing
    assert _explicitly_free("a/x:free", {"pricing": {"prompt": "0.1"}}) is None  # incomplete, suffix can't rescue
    assert _explicitly_free("a/x", {"pricing": {"prompt": "abc", "completion": "0"}}) is None  # malformed
    assert _explicitly_free("a/x", {"pricing": {"prompt": "nan", "completion": "0"}}) is None  # non-finite
    assert _explicitly_free("a/x", {"pricing": {"prompt": "inf", "completion": "0"}}) is None
    assert _explicitly_free("a/x", {"pricing": {"prompt": "0", "completion": "0"}}) is True
    assert _explicitly_free("a/x", {"pricing": {"prompt": "0.1", "completion": "0"}}) is False
    assert _explicitly_free("a/x:free", {}) is True  # no prices at all: the suffix says it
    assert _explicitly_free("a/x:free", {"pricing": {}}) is True  # an empty object prices nothing
    assert _explicitly_free("a/x", {}) is None


async def test_partial_pricing_free_suffix_models_are_not_discovered(store):
    cfg = or_cfg(store)
    rows = [{"id": "vendor/model:free", "supported_parameters": ["tools"],
             "architecture": {"input_modalities": ["text", "image"]},
             "pricing": {"prompt": "0.0001"}}]  # incomplete pricing must defeat the :free suffix
    await refresh(cfg, mock_http(rows), state())
    assert entries(cfg) == {}
