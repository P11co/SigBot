import json
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
import pytest

from sigbot.models import Attachment
from sigbot.store import Store
from sigbot.tools import ToolContext, ToolRegistry
from sigbot.tools.read_link import extract_urls, read_link_tool


def link_cfg(keys, link_reader="tavily", search_provider="tavily"):
    from types import SimpleNamespace
    return SimpleNamespace(search_api_keys=[keys] if isinstance(keys, str) else list(keys),
                           link_reader=link_reader, search_provider=search_provider)

NOW = datetime(2026, 10, 30, 18, 0, tzinfo=ZoneInfo("Asia/Seoul"))
CTX = ToolContext("G==", "uuid-alice", "Alice", NOW, is_group=True)
URL = "https://example.com/news/article"


def post(store, text, chat="G==", is_bot=False):
    store.add_message(ts=1000, chat=chat, sender="uuid-bob", sender_name="Bob", text=text, is_bot=is_bot)


def client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def extract_client(payload, seen):
    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=payload)
    return client(handler)


async def run(tools, url=URL):
    return await tools.run("read_link", json.dumps({"url": url}), CTX)


async def test_url_not_in_the_chat_is_refused_without_http(store):
    seen = []
    http = extract_client({"results": [{"raw_content": "text"}]}, seen)
    tools = ToolRegistry([read_link_tool(store, link_cfg("KEY"), http)])
    out = await run(tools)
    assert out == "error: I can only open links someone posted in this chat"
    assert seen == []


async def test_url_in_another_chat_is_refused(store):
    post(store, f"look {URL}", chat="OTHER")
    seen = []
    http = extract_client({"results": [{"raw_content": "text"}]}, seen)
    out = await run(ToolRegistry([read_link_tool(store, link_cfg("KEY"), http)]))
    assert "only open links someone posted in this chat" in out and seen == []


@pytest.mark.parametrize("url", [
    "http://127.0.0.1",
    "http://10.0.0.1",
    "http://2130706433",
    "http://printer.local",
    "file:///etc/passwd",
    "ftp://example.com/file",
])
async def test_unsafe_schemes_hosts_and_ip_literals_are_refused(store, url):
    post(store, f"look {url}")
    seen = []
    http = extract_client({"results": [{"raw_content": "text"}]}, seen)
    out = await run(ToolRegistry([read_link_tool(store, link_cfg("KEY"), http)]), url)
    assert out == "error: I can't open that link" and seen == []


async def test_tavily_success_and_exact_request(store):
    post(store, f"what about {URL}?")
    seen = []
    payload = {"results": [{"title": "Article", "raw_content": "the whole page"}], "failed_results": []}
    http = extract_client(payload, seen)
    out = await run(ToolRegistry([read_link_tool(store, link_cfg("KEY"), http)]))

    assert out == f"Article\n{URL}\nthe whole page"
    assert len(seen) == 1
    assert seen[0].url == "https://api.tavily.com/extract"
    assert seen[0].headers["authorization"] == "Bearer KEY"
    assert json.loads(seen[0].content) == {"urls": [URL]}


async def test_trailing_sentence_punctuation_is_normalized(store):
    post(store, f"look at this: {URL}).")
    seen = []
    http = extract_client({"results": [{"raw_content": "text"}]}, seen)
    out = await run(ToolRegistry([read_link_tool(store, link_cfg("KEY"), http)]), URL + ").")
    assert out.endswith("\ntext") and len(seen) == 1


async def test_failed_results_says_blocked_or_login(store):
    post(store, URL)
    http = extract_client({"results": [], "failed_results": [{"url": URL, "error": "blocked"}]}, [])
    out = await run(ToolRegistry([read_link_tool(store, link_cfg("KEY"), http)]))
    assert out == "the page couldn't be read (blocked or needs a login)"


