"""Redacted raw-event capture for learning Signal's real JSON shapes."""
from __future__ import annotations

import json
import logging
import os
import re
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
DIGIT_RUN_RE = re.compile(r"\d{8,}")
KIND_SAFE_RE = re.compile(r"[^A-Za-z0-9_.-]+")

TEXT_KEYS = {"message", "text", "question", "body", "caption", "note"}
NAME_KEYS = {"name", "sourceName", "profileName", "givenName", "familyName"}
PREVIEW_KEYS = {"url", "title", "description"}
SECRETISH_KEYS = {"key", "packKey", "digest"}
ATTACHMENT_KEPT_KEYS = {"id", "contentType", "size", "width", "height", "flags"}
SAFE_METADATA_KEYS = {"type", "contentType", "emoji"}


class Redactor:
    """One redaction pass over one event, so repeated ids get the same placeholder within that file."""

    def __init__(self) -> None:
        self._phones: dict[str, str] = {}
        self._uuids: dict[str, str] = {}
        self._groups: dict[str, str] = {}

    def phone(self, value: str) -> str:
        digits = re.sub(r"\D", "", value) or value
        if digits not in self._phones:
            self._phones[digits] = f"<phone-{len(self._phones) + 1}>"
        return self._phones[digits]

    def uuid(self, value: str) -> str:
        key = value.lower()
        if key not in self._uuids:
            self._uuids[key] = f"uuid-{len(self._uuids) + 1}"
        return self._uuids[key]

    def group(self, value: str) -> str:
        if value not in self._groups:
            self._groups[value] = f"group-{len(self._groups) + 1}"
        return self._groups[value]

    def redact(self, value: Any, path: tuple[str, ...] = ()) -> Any:
        if isinstance(value, dict):
            attachment = self._looks_like_attachment(value)
            return {key: self._entry(key, child, path, attachment) for key, child in value.items()}
        if isinstance(value, list):
            return [self._list_item(child, path) for child in value]
        return value

    def _list_item(self, value: Any, path: tuple[str, ...]) -> Any:
        if isinstance(value, (dict, list)):
            return self.redact(value, path)
        if not isinstance(value, str):
            return value
        if UUID_RE.fullmatch(value):
            return self.uuid(value)
        if self._looks_like_phone(path[-1] if path else "", value):
            return self.phone(value)
        return value if value == "" else "<redacted>"

    def _entry(self, key: str, value: Any, path: tuple[str, ...], in_attachment: bool = False) -> Any:
        key_path = (*path, key)
        if isinstance(value, (dict, list)):
            return self.redact(value, key_path)
        if not isinstance(value, str):
            return value
        if self._is_timestamp(key, path):
            return value
        if key in TEXT_KEYS:
            return value if value == "" else f"<text {len(value)} chars>"
        if "previews" in path and key in PREVIEW_KEYS:
            return value if value == "" else "<redacted>"
        if key in NAME_KEYS:
            return value if value == "" else "<name>"
        if key in SECRETISH_KEYS:
            return value if value == "" else "<redacted>"
        if key == "filename":
            return value if value == "" else "<filename>"
        if self._is_group_key(key):
            return self.group(value) if value else value
        if self._is_kept_attachment_metadata(key, path, in_attachment):
            return value
        if self._looks_like_phone(key, value):
            return self.phone(value)
        if UUID_RE.fullmatch(value) or (key.lower().endswith("uuid") and value):
            return self.uuid(value)
        if key in SAFE_METADATA_KEYS:
            return DIGIT_RUN_RE.sub(lambda match: self.phone(match.group()), value)
        return value if value == "" else "<redacted>"

    @staticmethod
    def _is_timestamp(key: str, path: tuple[str, ...]) -> bool:
        # quote.id is also a Signal sent-timestamp, just with a shorter name.
        return key.lower().endswith("timestamp") or key == "ts" or (key == "id" and "quote" in path)

    @staticmethod
    def _is_group_key(key: str) -> bool:
        lower = key.lower()
        return lower == "group" or lower.endswith("groupid") or lower.endswith("group_id")

    @staticmethod
    def _looks_like_attachment(value: dict[str, Any]) -> bool:
        return isinstance(value.get("id"), str) and any(key in value for key in ("contentType", "size", "filename"))

    @staticmethod
    def _is_kept_attachment_metadata(key: str, path: tuple[str, ...], in_attachment: bool) -> bool:
        return key in ATTACHMENT_KEPT_KEYS and (in_attachment or "attachments" in path)

    @staticmethod
    def _looks_like_phone(key: str, value: str) -> bool:
        digits = re.sub(r"\D", "", value)
        if len(digits) < 8:
            return False
        lower = key.lower()
        if lower == "account" or lower.endswith("number") or lower.endswith("phone"):
            return True
        return value.startswith("+") and len(digits) <= 15


