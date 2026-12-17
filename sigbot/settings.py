"""Runtime settings: database-backed, no restarts.

Every setting is declared once in DEFINITIONS — key, type, default, scope, who may write it,
validation, description — and every surface (/admin, /settings, the CLI, seeding, migration) is
generated from those declarations so they cannot drift.

Two scopes mirror the two tiers: deployment settings live in the `settings` table (operator-owned),
chat flavor in `chat_settings` (member-owned). Layered settings have a deployment default plus an
optional per-chat override: chat row first, deployment row second, declared default last.

Consumers hold the Settings object, not Config. Reads go straight to SQLite — microseconds
at this scale, and always correct however the write happened, including `sigbot config` in another
process; there is no cache to invalidate. Writes validate first. Deploy-time values (Signal URL, keys,
paths) stay in the embedded Config and are delegated to it.
"""
from __future__ import annotations

import json
import logging
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from sigbot.config import Config
from sigbot.store import Store

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Definition:
    key: str
    kind: type               # str, int, float, bool, list or dict — the JSON shape of the value
    default: Any
    scope: str               # "deployment" (settings table), "chat" (chat_settings only), "layered" (both)
    chat_writable: bool      # members may write the per-chat value with /settings
    description: str
    validate: Callable[[Any], str] = lambda v: ""  # returns an error message, "" when valid
    secret: bool = False         # values are masked in every listing; writes still validated


def _nonnegative(v) -> str:
    return "must be 0 or more" if v < 0 else ""


MAX_SEARCHES_CEILING = 20


def _search_cap(v) -> str:
    return "" if 0 <= v <= MAX_SEARCHES_CEILING else f"must be 0-{MAX_SEARCHES_CEILING}"


def _positive(v) -> str:
    return "must be 1 or more" if v < 1 else ""


def _positive_seconds(v) -> str:
    return "must be more than 0" if v <= 0 else ""


def _hour(v) -> str:
    return "must be an hour of the day, 0-23" if not 0 <= v <= 23 else ""


def _probability(v) -> str:
    return "must be a probability, 0-1" if not 0 <= v <= 1 else ""


def _enum(*values):
    return lambda v: "" if v in values else f"must be one of: {', '.join(values)}"


def _string_list(v) -> str:
    return "" if all(isinstance(x, str) for x in v) else "must be a list of strings"


def _voice_model_list(v) -> str:
    if not all(isinstance(m, dict) and isinstance(m.get("model"), str) for m in v):
        return 'must be a JSON list of objects like {"model": "x/y", "format": "mp3"}'
    return ""


def _threshold_map(v) -> str:
    for model, t in v.items():
        if not isinstance(model, str) or not isinstance(t, (int, float)) or isinstance(t, bool):
            return "must map model ids to probabilities"
        if not 0 <= t <= 1:
            return "must map model ids to probabilities, 0-1"
    return ""


def _d(key, kind, default, scope, chat_writable, description, validate=lambda v: "", secret=False) -> Definition:
    return Definition(key, kind, default, scope, chat_writable, description, validate, secret)


# Internal row proving the seed finished — its absence is what "first run" means. Not a setting.
SEEDED_KEY = "_meta.seeded"

