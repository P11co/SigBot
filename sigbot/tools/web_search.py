from __future__ import annotations

import logging
import re

import httpx

from sigbot.tools import Tool, ToolContext

log = logging.getLogger(__name__)

MAX_RESULTS = 5
# Quota / auth refusals (Tavily: 432 plan limit, 433 pay-as-you-go limit): switch to the next key.
# Anything else (5xx, timeouts) is raised as is and doesn't switch keys.
REFUSED = {401, 403, 429, 432, 433}
OUT_OF_QUOTA = "web search is out of quota right now"


async def _tavily(http: httpx.AsyncClient, key: str, query: str) -> list[tuple[str, str, str]]:
    r = await http.post(
        "https://api.tavily.com/search",
        json={"query": query, "max_results": MAX_RESULTS},
        headers={"Authorization": f"Bearer {key}"},
    )
    r.raise_for_status()
    return [(i.get("title", ""), i.get("url", ""), i.get("content", "")) for i in r.json().get("results", [])]


async def _brave(http: httpx.AsyncClient, key: str, query: str) -> list[tuple[str, str, str]]:
    r = await http.get(
        "https://api.search.brave.com/res/v1/web/search",
        params={"q": query, "count": MAX_RESULTS},
        headers={"X-Subscription-Token": key, "Accept": "application/json"},
    )
    r.raise_for_status()
    results = r.json().get("web", {}).get("results", [])
    return [(i.get("title", ""), i.get("url", ""), re.sub(r"<[^>]+>", "", i.get("description", ""))) for i in results]


PROVIDERS = {"tavily": _tavily, "brave": _brave}


def search_provider_in_use(provider: str, keys) -> str:
    """The provider web search runs on, or "" when search isn't configured (no known provider or no keys)."""
    return provider if provider in PROVIDERS and keys else ""


def web_search_tool(cfg, http: httpx.AsyncClient) -> Tool:
    """Registered only when search is configured at startup (sigbot.main), so the prompt never claims a
    search it can't run. Provider and keys are still read live at call time, so key rotation needs no
    restart, and a later misconfiguration degrades into honest tool results rather than a crash."""
    refused: set[int] = set()  # indexes of keys refused so far; skipped for the rest of the process

    async def web_search(ctx: ToolContext, args: dict) -> str:
        keys = list(cfg.search_api_keys)
        if not keys:
            return "web search is not configured on this deployment (no search_api_keys)"
        provider = cfg.search_provider
        search = PROVIDERS.get(provider or "")
        if search is None:
            return (f"web search is not configured on this deployment "
                    f"(search_provider {provider!r} — pick one of: {', '.join(PROVIDERS)})")
        for i, key in enumerate(keys):
            if i in refused:
                continue
            try:
                items = await search(http, key, args["query"])
            except httpx.HTTPStatusError as e:
                if e.response.status_code not in REFUSED:
                    raise
                refused.add(i)
                left = len(keys) > len(refused)
                # keys are named by position only, never by value
                log.warning("web_search: key %d refused (HTTP %d), %s", i + 1, e.response.status_code,
                            "trying next" if left else "no keys left")
                continue
            return _format(items)
        return OUT_OF_QUOTA

    return Tool(
        "web_search",
        "Search the web for current or factual information (news, opening hours, scores, prices, weather, facts "
        "you're unsure of). Mention the source when it matters.",
        {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
        web_search,
    )


def _format(items: list[tuple[str, str, str]]) -> str:
    if not items:
        return "no results"
    return "\n\n".join(f"{title}\n{url}\n{snippet[:500]}" for title, url, snippet in items[:MAX_RESULTS])
