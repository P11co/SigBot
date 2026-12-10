"""Pure view-model helpers for the terminal settings screen.

No UI imports live here: the screen draws what these functions return, and tests can inspect the
same data directly. Secret values are never returned — only counts and masked display strings.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from sigbot.setting_cmds import GROUPS, RESTART_KEYS, WriteResult, compact, render_secret, reset_value, write_value
from sigbot.settings import DEFINITIONS, Definition, Settings


@dataclass(frozen=True)
class SettingRow:
    key: str
    kind: str
    display: str
    is_default: bool
    secret: bool
    restart: bool
    description: str


@dataclass(frozen=True)
class SettingGroup:
    label: str
    rows: list[SettingRow]


def _kind_name(definition: Definition) -> str:
    return definition.kind.__name__


def row_for(settings: Settings, key: str) -> SettingRow:
    """One deployment/layered setting as the screen shows it, with secrets masked."""
    definition = DEFINITIONS[key]
    value = settings.get(key)
    return SettingRow(
        key=key,
        kind=_kind_name(definition),
        display=render_secret(key, value) if definition.secret else compact(value),
        is_default=value == definition.default,
        secret=definition.secret,
        restart=key in RESTART_KEYS,
        description=definition.description,
    )


def groups_for(settings: Settings) -> list[SettingGroup]:
    """The ordered deployment settings groups, using the same GROUPS table as the chat listing."""
    out: list[SettingGroup] = []
    assigned = {key for _, keys in GROUPS for key in keys}
    for label, keys in GROUPS:
        rows = [row_for(settings, key) for key in keys
                if key in DEFINITIONS and DEFINITIONS[key].scope in ("deployment", "layered")]
        if rows:
            out.append(SettingGroup(label, rows))
    rest = [key for key in sorted(DEFINITIONS)
            if key not in assigned and DEFINITIONS[key].scope in ("deployment", "layered")]
    if rest:
        out.append(SettingGroup("other", [row_for(settings, key) for key in rest]))
    return out


def detail_for(settings: Settings, key: str) -> dict[str, Any]:
    """Detail-pane data for one key. The shape is deliberately plain for simple rendering/testing."""
    if key not in DEFINITIONS:
        raise KeyError(key)
    row = row_for(settings, key)
    return row.__dict__.copy()


def filter_groups(groups: list[SettingGroup], query: str) -> list[SettingGroup]:
    """Rows whose key or description contains the query, case-insensitively."""
    query = query.strip().lower()
    if not query:
        return groups
    out = []
    for group in groups:
        rows = [row for row in group.rows if query in row.key.lower() or query in row.description.lower()]
        if rows:
            out.append(SettingGroup(group.label, rows))
    return out


def editor_text(settings: Settings, key: str) -> str:
    """Initial editor content for a non-secret setting, in the kind-specific editing form."""
    definition = DEFINITIONS[key]
    if definition.secret:
        return ""
    value = settings.get(key)
    if definition.kind is bool:
        return "on" if value else "off"
    if definition.kind is str:
        return value
    if definition.kind in (int, float):
        return str(value)
    if definition.kind is dict or definition.key == "voice_models":
        return json.dumps(value, ensure_ascii=False, indent=2)
    if definition.kind is list:
        return "\n".join(str(x) for x in value)
    return str(value)


def raw_from_editor(definition: Definition, text: str) -> str:
    """Convert editor content to the raw text `parse_value` expects for this kind.

    Ordinary lists are one item per line; each line is JSON-encoded so commas and brackets in the
    item stay literal, and an empty editor means an intentional empty list.
    """
    stripped = text.strip()
    if definition.kind is str and stripped == "":
        return '""'
    if definition.kind in (int, float, bool):
        return stripped
    if definition.kind is dict or definition.key == "voice_models":
        return stripped
    if definition.kind is list:
        return json.dumps([line.strip() for line in stripped.splitlines() if line.strip()], ensure_ascii=False)
    return stripped


def write_editor(settings: Settings, key: str, text: str) -> WriteResult:
    """Validate and save editor content through the same engine as `sigbot config set`."""
    definition = DEFINITIONS[key]
    if definition.secret:
        return WriteResult(False, f"{key}: use the masked editor")
    return write_value(settings, key, raw_from_editor(definition, text), secrets_allowed=True)


def reset_key(settings: Settings, key: str) -> WriteResult:
    """Reset one key through the shared settings engine."""
    return reset_value(settings, key)


def secret_count(settings: Settings, key: str) -> int:
    """How many entries a secret list holds, without exposing the entries."""
    value = settings.get(key)
    return len(value) if isinstance(value, list) else 0


def _write_secret_list(settings: Settings, key: str, values: list[str]) -> WriteResult:
    raw = json.dumps(values, ensure_ascii=False)
    return write_value(settings, key, raw, secrets_allowed=True)


def secret_append(settings: Settings, key: str, entry: str) -> WriteResult:
    """Append one masked typed entry to a secret list; the entry is never returned or rendered."""
    if not entry:
        return WriteResult(False, f"{key}: needs a value")
    values = list(settings.get(key))
    values.append(entry)
    return _write_secret_list(settings, key, values)


def secret_remove(settings: Settings, key: str, position: int) -> WriteResult:
    """Remove a secret-list entry by 1-based position, never exposing it."""
    values = list(settings.get(key))
    if not 1 <= position <= len(values):
        return WriteResult(False, f"{key}: no entry {position}")
    del values[position - 1]
    return _write_secret_list(settings, key, values)


def secret_clear(settings: Settings, key: str) -> WriteResult:
    """Clear a secret list without exposing any old value."""
    return _write_secret_list(settings, key, [])