DEFINITIONS: dict[str, Definition] = {d.key: d for d in [
    # --- models and roles (operator-owned) ---
    _d("model", str, "", "deployment", False, "the default reply model", ),
    _d("vision_model", str, "", "deployment", False, 'model for photos; "" = the reply model sees them, "none" = drop them'),
    _d("models", list, [], "deployment", False, "models /model may offer for replies and photos", _string_list),
    _d('offer_free_models', bool, True, 'deployment', False, 'Also offer free OpenRouter reply models with tool calling in /model; turn off to restrict chats to models'),
    _d("think_models", list, [], "deployment", False,
       "models /model may offer for think_hard. An id with a slash runs in-process: if its first segment "
       "names a configured provider (e.g. nim/…) it goes there, otherwise to LLM_BASE_URL. A bare name "
       "goes to the thinker container when THINK_URL is set, else to LLM_BASE_URL", _string_list),
    _d("voice_models", list, [], "deployment", False,
       'voice-reply models, tried in order, e.g. [{"model": "x/y", "format": "mp3"}]; spoken through '
       "LLM_BASE_URL's OpenAI-compatible /audio/speech. Empty = voice replies off", _voice_model_list),
    _d("text_only_models", list, [], "deployment", False, "models that can't see images", _string_list),
    _d("fallback_models", list, [], "deployment", False, "models a dying reply falls through to, in order", _string_list),
    # --- access (operator-owned) ---
    _d("group_ids", list, [], "deployment", False, "groups the bot serves, by internal id", _string_list),
    _d("dm_allowlist", list, [], "deployment", False, "Signal UUIDs allowed to use private chat", _string_list),
    _d("operator", str, "", "deployment", False,
       "Signal id receiving operator notices (removal alerts); empty = log only. Should be on dm_allowlist"),
    _d("join_notice", str, "", "deployment", False,
       "Custom greeting posted when the bot joins a group; empty = generated default. "
       "The memory-caveat lines are always appended"),
    _d("archive_dir", str, "", "deployment", False,
       "Directory for removal archives (cold copies); empty = /admin archive refuses"),
    _d("attachments_dir", str, "", "deployment", False,
       "signal-cli's attachments directory if mounted; erased with a removed chat when reachable"),
    # --- web search (operator-owned; seeded from SEARCH_API_KEY/config.yaml, then live) ---
    _d("search_provider", str, "", "deployment", False,
       'web search provider: "tavily" or "brave"; empty = web search off even with keys present'),
    _d("search_api_keys", list, [], "deployment", False,
       "web search API keys, tried in order when one is refused", _string_list, secret=True),
    # --- caps and limits (operator-owned, except the member-writable search cap) ---
    _d("daily_cap", int, 200, "deployment", False, "bot replies per day, all chats together", _positive),
    _d("max_tool_rounds", int, 5, "deployment", False, "tool-call rounds in one reply", _positive),
    _d("max_searches_per_reply", int, 2, "layered", True,
       "web searches one reply may run, 0-20 (0 = no web search in this chat); applies to everyone in the chat",
       _search_cap),
    _d("max_reply_tokens", int, 8192, "deployment", False, "output token cap per model call", _positive),
    _d("llm_silence_seconds", float, 20.0, "deployment", False, "seconds without a streamed chunk before a call is dead", _positive_seconds),
    _d("typing_refresh_seconds", float, 10.0, "deployment", False, "re-send typing this often while working", _nonnegative),
    _d("ack_seconds", float, 12.0, "deployment", False, 'send one "on it" after this many seconds; 0 = off', _nonnegative),
    _d("voice_words", list, ["voice", "speak"], "deployment", False,
       'words that ask for a spoken answer when a message to the bot starts with one ("@bot voice …"); '
       "add your own language's words", _string_list),
    _d("voice_daily_cap", int, 30, "deployment", False, "voice replies per day, all chats together", _nonnegative),
    _d("transcribe_models", list, [], "deployment", False, "transcription models for voice notes, tried in order", _string_list),
    _d("transcribe_daily_cap", int, 200, "deployment", False, "transcription attempts per day", _nonnegative),
    _d("voice_wake", bool, False, "deployment", False, "a spoken bot name at the start of a group voice note counts as a mention"),
    _d("voice_names", list, ["sigbot", "sig bot"], "deployment", False, "spoken names that wake the bot (unicode names are fine — add your language's)", _string_list),
    _d("voice_reply_to_voice", bool, False, "deployment", False, "answer voice notes with audio too"),
    _d("think_hard", bool, True, "deployment", False, "think_hard hands hard questions to the strong slow model"),
    _d("think_daily_cap", int, 15, "deployment", False, "think_hard tasks per day", _nonnegative),
    _d("model_contexts", list, [], "deployment", False,
       "context windows as model=tokens entries (providers don't reliably say); undeclared models show plain tokens",
       _string_list),
    _d("memory_people_in_prompt", int, 20, "deployment", False,
       "at most this many newest people/ files injected in full — fewer when the system-prompt budget is tight",
       _positive),
    _d("recent_context", int, 10, "deployment", False, "recent messages in the reply prompt", _positive),
    _d("history_days", int, 0, "deployment", False, "days of chat history kept; 0 = forever", _nonnegative),
    _d("history_search_limit", int, 200, "deployment", False, "messages one search_history call may scan", _positive),
    _d("point_to_scan_limit", int, 2000, "deployment", False, "messages point_to_message may scan", _positive),
    _d("search_stop_words", list, [], "deployment", False,
       "extra filler words ignored in find-a-message queries, next to the built-in English ones "
       '(e.g. your language\'s words for "find", "photo", "message")', _string_list),
    _d("audio_lookup_transcripts", int, 3, "deployment", False, "uncached clips transcribed as a search fallback", _nonnegative),
    _d("link_reader", str, "off", "deployment", False, '"tavily" lets read_link open posted links; anything else is off'),
    _d("max_links_per_reply", int, 3, "deployment", False, "links one reply may open", _nonnegative),
    # --- journal (operator-owned) ---
    _d("journal_hour", int, 4, "deployment", False, "local hour of the nightly journal", _hour),
    _d("journal_days_back", int, 7, "deployment", False, "days before today that still get a journal", _positive),
    _d("journal_pause_seconds", float, 5.0, "deployment", False, "pause between journal units of work", _nonnegative),
    # --- persona ---
    _d("persona", str, "", "deployment", False, "the bot's personality, deployment-wide baseline"),
    _d("persona_extra", str, "", "chat", True, "per-chat personality flavor, appended after the baseline"),
    # --- toggles ---
    _d("overnight_receipts", bool, True, "layered", True,
       "post 💾 overnight memory receipts under the next reply in the chat"),
    # --- the decider registry: fixed questions in code, configured here. Deciders need OpenRouter's
    # Decisions API: on any other LLM_BASE_URL they send nothing and act as unconfigured ---
    _d("decider.honesty.model", str, "", "deployment", False,
       "decision model for the honesty check (needs OpenRouter's Decisions API); empty = no check"),
    _d("decider.honesty.threshold", float, 0.5, "deployment", False,
       "yes-probability that counts as a promise claim, for models without their own entry", _probability),
    _d("decider.honesty.thresholds", dict, {}, "deployment", False,
       "yes-probability per decider model (thresholds are per model and per task)", _threshold_map),
    _d("decider.honesty.fallback_model", str, "", "deployment", False,
       "decision model the honesty check falls back to when the primary's call fails"),
    _d("decider.honesty.daily_cap", int, 100, "deployment", False,
       "honesty checks per day, all chats together; over it, replies post unchecked", _positive),
    _d("decider.honesty.mode", str, "off", "deployment", False,
       "off never asks; shadow asks and logs but never appends; live appends the warning line",
       _enum("live", "shadow", "off")),
    _d("decider.reply_gate.model", str, "", "deployment", False,
       "decision model that judges replies to the bot without an @mention (needs OpenRouter's "
       "Decisions API); empty = answer every reply"),
    _d("decider.reply_gate.threshold", float, 0.5, "deployment", False,
       "yes-probability needed to answer, for models without their own entry", _probability),
    _d("decider.reply_gate.thresholds", dict, {}, "deployment", False,
       "yes-probability per decider model (thresholds are per model and per task)", _threshold_map),
    _d("decider.reply_gate.fallback_model", str, "", "deployment", False,
       "decider asked when the primary's call fails"),
    _d("decider.reply_gate.daily_cap", int, 100, "deployment", False,
       "gate checks per day before failing open", _nonnegative),
    _d("decider.reply_gate.mode", str, "live", "deployment", False,
       "live = verdicts act; shadow = calls and logs but answers anyway; off = no calls",
       _enum("live", "shadow", "off")),
    # --- per-chat model picks (chat-owned; written by /model, read through model_choice) ---
    _d("model.chat", str, "", "chat", False, "this chat's reply/photo model pick"),
    _d("model.think", str, "", "chat", False, "this chat's think_hard model pick"),
    _d("model.voice", str, "", "chat", False, "this chat's voice-reply model pick"),
    _d("model.persona", str, "", "layered", False, "persona render-pass model pick (empty: the draft's own model)"),
]}

