"""The one settings-command engine behind /settings, /admin settings and `sigbot config`:
the chat surfaces and the terminal can never disagree because there is one path. Parsing, validation and wording all live here.

Values parse by the definition's kind: str raw (case preserved — persona text needs it),
int/float numeric, bool as on/off/true/false/yes/no, lists comma-separated or JSON, dicts JSON.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from sigbot.settings import DEFINITIONS, Definition, Settings

BOOL_WORDS = {"on": True, "true": True, "yes": True, "1": True, "off": False, "false": False, "no": False, "0": False}


def parse_value(defn: Definition, text: str) -> tuple[Any, str]:
    """(value, "") or (None, error) — nothing is written on an error."""
    text = text.strip()
    if not text:
        return None, "needs a value"  # a missing value never writes anything — lists included
    if defn.kind is str:
        if text in ('""', "''"):
            return "", ""  # the documented way to empty a text setting
        return text, ""
    if defn.kind is bool:
        if text.lower() in BOOL_WORDS:
            return BOOL_WORDS[text.lower()], ""
        return None, "must be on or off"
    if defn.kind is int:
        try:
            return int(text), ""
        except ValueError:
            return None, f"must be a whole number, got {text!r}"
    if defn.kind is float:
        try:
            return float(text), ""
        except ValueError:
            return None, f"must be a number, got {text!r}"
    if defn.kind is list:
        if text.startswith("["):
            try:
                value = json.loads(text)
                return (value, "") if isinstance(value, list) else (None, "must be a JSON list")
            except json.JSONDecodeError as e:
                return None, f"bad JSON: {e.msg}"
        return [w.strip() for w in text.split(",") if w.strip()], ""
    if defn.kind is dict:
        try:
            value = json.loads(text)
            return (value, "") if isinstance(value, dict) else (None, "must be a JSON object")
        except json.JSONDecodeError as e:
            return None, f"bad JSON: {e.msg}"
    return None, f"unknown type for {defn.key}"


def render_secret(key: str, value: Any) -> str:
    """Secrets never render — a write echo would post the key back into the chat it was typed in."""
    defn = DEFINITIONS.get(key)
    if defn is not None and defn.secret:
        return "(hidden)" if value else "(empty)"
    return render(value)


def render(value: Any) -> str:
    """A value as one line: json for collections, on/off for bools, plain otherwise."""
    if isinstance(value, bool):
        return "on" if value else "off"
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def lookup(key: str) -> tuple[Definition | None, str]:
    defn = DEFINITIONS.get(key)
    return (defn, "") if defn else (None, f"unknown setting {key!r}")


def chat_models_section(settings: Settings, chat: str) -> str:
    """The models actually serving this chat, resolved — a member reading raw settings would see
    empty picks and miss the fallbacks. Read-only information: /model is how anyone changes them."""
    from sigbot.model_choice import chat_models, choice, offered, think_model, thinker_configured

    model, vision = chat_models(settings, settings.store, chat)
    if vision == "none":
        seeing = "off — photos are ignored here"
    elif vision == "":
        seeing = f"{model} (the reply model sees them)"
    else:
        seeing = vision
    if not thinker_configured(settings) or not settings.get("think_hard"):
        thinking = "off"  # no thinker container and no think_models, or the operator turned think_hard off
    else:
        thinking = think_model(settings, settings.store, chat) or "(the thinker's default)"
    voice = choice(settings, settings.store, chat, "voice") or next(iter(offered(settings, "voice")), "")
    lines = ["ℹ️ models in this chat — change with /model",
             f"replies: {model}",
             f"photos: {seeing}",
             f"think_hard: {thinking}",
             f"voice replies: {voice or 'off'}"]
    return "\n".join(lines)


# Keys whose value IS read live but whose structural effect (a tool existing at all) is built once
# at startup (web_search needs a known search_provider and search_api_keys; read_link also needs
# link_reader and search_provider both "tavily"; the think_hard tool exists only when THINK_URL or
# think_models was set). The write lands immediately either way — the reply just doesn't lie about
# when it bites.
RESTART_KEYS = {"link_reader", "search_provider", "search_api_keys", "think_models"}


@dataclass(frozen=True)
class WriteResult:
    """The structured outcome of one settings write or reset, for surfaces that need more than text."""
    ok: bool
    message: str
    before: Any = None
    after: Any = None
    restart: bool = False


def write_value(settings: Settings, key: str, raw: str, chat: str | None = None,
                secrets_allowed: bool = True) -> WriteResult:
    """Validate and write one setting, returning the outcome as data.

    `do_set` keeps the chat wording; screens use this directly. Secret writes are a terminal
    privilege: callers that echo into a chat pass secrets_allowed=False once chat-side refusal
    lands with the release work.
    """
    chat = chat or None
    defn, error = lookup(key)
    if error:
        return WriteResult(False, error)
    if defn.secret and not secrets_allowed:
        return WriteResult(False, f"{key} is secret — change it in the terminal settings screen or with sigbot config set")
    if chat and not defn.chat_writable:
        return WriteResult(False, f"{key} is operator-owned — the operator changes it with /admin or sigbot config")
    value, error = parse_value(defn, raw)
    if error:
        return WriteResult(False, f"{key}: {error}")
    try:
        before = settings.chat_value(chat, key) if chat else settings.get(key)
        settings.set(key, value, chat=chat)
    except Exception as e:
        error = "invalid secret value" if defn.secret else str(e)
        return WriteResult(False, f"{key}: {error}")
    where = " for this chat" if chat else ""
    restart = key in RESTART_KEYS and not chat
    note = " — fully applies after a restart" if restart else ""
    if key == "operator" and value and value not in settings.get("dm_allowlist") and not chat:
        note += " — WARNING: not on dm_allowlist, replies to its notices would be dropped"
    # Secrets pass through the write engine but never come back out in the structured result either:
    # a screen or log that formats the whole object must not become a disclosure path.
    result_before = None if defn.secret else before
    result_after = None if defn.secret else value
    return WriteResult(True, f"{key}{where}: {render_secret(key, before)} → {render_secret(key, value)}{note}",
                       result_before, result_after, restart)


def reset_value(settings: Settings, key: str, chat: str | None = None) -> WriteResult:
    """Reset one setting and return the outcome as data; `do_reset` formats the same result."""
    chat = chat or None
    defn, error = lookup(key)
    if error:
        return WriteResult(False, error)
    if chat and not defn.chat_writable:
        return WriteResult(False, f"{key} is operator-owned — the operator changes it with /admin or sigbot config")
    try:
        before = settings.chat_value(chat, key) if chat else settings.get(key)
        settings.reset(key, chat=chat)
        value = settings.chat_value(chat, key) if chat else settings.get(key)
    except Exception as e:
        error = "could not reset secret value" if defn.secret else str(e)
        return WriteResult(False, f"{key}: {error}")
    where = " for this chat" if chat else ""
    result_before = None if defn.secret else before
    result_after = None if defn.secret else value
    return WriteResult(True, f"{key}{where} reset — now {render_secret(key, value)}", result_before, result_after,
                       key in RESTART_KEYS and not chat)


def do_set(settings: Settings, key: str, raw: str, chat: str | None = None) -> str:
    return write_value(settings, key, raw, chat).message


def do_reset(settings: Settings, key: str, chat: str | None = None) -> str:
    return reset_value(settings, key, chat).message


def do_get(settings: Settings, key: str, chat: str | None = None) -> str:
    chat = chat or None
    defn, error = lookup(key)
    if error:
        return error
    if chat and not defn.chat_writable:
        return f"{key} is operator-owned — the operator reads it with /admin or sigbot config"
    value = settings.chat_value(chat, key) if chat else settings.get(key)
    return f"{key}: {render_secret(key, value)}\n{defn.description}"


# The listing's visual sections, in order. Signal renders proportional fonts, so columns don't
# survive — emoji headers are the anchoring instead. Every deployment/layered key belongs to
# exactly one section (a test enforces it); anything new lands in the fallback until assigned.
GROUPS: list[tuple[str, list[str]]] = [
    ("🤖 models", ["model", "vision_model", "models", "think_models", "think_hard", "fallback_models",
                  "text_only_models", "model_contexts", "model.persona", "offer_free_models"]),
    ("🎙 voice & transcription", ["voice_models", "voice_words", "voice_names", "voice_reply_to_voice", "voice_wake",
                                 "voice_daily_cap", "transcribe_models", "transcribe_daily_cap"]),
    ("🧠 memory & journal", ["memory_people_in_prompt", "overnight_receipts", "journal_hour",
                            "journal_days_back", "journal_pause_seconds"]),
    ("💬 replies", ["daily_cap", "recent_context", "max_tool_rounds",
                   "max_searches_per_reply", "max_reply_tokens", "think_daily_cap"]),
    ("📜 history", ["history_days", "history_search_limit", "audio_lookup_transcripts", "point_to_scan_limit",
                   "search_stop_words", "archive_dir", "attachments_dir"]),
    ("🔍 web", ["search_provider", "search_api_keys", "link_reader", "max_links_per_reply"]),
    ("⏱ engine timing", ["llm_silence_seconds", "typing_refresh_seconds", "ack_seconds"]),
    ("🚦 reply gate", ["decider.reply_gate.model", "decider.reply_gate.threshold",
                      "decider.reply_gate.thresholds", "decider.reply_gate.fallback_model",
                      "decider.reply_gate.daily_cap", "decider.reply_gate.mode"]),
    ("🕊 honesty check", ["decider.honesty.model", "decider.honesty.threshold", "decider.honesty.thresholds",
                         "decider.honesty.fallback_model", "decider.honesty.daily_cap", "decider.honesty.mode"]),
    ("🎭 persona", ["persona", "persona_extra"]),
    ("🔐 access", ["group_ids", "dm_allowlist", "operator", "join_notice"]),
]
GROUP_FALLBACK = "🗃 other"

COMPACT_WIDTH = 56  # characters of a value in the listing — longer values truncate with …


def compact(value: Any) -> str:
    """A value for the listing, short enough that one setting never becomes a paragraph:
    collections joined flat, long text cut with an ellipsis, empties made visible."""
    if isinstance(value, bool):
        return "on" if value else "off"
    if isinstance(value, list):
        text = ", ".join(json.dumps(x, ensure_ascii=False) if isinstance(x, (dict, list)) else str(x)
                         for x in value)
    elif isinstance(value, dict):
        text = json.dumps(value, ensure_ascii=False)
    else:
        text = str(value)
    if not text:
        return "(empty)"
    return text if len(text) <= COMPACT_WIDTH else text[:COMPACT_WIDTH - 1].rstrip() + "…"


def listing(settings: Settings, chat: str | None = None) -> str:
    """Every writable setting in visual sections, one compact line each. Descriptions live in
    /settings get <key> — the list is for scanning, not reading. With a chat, the member-writable
    ones as they apply there; without, the operator's deployment settings."""
    def shown(key: str) -> bool:
        defn = DEFINITIONS[key]
        return (chat and defn.chat_writable) or (not chat and defn.scope != "chat")

    def line(key: str) -> str:
        value = settings.chat_value(chat, key) if chat else settings.get(key)
        overridden = chat and settings.store.read_chat_setting(chat, key) is not None
        shown_value = "(hidden)" if DEFINITIONS[key].secret and value else compact(value)
        return f"{key}: {shown_value}{'  ·this chat' if overridden else ''}"

    sections = []
    assigned = {key for _, keys in GROUPS for key in keys}
    for label, keys in GROUPS:
        visible = [key for key in keys if key in DEFINITIONS and shown(key)]
        if visible:
            # a section whose keys all share one dotted prefix renders the short names and puts
            # the prefix in the header — six repetitions of decider.reply_gate. are noise, and
            # the header still tells you what to type in a write
            prefix = ""
            if all("." in key for key in visible):
                heads = {key.rsplit(".", 1)[0] for key in visible}
                if len(heads) == 1:
                    prefix = heads.pop() + "."
            if prefix:
                label += f" ({prefix}*)"
                body = "\n".join(line(key).replace(key, key[len(prefix):], 1) for key in visible)
            else:
                body = "\n".join(line(key) for key in visible)
            sections.append(label + "\n" + body)
    rest = [key for key in sorted(DEFINITIONS) if key not in assigned and shown(key)]
    if rest:
        sections.append(GROUP_FALLBACK + "\n" + "\n".join(line(key) for key in rest))
    if chat:
        sections.append(chat_models_section(settings, chat))
    if not sections:
        return "nothing to configure here"
    hint = "/settings get <key> for what one means" if chat else "/admin settings get <key> for what one means"
    return "\n\n".join(sections) + "\n\n— " + hint


