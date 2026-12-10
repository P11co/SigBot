from __future__ import annotations

import os
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import yaml


@dataclass
class Config:
    """Deploy-time configuration only: what the bot can't bootstrap without — endpoints, keys,
    paths, names. Everything a user can change at runtime lives in the settings tables instead;
    config.yaml values for those keys seed them on first start (see `legacy` below).
    """
    signal_api_url: str
    bot_number: str
    bot_uuid: str
    llm_base_url: str
    llm_api_key: str
    model: str = ""  # the reply model at bootstrap: seeds the settings table, then the database wins
    group_id: str = ""  # legacy first served group; seeds group_ids with group_ids on first startup
    group_ids: list[str] = field(default_factory=list)  # seeds the served-groups setting once
    # Extra OpenAI-compatible endpoints: {name: {base_url, key_env}}. Model ids "name/…" go there (sigbot/providers.py).
    providers: dict[str, dict] = field(default_factory=dict)
    bot_name: str = "sigbot"
    timezone: str = ""  # required, from config.yaml or `sigbot setup` — no honest default exists
    search_provider: str = ""  # tavily | brave; empty = web search off
    search_api_key: str = ""  # first of search_api_keys (kept for compatibility)
    search_api_keys: list[str] = field(default_factory=list)  # tried in order; see tools/web_search.py
    db_path: str = "data/sigbot.db"
    memory_dir: str = "memory"  # per-chat memory files (see sigbot/memory.py)
    persona_path: str = "persona.md"  # read once, to seed the persona setting; never read again
    # Sticker hints (emoji + pack title) read from the packs signal-cli downloads into
    # <its config>/stickers — mount that folder read-only into the bot container. "" = no hints.
    sticker_packs_dir: str = ""
    # Heartbeat file rewritten on every received frame; a host-side watchdog restarts the containers
    # when it goes stale (signal-api hangs look exactly like a quiet chat otherwise). "" = off.
    watchdog_heartbeat: str = "data/heartbeat"
    # think_hard hands hard questions to the thinker container (Antigravity CLI); "" = off. Set by THINK_URL.
    think_url: str = ""
    # Signal UUID (or number) -> display name. From config.yaml these are overrides; everyone else
    # is filled in from Signal profiles at startup and when they first post (see add_member).
    members: dict[str, str] = field(default_factory=dict)
    dm_allowlist: list[str] = field(default_factory=list)  # seeds the private-chat allowlist setting once
    # Learned from signal-api at startup (and members from first messages): group id -> name, which labels
    # the group's memory folder ("" / missing = unknown), and group id -> member ids.
    group_names: dict[str, str] = field(default_factory=dict)
    group_members: dict[str, list[str]] = field(default_factory=dict)
    _ids: dict[str, str] = field(default_factory=dict, init=False, repr=False)  # lowercase name -> id
    # config.yaml values for keys that moved into runtime settings (sigbot/settings.py). They seed the
    # database on the first startup and warn-and-ignore afterwards. Not a constructor field: load_config
    # fills it.
    legacy: dict = field(default_factory=dict, init=False, repr=False)
    # Required keys that neither config.yaml nor the environment supplied. load_config fills it for
    # the keys a caller allowed to be absent; the setup checklist reads it.
    missing: tuple[str, ...] = field(default=(), init=False, repr=False)
    # Keys whose value came from the database, where `sigbot setup` saved it, and not from
    # config.yaml or the environment. onboarding.adopt_saved fills it.
    saved: tuple[str, ...] = field(default=(), init=False, repr=False)

    def __post_init__(self) -> None:
        # search_api_key first, then the list; empties and repeats dropped.
        self.search_api_keys = list(dict.fromkeys(k for k in (self.search_api_key, *self.search_api_keys) if k))
        self.search_api_key = self.search_api_keys[0] if self.search_api_keys else ""
        self.group_ids = list(dict.fromkeys(g for g in (self.group_id, *self.group_ids) if g))
        self.group_id = self.group_ids[0] if self.group_ids else ""
        self._ids = {name.lower(): member_id for member_id, name in self.members.items()}

    def serves(self, group_id: str | None) -> bool:
        return group_id in self.group_ids

    def names_in(self, group_id: str) -> list[str]:
        """Display names of a group's known members; everyone known when the group's members aren't."""
        ids = self.group_members.get(group_id)
        if not ids:
            return list(self.members.values())
        return [self.members[i] for i in ids if i in self.members]

    def add_group_member(self, group_id: str, member_id: str) -> None:
        members = self.group_members.setdefault(group_id, [])
        if member_id not in members:
            members.append(member_id)

    def name_of(self, *ids: str | None) -> str | None:
        for i in ids:
            if i and i in self.members:
                return self.members[i]
        return None

    def member_id(self, name: str) -> str | None:
        return self._ids.get(name.strip().lower())

    def add_member(self, member_id: str, given_name: str, last_name: str = "") -> str:
        """Learn a member's name unless they're already known (config names win).
        Clashing names get a last initial, then a number. Returns the name used."""
        if member_id in self.members:
            return self.members[member_id]
        name = given_name.strip()
        if self.member_id(name) and last_name.strip():
            name = f"{name} {last_name.strip()[0]}."
        base, n = name, 2
        while self.member_id(name):
            name, n = f"{base} {n}", n + 1
        self.members[member_id] = name
        self._ids[name.lower()] = member_id
        return name

    def is_bot(self, *ids: str | None) -> bool:
        return any(i and i in (self.bot_uuid, self.bot_number) for i in ids)


