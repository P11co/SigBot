import json
from datetime import datetime

import httpx
import pytest

from sigbot.tools import ToolContext, ToolRegistry
from sigbot.tools.web_search import web_search_tool


def search_cfg(provider, keys):
    from types import SimpleNamespace
    return SimpleNamespace(search_provider=provider,
                           search_api_keys=[keys] if isinstance(keys, str) else list(keys))

CTX = ToolContext("G==", "uuid-alice", "Alice", datetime(2026, 10, 28))


def http_returning(payload, seen):
    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=payload)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_tavily():
    seen = []
    http = http_returning({"results": [{"title": "T", "url": "https://a", "content": "snippet"}]}, seen)
    out = await ToolRegistry([web_search_tool(search_cfg("tavily", "KEY"), http)]).run("web_search", '{"query": "q"}', CTX)
    assert out == "T\nhttps://a\nsnippet"
    assert seen[0].url == "https://api.tavily.com/search"
    assert seen[0].headers["authorization"] == "Bearer KEY"
    assert json.loads(seen[0].content)["query"] == "q"


async def test_brave_strips_html():
    seen = []
    http = http_returning(
        {"web": {"results": [{"title": "T", "url": "https://b", "description": "<strong>bold</strong> text"}]}}, seen
    )
    out = await ToolRegistry([web_search_tool(search_cfg("brave", "KEY"), http)]).run("web_search", '{"query": "q"}', CTX)
    assert out == "T\nhttps://b\nbold text"
    assert seen[0].url.host == "api.search.brave.com"
    assert seen[0].headers["x-subscription-token"] == "KEY"


async def test_no_results():
    http = http_returning({"results": []}, [])
    out = await ToolRegistry([web_search_tool(search_cfg("tavily", "K"), http)]).run("web_search", '{"query": "q"}', CTX)
    assert out == "no results"


def http_by_key(statuses, seen):
    """Tavily stand-in: answers by the key's HTTP status in `statuses` (200 = one result)."""
    def handler(request):
        key = request.headers["authorization"].removeprefix("Bearer ")
        seen.append(key)
        status = statuses[key]
        if status != 200:
            return httpx.Response(status, json={"detail": "nope"})
        return httpx.Response(200, json={"results": [{"title": key, "url": "https://a", "content": "s"}]})

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_refused_key_falls_back_to_the_next_and_is_skipped_afterwards(caplog):
    seen = []
    http = http_by_key({"SECRET-ONE": 432, "SECRET-TWO": 200}, seen)
    tools = ToolRegistry([web_search_tool(search_cfg("tavily", ["SECRET-ONE", "SECRET-TWO"]), http)])
    with caplog.at_level("DEBUG"):
        first = await tools.run("web_search", '{"query": "q"}', CTX)
        second = await tools.run("web_search", '{"query": "q2"}', CTX)
    assert first.startswith("SECRET-TWO\n") and second.startswith("SECRET-TWO\n")
    assert seen == ["SECRET-ONE", "SECRET-TWO", "SECRET-TWO"]  # key 1 not tried again
    assert any("key 1 refused (HTTP 432)" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("status", [401, 403, 429, 432, 433])
async def test_every_quota_or_auth_status_switches_keys(status):
    seen = []
    http = http_by_key({"A": status, "B": 200}, seen)
    out = await ToolRegistry([web_search_tool(search_cfg("tavily", ["A", "B"]), http)]).run("web_search", '{"query": "q"}', CTX)
    assert out.startswith("B\n")
    assert seen == ["A", "B"]


async def test_server_error_does_not_switch_keys():
    seen = []
    http = http_by_key({"A": 503, "B": 200}, seen)
    tools = ToolRegistry([web_search_tool(search_cfg("tavily", ["A", "B"]), http)])
    out = await tools.run("web_search", '{"query": "q"}', CTX)
    assert out.startswith("error:")
    assert seen == ["A"]
    await tools.run("web_search", '{"query": "q"}', CTX)
    assert seen == ["A", "A"]  # key 1 is still in use


async def test_all_keys_refused_says_out_of_quota_and_never_logs_key_values(caplog):
    seen = []
    http = http_by_key({"SECRET-ONE": 429, "SECRET-TWO": 401}, seen)
    tools = ToolRegistry([web_search_tool(search_cfg("tavily", ["SECRET-ONE", "SECRET-TWO"]), http)])
    with caplog.at_level("DEBUG"):
        out = await tools.run("web_search", '{"query": "q"}', CTX)
        again = await tools.run("web_search", '{"query": "q"}', CTX)
    assert out == again == "web search is out of quota right now"
    assert seen == ["SECRET-ONE", "SECRET-TWO"]  # no requests once every key is refused
    logged = " ".join(r.getMessage() + str(r.args) for r in caplog.records)
    assert "key 1" in logged and "key 2" in logged
    assert "SECRET" not in logged


async def test_brave_falls_back_too():
    seen = []

    def handler(request):
        key = request.headers["x-subscription-token"]
        seen.append(key)
        if key == "A":
            return httpx.Response(429)
        return httpx.Response(200, json={"web": {"results": [{"title": "T", "url": "https://b", "description": "d"}]}})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    out = await ToolRegistry([web_search_tool(search_cfg("brave", ["A", "B"]), http)]).run("web_search", '{"query": "q"}', CTX)
    assert out == "T\nhttps://b\nd"
    assert seen == ["A", "B"]
