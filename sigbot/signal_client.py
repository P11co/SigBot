from __future__ import annotations

import asyncio
import base64
import json
import logging
from collections.abc import AsyncIterator, Iterable

import httpx
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from sigbot.models import Message

log = logging.getLogger(__name__)


class SignalSendError(RuntimeError):
    """signal-api refused a send; `error` is its short error field, never the message text."""

    def __init__(self, status_code: int, error: str = ""):
        super().__init__(f"signal-api refused the send ({status_code})")
        self.status_code = status_code
        self.error = error


def group_recipient(internal_id: str) -> str:
    """REST API recipient id for a group, from the internal_id seen in incoming messages."""
    return "group." + base64.b64encode(internal_id.encode()).decode()


def recipient_for(msg: Message, chat: str) -> str:
    """Where replies (and reactions, polls) to a message go: its group, or the sender's number/UUID."""
    if msg.group_id is not None:
        return group_recipient(chat)
    return msg.sender_number or msg.sender_uuid or chat


def _timestamp(body) -> int | None:
    if isinstance(body, list):  # json-rpc mode returns one entry per send
        body = body[0] if body else {}
    ts = (body or {}).get("timestamp")
    return int(ts) if ts else None


class SignalClient:
    def __init__(self, http: httpx.AsyncClient, number: str):
        self.http = http
        self.number = number

    async def send(
        self,
        recipient: str,
        text: str,
        *,
        quote: Message | None = None,
        mentions: Iterable[tuple[int, int, str]] = (),  # (start, length, author) in UTF-16 units
        styled: bool = True,  # **bold**, *italic*, ~strike~, ||spoiler||, `mono` (see sigbot.formatting)
        attachments: Iterable[tuple[str, str, bytes]] = (),  # (content_type, filename, data)
    ) -> int | None:
        payload: dict = {"message": text, "number": self.number, "recipients": [recipient]}
        if attachments := list(attachments):
            payload["base64_attachments"] = [
                f"data:{kind};filename={name};base64,{base64.b64encode(data).decode()}" for kind, name, data in attachments
            ]
        if quote:
            payload.update(
                quote_timestamp=quote.timestamp,
                quote_author=quote.sender_number or quote.sender_uuid,
                quote_message=quote.text,
            )
        if mentions := list(mentions):
            payload["mentions"] = [{"author": a, "start": s, "length": n} for s, n, a in mentions]
        if styled:
            payload["text_mode"] = "styled"
        r = await self.http.post("/v2/send", json=payload)
        if r.is_error:
            try:
                body = r.json()
                error = str(body.get("error") or "")[:200] if isinstance(body, dict) else ""
            except ValueError:
                error = ""
            log.warning("send failed %d: %s", r.status_code, error or "<no error field>")
            raise SignalSendError(r.status_code, error)
        return _timestamp(r.json())

    async def react(self, recipient: str, emoji: str, target_author: str, timestamp: int) -> None:
        """Emoji reaction on the message (target_author: number or UUID, timestamp in ms)."""
        r = await self.http.post(
            f"/v1/reactions/{self.number}",
            json={"reaction": emoji, "recipient": recipient, "target_author": target_author, "timestamp": timestamp},
        )
        r.raise_for_status()

    async def remove_reaction(self, recipient: str, emoji: str, target_author: str, timestamp: int) -> None:
        """Take back an emoji reaction made with react (same arguments)."""
        r = await self.http.request(
            "DELETE",
            f"/v1/reactions/{self.number}",
            json={"reaction": emoji, "recipient": recipient, "target_author": target_author, "timestamp": timestamp},
        )
        r.raise_for_status()

    async def create_poll(
        self, recipient: str, question: str, answers: list[str], allow_multiple: bool = False
    ) -> int | None:
        """Send a native Signal poll; returns its timestamp (needed to close it)."""
        r = await self.http.post(
            f"/v1/polls/{self.number}",
            json={"recipient": recipient, "question": question, "answers": list(answers),
                  "allow_multiple_selections": allow_multiple},
        )
        r.raise_for_status()
        return _timestamp(r.json())

    async def close_poll(self, recipient: str, poll_timestamp: int) -> None:
        r = await self.http.request(
            "DELETE", f"/v1/polls/{self.number}", json={"recipient": recipient, "poll_timestamp": str(poll_timestamp)}
        )
        r.raise_for_status()

    async def pin(self, group: str, target_author: str, timestamp: int, *, unpin: bool = False) -> None:
        """Pin (or unpin) a message in a group; `group` is the "group.…" recipient id.
        No `duration` is sent: its meaning isn't documented (the server default applies)."""
        r = await self.http.request(
            "DELETE" if unpin else "POST",
            f"/v1/groups/{self.number}/{group}/pin-message",
            json={"target_author": target_author, "timestamp": timestamp},
        )
        r.raise_for_status()

    async def typing(self, recipient: str, on: bool = True) -> None:
        try:
            r = await self.http.request(
                "PUT" if on else "DELETE",
                f"/v1/typing-indicator/{self.number}",
                json={"recipient": recipient},
            )
            r.raise_for_status()
        except httpx.HTTPError as e:
            log.debug("typing indicator failed: %s", e)

    async def groups(self) -> list[dict]:
        """Groups the bot is in: [{"internal_id", "name", "members"}], members as UUIDs or numbers."""
        r = await self.http.get(f"/v1/groups/{self.number}")
        r.raise_for_status()
        return [
            {"internal_id": g.get("internal_id"), "name": g.get("name") or "", "members": g.get("members") or []}
            for g in r.json()
        ]

    async def group_member_names(self, internal_id: str) -> dict[str, tuple[str, str]]:
        """Group members (UUID, or number for accounts without one) -> (given name, last name),
        for members whose Signal profile name is known."""
        group = next((g for g in await self.groups() if g["internal_id"] == internal_id), None)
        if group is None:
            return {}
        r = await self.http.get(f"/v1/contacts/{self.number}", params={"all_recipients": "true"})
        r.raise_for_status()
        names = {}
        for c in r.json():
            profile = c.get("profile") or {}
            given = profile.get("given_name") or c.get("name") or ""
            if given:
                for key in (c.get("uuid"), c.get("number")):
                    if key:
                        names[key] = (given, profile.get("lastname") or "")
        return {m: names[m] for m in group["members"] if m in names}

    async def attachment(self, attachment_id: str) -> bytes:
        r = await self.http.get(f"/v1/attachments/{attachment_id}")
        r.raise_for_status()
        return r.content

    async def receive(self) -> AsyncIterator[dict]:
        """Yield raw receive events forever, reconnecting with backoff."""
        base = str(self.http.base_url).rstrip("/").replace("http", "ws", 1)
        url = f"{base}/v1/receive/{self.number}"
        delay = 1
        while True:
            try:
                async with connect(url, max_size=None) as ws:
                    log.info("connected to signal-api")
                    delay = 1
                    async for raw in ws:
                        try:
                            yield json.loads(raw)
                        except json.JSONDecodeError:
                            log.warning("unparseable event (%d bytes)", len(raw))
            except (OSError, WebSocketException) as e:
                log.warning("signal-api connection lost (%s); retrying in %ss", e, delay)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)