# config.yaml keys that moved into settings, mapped to their settings keys. read once, on the first
# startup only; afterwards the database wins and the keys warn-and-ignore.
LEGACY_KEYS = {
    "model": "model", "vision_model": "vision_model", "models": "models", "think_models": "think_models",
    "voice_models": "voice_models", "text_only_models": "text_only_models", "fallback_models": "fallback_models",
    "group_ids": "group_ids", "dm_allowlist": "dm_allowlist",
    "daily_cap": "daily_cap", "max_tool_rounds": "max_tool_rounds",
    "max_searches_per_reply": "max_searches_per_reply", "max_reply_tokens": "max_reply_tokens",
    "llm_silence_seconds": "llm_silence_seconds", "typing_refresh_seconds": "typing_refresh_seconds",
    "ack_seconds": "ack_seconds", "voice_daily_cap": "voice_daily_cap", "transcribe_models": "transcribe_models",
    "transcribe_daily_cap": "transcribe_daily_cap", "voice_wake": "voice_wake", "voice_names": "voice_names",
    "voice_reply_to_voice": "voice_reply_to_voice", "voice_words": "voice_words", "think_daily_cap": "think_daily_cap",
    "memory_people_in_prompt": "memory_people_in_prompt", "recent_context": "recent_context",
    "history_days": "history_days", "history_search_limit": "history_search_limit",
    "point_to_scan_limit": "point_to_scan_limit", "search_stop_words": "search_stop_words",
    "audio_lookup_transcripts": "audio_lookup_transcripts",
    "link_reader": "link_reader", "max_links_per_reply": "max_links_per_reply",
    "journal_hour": "journal_hour", "journal_days_back": "journal_days_back",
    "journal_pause_seconds": "journal_pause_seconds",
    "operator": "operator", "join_notice": "join_notice",
    "archive_dir": "archive_dir", "attachments_dir": "attachments_dir",
    "reply_gate_model": "decider.reply_gate.model", "reply_gate_threshold": "decider.reply_gate.threshold",
    "reply_gate_fallback_model": "decider.reply_gate.fallback_model",
    "reply_gate_thresholds": "decider.reply_gate.thresholds", "reply_gate_daily_cap": "decider.reply_gate.daily_cap",
}