def deciders_listing(settings: Settings) -> str:
    """Every decider: the written question (in code — editing it invalidates measured thresholds, so
    it isn't a setting), model and per-model thresholds, fallback, cap, mode, and whether this
    deployment can run deciders at all. Change the knobs with /admin settings set decider.<name>.<knob>."""
    from sigbot.decisions import decisions_available
    from sigbot.honesty import QUESTION as HONESTY_QUESTION
    from sigbot.reply_gate import QUESTION

    name = getattr(settings, "bot_name", "") or "the bot"
    if decisions_available(settings):
        availability = "available here (LLM_BASE_URL is OpenRouter)"
    else:
        availability = "NOT available here — LLM_BASE_URL is not OpenRouter, so no decider is ever asked"

    def state(key: str) -> str:
        model, mode = settings.get(f"decider.{key}.model"), settings.get(f"decider.{key}.mode")
        if not model:
            return "inactive (no model set)"
        if mode == "off":
            return "inactive (mode off)"
        return "active" if decisions_available(settings) else "inactive (no Decisions API)"

    lines = ["deciders ask a decision model a fixed yes/no question. They need OpenRouter's Decisions API:",
             f"  {availability}",
             "",
             f"reply gate — should a reply to {name}'s message get an answer? {state('reply_gate')}",
             f"  question (fixed in code): {QUESTION.format(name=name)}",
             f"  mode: {settings.get('decider.reply_gate.mode')}  (live acts, shadow only logs, off never asks)",
             f"  model: {settings.get('decider.reply_gate.model') or '(none — every reply is answered)'}",
             f"  threshold: {settings.get('decider.reply_gate.threshold')}",
             f"  per-model thresholds: {render(settings.get('decider.reply_gate.thresholds'))}",
             f"  fallback model: {settings.get('decider.reply_gate.fallback_model') or '(none)'}",
             f"  daily cap: {settings.get('decider.reply_gate.daily_cap')} — over it, the gate fails open",
             "  failure behavior: fail open — a decider that can't be asked means the reply is answered",
             "",
             f"honesty check — does a reply promise in prose what it never stored? {state('honesty')}",
             f"  question (fixed in code): {HONESTY_QUESTION}",
             f"  mode: {settings.get('decider.honesty.mode')}  (live appends a warning line, shadow only logs, off never asks)",
             f"  model: {settings.get('decider.honesty.model') or '(none — replies post unchecked)'}",
             f"  threshold: {settings.get('decider.honesty.threshold')}",
             f"  per-model thresholds: {render(settings.get('decider.honesty.thresholds'))}",
             f"  fallback model: {settings.get('decider.honesty.fallback_model') or '(none)'}",
             f"  daily cap: {settings.get('decider.honesty.daily_cap')} — over it, replies post unchecked",
             "  failure behavior: post unchecked — the check is a warning light, never a gate on speaking"]
    return "\n".join(lines)
