"""read_link: open a page whose URL a human posted in this chat, through Tavily Extract."""
from __future__ import annotations

import ipaddress
import logging
import re
import socket
import time
from collections.abc import Callable
from urllib.parse import urlsplit

import httpx

from sigbot.store import Store
from sigbot.tools import Tool, ToolContext
from sigbot.tools.web_search import REFUSED

log = logging.getLogger(__name__)

MAX_LINK_CHARS = 20_000
MAX_SCAN = 2_000  # latest human messages looked through for the URL
CACHE_SECONDS = 24 * 3600
KEY_COOLDOWN = 60  # seconds after a quota/auth refusal before that key is tried again
NOT_POSTED = "error: I can only open links someone posted in this chat"
UNREADABLE = "the page couldn't be read (blocked or needs a login)"
TIMED_OUT = "that link timed out"
OUT_OF_QUOTA = "the page couldn't be read right now (out of quota)"
NOT_CONFIGURED = ("link reading is not configured on this deployment right now "
                  "(it needs link_reader and search_provider both set to tavily)")

URL_RE = re.compile(r"https?://[^\s<>\"'`]+", re.IGNORECASE)


def normalize_url(url: str) -> str:
    """The URL without punctuation that was part of the sentence around it, not of the URL."""
    url = url.strip()
    while url and url[-1] in ".,;:!?":
        url = url[:-1]
    pairs = (("(", ")"), ("[", "]"), ("{", "}"))
    changed = True
    while changed:
        changed = False
        for opening, closing in pairs:
            if url.endswith(closing) and url.count(closing) > url.count(opening):
                url = url[:-1]
                changed = True
    return url


def extract_urls(text: str) -> list[str]:
    """HTTP(S) URLs in text, deduplicated in order, with trailing sentence punctuation removed."""
    return list(dict.fromkeys(normalize_url(m.group(0)) for m in URL_RE.finditer(text or "")))


def _safe(url: str) -> bool:
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        return False
    host = parsed.hostname.rstrip(".").lower()
    if host == "localhost" or host.endswith(".local") or host.endswith(".internal"):
        return False
    try:
        ipaddress.ip_address(host)
        return False
    except ValueError:
        pass
    if "%" in host:
        return False
    try:  # decimal/octal/hex IPv4 literals that ipaddress doesn't accept
        socket.inet_aton(host)
        return False
    except OSError:
        return True


def posted_in_chat(store: Store, chat: str, url: str) -> bool:
    """Whether the exact normalized URL appears in a human message in this chat."""
    return any(url in extract_urls(text) for text in store.human_texts(chat, MAX_SCAN))


def _cut(text: str) -> str:
    if len(text) <= MAX_LINK_CHARS:
        return text
    return f"{text[:MAX_LINK_CHARS]}\n[… cut here: only the first {MAX_LINK_CHARS} characters are included]"


def _format(url: str, title: str, text: str) -> str:
    return f"{title}\n{url}\n{text}" if title else f"{url}\n{text}"


def read_link_tool(store: Store, cfg, http: httpx.AsyncClient,
                   clock: Callable[[], float] = time.time) -> Tool:
    # settings and keys resolve per call — live settings reads, so key rotation never needs a restart
    refused: dict[int, float] = {}  # key index -> when it was refused; retried after KEY_COOLDOWN

    async def extract(key: str, url: str) -> dict:
        r = await http.post(
            "https://api.tavily.com/extract",
            json={"urls": [url]},
            headers={"Authorization": f"Bearer {key}"},
        )
        r.raise_for_status()
        return r.json()

    async def read_link(ctx: ToolContext, args: dict) -> str:
        # The tool is built at startup, but link_reader and search_provider are live settings: check both
        # on every call so a URL and a key never go to Tavily once either says otherwise (and /privacy,
        # which reads the same settings, stays true).
        if cfg.link_reader != "tavily" or cfg.search_provider != "tavily":
            return NOT_CONFIGURED
        url = normalize_url((args.get("url") or "").strip())
        if not _safe(url):
            return "error: I can't open that link"
        if not posted_in_chat(store, ctx.chat, url):
            return NOT_POSTED
        if cached := store.link_text(url, CACHE_SECONDS):
            return _format(url, cached["title"], cached["text"])

        keys = list(cfg.search_api_keys)
        for i, key in enumerate(keys):
            if i in refused:
                if clock() - refused[i] < KEY_COOLDOWN:
                    continue
                del refused[i]
            try:
                payload = await extract(key, url)
            except httpx.TimeoutException:
                return TIMED_OUT
            except httpx.HTTPStatusError as e:
                if e.response.status_code not in REFUSED:
                    return UNREADABLE
                refused[i] = clock()
                left = len(keys) > len(refused)
                log.warning("read_link: key %d refused (HTTP %d), %s", i + 1, e.response.status_code,
                            "trying next" if left else "no keys left")
                continue
            except (httpx.HTTPError, ValueError):
                return UNREADABLE

            results = payload.get("results") or []
            if results and (text := (results[0].get("raw_content") or "").strip()):
                title = results[0].get("title") or ""
                text = _cut(text)
                store.set_link_text(url, text, title)
                return _format(url, title, text)
            return UNREADABLE
        return OUT_OF_QUOTA

    return Tool(
        "read_link",
        "Open a link someone posted in this chat and read the page text. Only use URLs that appear in the chat; "
        "never invent or guess one.",
        {
            "type": "object",
            "properties": {"url": {"type": "string", "description": "the exact URL from the chat"}},
            "required": ["url"],
        },
        read_link,
    )