async def test_429_falls_back_to_the_next_key(store):
    post(store, URL)
    seen = []

    def handler(request):
        key = request.headers["authorization"].removeprefix("Bearer ")
        seen.append(key)
        if key == "A":
            return httpx.Response(429, json={})
        return httpx.Response(200, json={"results": [{"raw_content": "page"}]})

    out = await run(ToolRegistry([read_link_tool(store, link_cfg(["A", "B"]), client(handler))]))
    assert out.endswith("\npage") and seen == ["A", "B"]


async def test_refused_key_is_retried_after_a_cooldown(store):
    post(store, URL)
    seen = []

    def handler(request):
        key = request.headers["authorization"].removeprefix("Bearer ")
        seen.append(key)
        if key == "A" and seen.count("A") == 1:
            return httpx.Response(429, json={})
        return httpx.Response(200, json={"results": [{"raw_content": key}]})

    now = [1000.0]
    tools = ToolRegistry([read_link_tool(store, link_cfg(["A", "B"]), client(handler), clock=lambda: now[0])])
    await run(tools)
    now[0] += 61
    store.db.execute("DELETE FROM link_texts")  # make the second call fetch again
    store.db.commit()
    await run(tools)
    assert seen == ["A", "B", "A"]


async def test_timeout_gets_the_short_reason(store):
    post(store, URL)

    def handler(request):
        raise httpx.TimeoutException("slow")

    out = await run(ToolRegistry([read_link_tool(store, link_cfg("KEY"), client(handler))]))
    assert out == "that link timed out"


async def test_long_pages_are_cut_with_a_note(store):
    post(store, URL)
    text = "x" * 20_500
    http = extract_client({"results": [{"raw_content": text}]}, [])
    out = await run(ToolRegistry([read_link_tool(store, link_cfg("KEY"), http)]))
    assert "only the first 20000 characters are included" in out
    assert len(out.splitlines()[-1]) < 100 and len(out) < 21_000


async def test_success_is_cached_for_24_hours(store):
    post(store, URL)
    seen = []
    http = extract_client({"results": [{"title": "T", "raw_content": "cached page"}]}, seen)
    tools = ToolRegistry([read_link_tool(store, link_cfg("KEY"), http)])
    first = await run(tools)
    second = await run(tools)
    assert first == second and len(seen) == 1
    assert store.link_text(URL)["text"] == "cached page"


@pytest.mark.parametrize("changed", [{"search_provider": "brave"}, {"link_reader": "off"}])
async def test_nothing_is_sent_once_link_reading_is_switched_away_from_tavily_at_runtime(store, changed):
    """The tool is built at startup, but its settings are live: after search moves to another provider,
    or link reading is turned off, neither the URL nor a key reaches Tavily, matching what /privacy says."""
    from fakes import make_cfg

    from sigbot.disclosure import privacy_text

    post(store, f"look {URL}")
    cfg = make_cfg(store, search_provider="tavily", search_api_keys=["tvly-key"], link_reader="tavily")
    assert "links I'm asked to read" in privacy_text(cfg, store, "G==", is_group=True)
    seen = []
    tools = ToolRegistry([read_link_tool(store, cfg, extract_client({"results": [{"raw_content": "text"}]}, seen))])
    for key, value in changed.items():
        cfg.set(key, value)
    cfg.set("search_api_keys", ["BSA-brave"])
    out = await run(tools)
    assert "not configured" in out and seen == []
    assert "links I'm asked to read" not in privacy_text(cfg, store, "G==", is_group=True)


async def test_bot_posted_links_do_not_count(store):
    post(store, URL, is_bot=True)
    seen = []
    http = extract_client({"results": [{"raw_content": "text"}]}, seen)
    out = await run(ToolRegistry([read_link_tool(store, link_cfg("KEY"), http)]))
    assert "only open links" in out and seen == []


def test_extract_urls_strips_sentence_punctuation_but_keeps_balanced_parentheses():
    wiki = "https://en.wikipedia.org/wiki/Signal_(software)"
    assert extract_urls(f"see {wiki}, and https://a.test/x).") == [wiki, "https://a.test/x"]