def redact_event(event: Mapping[str, Any]) -> dict[str, Any]:
    """A copy with contents redacted but keys and structure intact (unknown strings may be contact/poll text)."""
    return Redactor().redact(dict(event))


def chats_from_env(value: str | None) -> set[str]:
    """The comma-separated chat keys SIGBOT_DUMP_EVENTS names; empty/unset means off."""
    return {part.strip() for part in (value or "").split(",") if part.strip()}


def _find_group_id(value: Any) -> str | None:
    if isinstance(value, dict):
        for key in ("groupInfo", "typingMessage"):
            nested = value.get(key)
            if isinstance(nested, dict) and nested.get("groupId"):
                return nested["groupId"]
        for child in value.values():
            if found := _find_group_id(child):
                return found
    elif isinstance(value, list):
        for child in value:
            if found := _find_group_id(child):
                return found
    return None


def event_chat(event: Mapping[str, Any]) -> str | None:
    """The store's chat key for this raw event: group internal id, else the private sender's UUID/number."""
    env = event.get("envelope") or {}
    if not isinstance(env, dict):
        return None
    return _find_group_id(env) or env.get("sourceUuid") or env.get("sourceNumber") or env.get("source")


def event_kind(event: Mapping[str, Any]) -> str:
    """A best-guess kind from the keys signal-cli sends, for the dump filename."""
    env = event.get("envelope") or {}
    if not isinstance(env, dict):
        return "other"
    data = env.get("dataMessage") if isinstance(env.get("dataMessage"), dict) else {}
    if "reaction" in data:
        return "reaction"
    if "remoteDelete" in data:
        return "remoteDelete"
    if "editMessage" in env:
        return "editMessage"
    if "sticker" in data:
        return "sticker"
    if data.get("previews"):
        return "previews"
    for key in data:
        if key.lower().startswith("poll"):
            return key
    if data.get("attachments"):
        return "attachments"
    if data.get("message"):
        return "text"
    return "other"


def _int_or_none(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def event_timestamp(event: Mapping[str, Any]) -> int:
    """The event's own millisecond timestamp when it has one; otherwise now, only for the filename."""
    env = event.get("envelope") or {}
    if not isinstance(env, dict):
        return time.time_ns() // 1_000_000
    data = env.get("dataMessage") if isinstance(env.get("dataMessage"), dict) else {}
    edit = env.get("editMessage") if isinstance(env.get("editMessage"), dict) else {}
    edit_data = edit.get("dataMessage") if isinstance(edit.get("dataMessage"), dict) else {}
    for value in (data.get("timestamp"), edit_data.get("timestamp"), env.get("timestamp")):
        if ts := _int_or_none(value):
            return ts
    return time.time_ns() // 1_000_000


class EventDumper:
    """Writes redacted raw events for explicitly selected chats; everything else is left alone."""

    def __init__(self, chats: set[str], directory: Path) -> None:
        self.chats = set(chats)
        self.directory = directory

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None, directory: Path | None = None) -> EventDumper:
        env = os.environ if environ is None else environ
        return cls(chats_from_env(env.get("SIGBOT_DUMP_EVENTS")), directory or Path("data/events"))

    def write(self, event: Mapping[str, Any]) -> bool:
        """Dump one raw event if it belongs to a selected chat. Never let capture break receiving."""
        if not self.chats or event_chat(event) not in self.chats:
            return False
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            kind = KIND_SAFE_RE.sub("_", event_kind(event)).strip("._") or "other"
            path = self.directory / f"{event_timestamp(event)}-{kind}.json"
            text = json.dumps(redact_event(event), ensure_ascii=False, indent=2, sort_keys=True) + "\n"
            path.write_text(text, encoding="utf-8")
        except Exception as e:
            log.warning("event dump failed (%s)", type(e).__name__)
            return False
        return True