# Config field -> env var name(s); the first one that is set wins.
ENV_KEYS: dict[str, tuple[str, ...]] = {
    "signal_api_url": ("SIGNAL_API_URL",),
    "bot_number": ("BOT_NUMBER",),
    "bot_uuid": ("BOT_UUID",),
    "llm_base_url": ("LLM_BASE_URL",),
    "search_provider": ("SEARCH_PROVIDER",),
    "search_api_key": ("SEARCH_API_KEY",),
    "think_url": ("THINK_URL",),
}
# Fallback web search keys, used in this order after search_api_key (SEARCH_API_KEY or config.yaml):
# SEARCH_API_KEY_2 through SEARCH_API_KEY_9.
EXTRA_SEARCH_KEYS = tuple(f"SEARCH_API_KEY_{n}" for n in range(2, 10))
# The LLM key is picked to match LLM_BASE_URL: a provider-named key when the URL is that provider's,
# else the generic LLM_API_KEY. A provider's own key is never sent to another host.
PROVIDER_KEYS = {"openrouter.ai": "OPENROUTER_API_KEY", "api.openai.com": "OPENAI_API_KEY"}


def llm_key_names(base_url: str) -> tuple[str, ...]:
    """Env vars to try for the LLM key: the provider's own (when the URL is that provider's), then LLM_API_KEY."""
    hostname = (urlsplit(base_url or "").hostname or "").lower()
    own = [key for host, key in PROVIDER_KEYS.items() if hostname == host or hostname.endswith("." + host)]
    return (*own, "LLM_API_KEY")


REQUIRED = ("signal_api_url", "bot_number", "bot_uuid", "llm_base_url", "llm_api_key", "timezone")
# The bot's own Signal account, and the model endpoint with its key.
IDENTITY_KEYS = ("bot_number", "bot_uuid")
ENDPOINT_KEYS = ("llm_base_url", "llm_api_key")
# What `sigbot setup` can save in the database, so config.yaml and the environment may leave it
# out (sigbot/onboarding.py reads it back).
SETUP_KEYS = (*IDENTITY_KEYS, *ENDPOINT_KEYS, "timezone")

# config.yaml keys whose values moved into runtime settings (sigbot/settings.py maps them to settings
# keys). They seed the database on the first startup and warn-and-ignore afterwards. group_id folds
# into group_ids there.
LEGACY_YAML_KEYS = frozenset({
    "model", "vision_model", "models", "think_models", "voice_models", "text_only_models", "fallback_models",
    "group_id", "group_ids", "dm_allowlist",
    "daily_cap", "cooldown_seconds", "max_tool_rounds", "max_searches_per_reply", "max_reply_tokens",
    "llm_silence_seconds", "typing_refresh_seconds", "ack_seconds", "voice_daily_cap", "transcribe_models",
    "transcribe_daily_cap", "voice_wake", "voice_names", "voice_reply_to_voice", "voice_words", "think_daily_cap",
    "memory_people_in_prompt", "recent_context", "history_days", "history_search_limit",
    "point_to_scan_limit", "search_stop_words", "audio_lookup_transcripts", "link_reader", "max_links_per_reply",
    "journal_hour", "journal_days_back", "journal_pause_seconds",
    "reply_gate_model", "reply_gate_threshold", "reply_gate_fallback_model",
    "reply_gate_thresholds", "reply_gate_daily_cap",
    "operator", "join_notice", "archive_dir", "attachments_dir",
})


def config_path(env: Mapping[str, str] | None = None) -> str:
    """The config file the bot and every CLI command read: SIGBOT_CONFIG, default config.yaml."""
    env = os.environ if env is None else env
    return env.get("SIGBOT_CONFIG") or "config.yaml"


def load_config(yaml_path: str | Path = "config.yaml", env: Mapping[str, str] | None = None,
                optional: Collection[str] = ()) -> Config:
    """Load config.yaml with the environment on top. A REQUIRED key with no value raises, unless
    the caller lists it in `optional`: then it loads as "" and is named in `Config.missing`."""
    env = os.environ if env is None else env
    values = yaml.safe_load(Path(yaml_path).read_text()) or {}
    for field_name, keys in ENV_KEYS.items():
        if value := next((env[k] for k in keys if env.get(k)), None):
            values[field_name] = value
    if key := next((env[k] for k in llm_key_names(values.get("llm_base_url", "")) if env.get(k)), None):
        values["llm_api_key"] = key
    for name in ("models", "think_models", "text_only_models", "voice_models", "transcribe_models", "voice_names",
                 "voice_words", "search_stop_words"):  # "key:" with no entries is null
        if name in values and values[name] is None:
            values[name] = []
    if values.get("providers") is None:
        values.pop("providers", None)
    values["search_api_keys"] = [*(values.get("search_api_keys") or []), *(env.get(k, "") for k in EXTRA_SEARCH_KEYS)]
    missing = [k for k in REQUIRED if not values.get(k)]
    if blocking := [k for k in missing if k not in optional]:
        raise ValueError(f"missing config: {', '.join(blocking)}")
    for key in missing:
        values[key] = ""
    # Runtime keys are not Config fields: they seed the settings tables on the first startup
    # and warn-and-ignore afterwards. model/group_id(s)/dm_allowlist stay constructor fields as seed
    # carriers, so they're copied into legacy rather than extracted — only those the yaml itself sets
    # (Config derives group_id from group_ids and vice versa, which must not read as a yaml key).
    carriers = ("model", "group_id", "group_ids", "dm_allowlist")
    present = [k for k in carriers if k in values]
    legacy = {k: values.pop(k) for k in sorted(LEGACY_YAML_KEYS - set(carriers)) if k in values}
    cfg = Config(**values)
    legacy.update({k: list(v) if isinstance(v := getattr(cfg, k), list) else v for k in present if getattr(cfg, k)})
    cfg.legacy.update(legacy)
    cfg.missing = tuple(missing)
    return cfg