def check_type(defn: Definition, value: Any) -> str:
    """An error message when value isn't the declared JSON shape, else "". bool is not int here."""
    if defn.kind is bool:
        return "" if isinstance(value, bool) else "must be true or false"
    if defn.kind is int:
        return "" if isinstance(value, int) and not isinstance(value, bool) else "must be a whole number"
    if defn.kind is float:
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            return "must be a number"
        return "" if math.isfinite(value) else "must be finite"
    if defn.kind is list:
        return "" if isinstance(value, list) else "must be a list"
    if defn.kind is dict:
        return "" if isinstance(value, dict) else "must be an object"
    return "" if isinstance(value, str) else "must be text"


class SettingsError(ValueError):
    """A write that failed validation; nothing was written."""


class Settings:
    """Live runtime settings. Attribute reads (`settings.daily_cap`) read deployment values straight
    from SQLite on every access; unknown attributes delegate to the embedded deploy-time Config.
    `for_chat(chat)` layers per-chat rows on top. Writes go through set()/reset() — validated and
    atomic, with no cache to invalidate."""

    def __init__(self, store: Store, cfg: Config):
        object.__setattr__(self, "store", store)
        object.__setattr__(self, "cfg", cfg)
        first_run = store.read_setting(SEEDED_KEY) is None
        object.__setattr__(self, "first_run", first_run)  # legacy yaml keys seed now, warn-and-ignore later
        if first_run:
            self._seed(cfg)
        self._ensure_defaults()

    # --- seeding and migration ---

    def _seed(self, cfg: Config) -> None:
        """First startup ever: declared defaults, then any legacy config.yaml values on top, then the
        persona file. One transaction ending in the seeded marker — a crash or failed write rolls
        everything back, so the next startup retries the whole seed instead of skipping the overlay
        forever. Legacy values validate exactly like writes; a bad one keeps its default and warns.
        """
        db = self.store.db
        with db:  # commits at the end; any exception rolls the whole seed back
            def put(key: str, value) -> None:
                db.execute("INSERT INTO settings VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                           (key, json.dumps(value)))

            for defn in DEFINITIONS.values():
                if defn.scope in ("deployment", "layered"):
                    put(defn.key, defn.default)
            legacy = dict(cfg.legacy)
            groups = [g for g in ([legacy.pop("group_id", ""), *legacy.pop("group_ids", [])]) if g]
            if groups:
                put("group_ids", list(dict.fromkeys(groups)))
            for yaml_key, value in sorted(legacy.items()):
                if key := LEGACY_KEYS.get(yaml_key):
                    if error := self.validate(key, value):
                        log.warning("settings: config.yaml %s: %s — keeping the default", yaml_key, error)
                    else:
                        put(key, value)
                else:
                    log.info("settings: config.yaml %s has no effect — ignored", yaml_key)
            self._import_search_config(cfg, put)
            try:
                text = Path(cfg.persona_path).read_text().strip() if Path(cfg.persona_path).is_file() else ""
            except OSError as e:
                log.warning("settings: couldn't read %s (%s) — seeding an empty persona", cfg.persona_path, e)
                text = ""
            if text:
                put("persona", text)
            put(SEEDED_KEY, True)  # the marker lands last, inside the same transaction
        if cfg.legacy:
            log.info("settings: seeded %d value(s) from config.yaml into the database", len(cfg.legacy))

    def _import_search_config(self, cfg: Config, put) -> None:
        """Deploy-time search values (env/config.yaml) become runtime settings. Keys import as-is and
        a configured provider imports with them. Keys with no provider leave search_provider empty —
        nothing guesses which service they belong to — so web search reports itself unconfigured
        until the operator names one."""
        from sigbot.tools.web_search import PROVIDERS

        if cfg.search_api_keys:
            put("search_api_keys", list(cfg.search_api_keys))
            if not cfg.search_provider:
                log.warning("settings: search API keys are set but no search provider — web search stays off "
                            "until search_provider is one of: %s", ", ".join(PROVIDERS))
        if cfg.search_provider:
            put("search_provider", cfg.search_provider)

    def _read_seeded(self, key: str):
        rows = self.store.all_settings()
        return json.loads(rows[key]) if key in rows else DEFINITIONS[key].default

    def _ensure_defaults(self) -> None:
        """Any missing deployment row gets its declared default — covers settings added in later versions.
        Rows created here are migrations, not user choices: search rows also import the deploy-time
        values the deployment already ran with (an emptied-later row exists, so nothing resurrects)."""
        have = self.store.all_settings()
        created = []
        for defn in DEFINITIONS.values():
            if defn.scope in ("deployment", "layered") and defn.key not in have:
                self.store.write_setting(defn.key, json.dumps(defn.default))
                created.append(defn.key)
        if "search_api_keys" in created or "search_provider" in created:
            cfg = object.__getattribute__(self, "cfg")
            def put(key, value):
                self.store.write_setting(key, json.dumps(value))
            self._import_search_config(cfg, put)
        row = self.store.read_setting("max_searches_per_reply")
        value = json.loads(row) if row is not None else None
        if isinstance(value, int) and not isinstance(value, bool) and value > MAX_SEARCHES_CEILING:
            self.store.write_setting("max_searches_per_reply", json.dumps(MAX_SEARCHES_CEILING))
            log.warning("settings: max_searches_per_reply %d is above the ceiling — lowered to %d",
                        value, MAX_SEARCHES_CEILING)

    def __setattr__(self, name: str, value) -> None:
        if name in DEFINITIONS and not name.startswith("_"):
            self.set(name, value)  # validated; anything else would shadow a read and lie about persistence
        else:
            object.__setattr__(self, name, value)

    # --- reads ---

    def _deployment(self, key: str):
        row = self.store.read_setting(key)
        return json.loads(row) if row is not None else DEFINITIONS[key].default

    def __getattr__(self, name: str):
        if name.startswith("_"):
            raise AttributeError(name)
        if name in DEFINITIONS and DEFINITIONS[name].scope in ("deployment", "layered"):
            return self._deployment(name)
        return getattr(self.cfg, name)  # deploy-time values and member state live on Config

    def for_chat(self, chat: str | None) -> "ChatSettings":
        return ChatSettings(self, chat or "")

    def chat_value(self, chat: str, key: str):
        """The layered read: chat row, then deployment row, then default. Chat-scope keys have no
        deployment layer."""
        defn = DEFINITIONS[key]
        if defn.scope in ("chat", "layered"):
            row = self.store.read_chat_setting(chat, key)
            if row is not None:
                return json.loads(row)
        if defn.scope in ("deployment", "layered"):
            return self._deployment(key)
        return defn.default

    def get(self, key: str, chat: str | None = None):
        """Typed read for keys attribute syntax can't reach (decider.reply_gate.model) and for generic
        surfaces that iterate keys. chat given = the layered read."""
        if key not in DEFINITIONS:
            raise SettingsError(f"unknown setting: {key}")
        if chat:
            return self.chat_value(chat, key)
        defn = DEFINITIONS[key]
        if defn.scope in ("deployment", "layered"):
            return self._deployment(key)
        return defn.default

    def serves(self, group_id: str | None) -> bool:
        """Overrides Config.serves: served groups are a runtime setting now."""
        return group_id in self.group_ids

    # --- writes ---

    def validate(self, key: str, value: Any) -> str:
        """An error message when the write is invalid, else "". Never writes anything."""
        defn = DEFINITIONS.get(key)
        if defn is None:
            return f"unknown setting: {key}"
        if error := check_type(defn, value):
            return f"{key} {error}"
        return f"{key} {error}" if (error := defn.validate(value)) else ""

    def set(self, key: str, value: Any, chat: str | None = None) -> None:
        """Validated write: type, shape and rule must all pass or nothing is written. Writes the chat
        row when chat is given (the key must allow a per-chat value), else the deployment row."""
        defn = DEFINITIONS.get(key)
        if error := self.validate(key, value):
            raise SettingsError(error)
        assert defn is not None
        if isinstance(value, int) and not isinstance(value, bool) and defn.kind is float:
            value = float(value)
        if chat:
            if defn.scope not in ("chat", "layered"):
                raise SettingsError(f"{key} can't be set per chat")
            self.store.write_chat_setting(chat, key, json.dumps(value))
        else:
            if defn.scope == "chat":
                raise SettingsError(f"{key} only exists per chat")
            self.store.write_setting(key, json.dumps(value))

    def reset(self, key: str, chat: str | None = None) -> None:
        """Drop the stored value: it falls back to the layer below (deployment, then default)."""
        defn = DEFINITIONS.get(key)
        if defn is None:
            raise SettingsError(f"unknown setting: {key}")
        if chat:
            self.store.delete_chat_setting(chat, key)
        else:
            if defn.scope == "chat":
                raise SettingsError(f"{key} only exists per chat")
            self.store.write_setting(key, json.dumps(defn.default))

    def warnings_for_legacy(self, legacy: dict) -> list[str]:
        """One warning per seeding config.yaml key still present after the first start — they are ignored."""
        return [f"config.yaml key '{key}' is ignored — it seeds the database on first start only; "
                f"change it with /admin settings or sigbot config" for key in sorted(legacy)]


class ChatSettings:
    """The layered per-chat view: chat row first, deployment row second, declared default last."""

    def __init__(self, settings: Settings, chat: str):
        self._settings, self._chat = settings, chat

    def __getattr__(self, name: str):
        if name in DEFINITIONS:
            return self._settings.chat_value(self._chat, name)
        raise AttributeError(name)

    def set(self, key: str, value) -> None:
        self._settings.set(key, value, chat=self._chat)

    def reset(self, key: str) -> None:
        self._settings.reset(key, chat=self._chat)
