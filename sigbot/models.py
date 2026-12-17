"""Plain data types for chat messages. Signal's JSON shape is only known in this file."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class Attachment:
    id: str
    content_type: str
    filename: str | None = None
    is_voice_note: bool = False

    @property
    def is_image(self) -> bool:
        return self.content_type.startswith("image/")


@dataclass(frozen=True)
class Mention:
    uuid: str | None
    number: str | None
    start: int  # UTF-16 code units
    length: int


@dataclass(frozen=True)
class Quote:
    timestamp: int
    author_uuid: str | None
    author_number: str | None
    text: str


@dataclass(frozen=True)
class Message:
    timestamp: int
    sender_uuid: str | None
    sender_number: str | None
    sender_name: str
    text: str
    group_id: str | None = None  # group internal_id; None for a direct message
    mentions: tuple[Mention, ...] = ()
    quote: Quote | None = None
    attachments: tuple[Attachment, ...] = ()
    previews: tuple[Preview, ...] = ()
    expires_in: int = 0  # the chat-wide disappearing timer in effect when sent; display-only: nothing is deleted

    @property
    def sender(self) -> str:
        """Stable id for the sender: UUID when known, else phone number."""
        return self.sender_uuid or self.sender_number or "unknown"


def _attachment(raw: dict) -> Attachment:
    return Attachment(
        id=raw["id"],
        content_type=raw.get("contentType", ""),
        filename=raw.get("filename"),
        is_voice_note=bool(raw.get("isVoiceNote", False)),
    )


def _message(data: dict, env: dict) -> Message:
    text = data.get("message") or ""
    if not text and data.get("contacts"):
        text = "[contact card]"
    attachments = tuple(_attachment(a) for a in data.get("attachments") or [] if a.get("id"))
    if sticker := data.get("sticker"):
        # signal-cli exposes only the pack/sticker id, not the sticker image itself.
        attachments += (Attachment(
            id=f"sticker:{sticker.get('packId', '')}:{sticker.get('stickerId', '')}",
            content_type="application/x-signal-sticker",
            filename=f"sticker-{sticker.get('stickerId', '')}",
        ),)

    quote = None
    if q := data.get("quote"):
        raw_id = q.get("id")
        quote = Quote(
            timestamp=int(raw_id) if raw_id else 0,
            author_uuid=q.get("authorUuid"),
            author_number=q.get("authorNumber"),
            text=q.get("text") or "",
        )

    return Message(
        timestamp=data.get("timestamp") or env.get("timestamp", 0),
        sender_uuid=env.get("sourceUuid"),
        sender_number=env.get("sourceNumber"),
        sender_name=env.get("sourceName") or "",
        text=text,
        group_id=(data.get("groupInfo") or {}).get("groupId"),
        mentions=tuple(
            Mention(m.get("uuid"), m.get("number"), m.get("start", 0), m.get("length", 1))
            for m in data.get("mentions") or []
        ),
        quote=quote,
        attachments=attachments,
        expires_in=int(data.get("expiresInSeconds") or 0),
        previews=tuple(
            Preview(p.get("url") or "", p.get("title") or "", p.get("description") or "")
            for p in data.get("previews") or [] if p.get("url")
        ),
    )


def _chat(data: dict, env: dict) -> str:
    return (data.get("groupInfo") or {}).get("groupId") or env.get("sourceUuid") or env.get("sourceNumber") or "unknown"


def _actor(env: dict) -> str:
    return env.get("sourceUuid") or env.get("sourceNumber") or "unknown"


def parse_envelope(raw: dict) -> Event | None:
    """Turn one receive event into a Message/feedback event, or None when it carries no chat content."""
    env = raw.get("envelope") or {}

    if edit := env.get("editMessage"):
        data = edit.get("dataMessage") or {}
        msg = _message(data, env)
        if not msg.text and not msg.attachments:
            return None
        return Edit(chat=_chat(data, env), target_ts=edit.get("targetSentTimestamp", 0),
                    author=_actor(env), message=msg)

    data = env.get("dataMessage")
    if not data or data.get("viewOnce"):
        return None
    chat, actor = _chat(data, env), _actor(env)
    ts = data.get("timestamp") or env.get("timestamp", 0)

    if reaction := data.get("reaction"):
        target = reaction.get("targetAuthorUuid") or reaction.get("targetAuthor") or ""
        return Reaction(chat=chat, target_ts=reaction.get("targetSentTimestamp", 0), target_author=target,
                        reactor=actor, emoji=reaction.get("emoji") or "", removed=bool(reaction.get("isRemove")), ts=ts)

    if deletion := data.get("remoteDelete"):
        return Deletion(chat=chat, target_ts=deletion.get("timestamp", 0), author=actor)

    if poll := data.get("pollCreate"):
        return PollEvent("create", chat, ts, actor, ts, question=poll.get("question") or "",
                         options=tuple(str(o) for o in poll.get("options") or []),
                         allow_multiple=bool(poll.get("allowMultiple")), actor_name=env.get("sourceName") or "")

    if vote := data.get("pollVote"):
        # pollVote.author* is the poll's author/target; the voter is the envelope source.
        return PollEvent("vote", chat, vote.get("targetSentTimestamp", 0), actor, ts,
                         votes=tuple(int(i) for i in vote.get("optionIndexes") or []))

    if end := data.get("pollTerminate"):
        return PollEvent("end", chat, end.get("targetSentTimestamp", 0), actor, ts)

    msg = _message(data, env)
    if not msg.text and not msg.attachments:
        return None
    return msg


@dataclass(frozen=True)
class Preview:
    url: str
    title: str = ""
    description: str = ""


@dataclass(frozen=True)
class Reaction:
    chat: str
    target_ts: int
    target_author: str
    reactor: str
    emoji: str
    removed: bool
    ts: int


@dataclass(frozen=True)
class Deletion:
    chat: str
    target_ts: int
    author: str


@dataclass(frozen=True)
class Edit:
    chat: str
    target_ts: int
    author: str
    message: Message


@dataclass(frozen=True)
class PollEvent:
    kind: str  # "create", "vote" or "end"
    chat: str
    poll_ts: int
    actor: str
    ts: int
    question: str = ""
    options: tuple[str, ...] = ()
    votes: tuple[int, ...] = ()
    allow_multiple: bool = False
    actor_name: str = ""


Event = Message | Reaction | Deletion | Edit | PollEvent


def render_mentions(text: str, mentions: tuple[Mention, ...], name_for: Callable[[Mention], str]) -> str:
    """Replace Signal's mention placeholders with '@Name'."""
    units = text.encode("utf-16-le")
    for m in sorted(mentions, key=lambda m: m.start, reverse=True):
        a, b = m.start * 2, (m.start + m.length) * 2
        units = units[:a] + f"@{name_for(m)}".encode("utf-16-le") + units[b:]
    return units.decode("utf-16-le")


def utf16_len(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2
