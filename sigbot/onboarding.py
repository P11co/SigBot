"""First-run setup: the shortest list of things a new install needs before the bot can answer, each
with its current state and what to do about it. Pure data — the console's Setup tab draws it and
runs the actions; nothing here touches the network or the screen.

Three deploy-time values can be settled in the console itself: the bot's own Signal account
(number and UUID), the model endpoint with its key, and the timezone. Setup saves them in the
database, and they are read back whenever config.yaml and the environment leave them out.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import TZPATH, ZoneInfo, available_timezones

from sigbot.config import ENDPOINT_KEYS, IDENTITY_KEYS, SETUP_KEYS, Config
from sigbot.store import Store

NUMBER_KEY = "_meta.bot_number"
UUID_KEY = "_meta.bot_uuid"
ENDPOINT_KEY = "_meta.llm_base_url"
MODEL_KEY_KEY = "_meta.llm_api_key"
TIMEZONE_KEY = "_meta.timezone"
MODEL_CONFIRMED_KEY = "_meta.reply_model_confirmed"

# What the endpoint prompt starts with: the example config's model ids are OpenRouter's.
DEFAULT_ENDPOINT = "https://openrouter.ai/api/v1"
SETUP_COMMAND = "docker compose --profile bot run --rm bot sigbot setup"

DONE, TODO, WAITING = "done", "todo", "waiting"

# Common short names the tz database's country table does not spell the way people type them.
COUNTRY_ALIASES = {
    "AE": ("uae",),
    "GB": ("united kingdom", "uk", "great britain", "england"),
    "KR": ("south korea", "republic of korea"),
    "KP": ("north korea",),
    "RU": ("russian federation",),
    "US": ("usa", "us", "america", "united states of america"),
    "VN": ("viet nam",),
}


def _read(store: Store, key: str) -> str:
    raw = store.read_setting(key)
    return json.loads(raw) if raw else ""


def saved_identity(store: Store) -> tuple[str, str]:
    """The bot account setup saved: (number, uuid), "" for whatever is not saved."""
    return _read(store, NUMBER_KEY), _read(store, UUID_KEY)


def save_identity(store: Store, number: str, uuid: str) -> None:
    store.write_setting(NUMBER_KEY, json.dumps(number))
    store.write_setting(UUID_KEY, json.dumps(uuid))


def saved_endpoint(store: Store) -> tuple[str, str]:
    """The model endpoint setup saved: (base URL, key), "" for whatever is not saved."""
    return _read(store, ENDPOINT_KEY), _read(store, MODEL_KEY_KEY)


def save_endpoint(store: Store, base_url: str, key: str) -> None:
    """Save a model endpoint and the key typed for it. The URL is saved even when a file already
    sets it: it records which endpoint the key belongs to."""
    store.write_setting(ENDPOINT_KEY, json.dumps(base_url))
    store.write_setting(MODEL_KEY_KEY, json.dumps(key))


def save_reply_model_confirmation(store: Store, base_url: str, model: str) -> None:
    """Remember that the operator deliberately chose `model` for this endpoint in setup.

    The catalogue remains the catalogue: a later mismatch is still shown as a warning. This only
    keeps a consciously typed id (for an endpoint whose list is incomplete) from becoming an
    impossible setup step every time the console opens.
    """
    store.write_setting(MODEL_CONFIRMED_KEY, json.dumps({"endpoint": base_url.rstrip("/"), "model": model}))


def reply_model_confirmed(store: Store, base_url: str, model: str) -> bool:
    """Whether the current model is the one setup most recently confirmed for this endpoint."""
    raw = store.read_setting(MODEL_CONFIRMED_KEY)
    try:
        saved = json.loads(raw) if raw else {}
    except ValueError:
        return False
    return saved == {"endpoint": base_url.rstrip("/"), "model": model}


def saved_timezone(store: Store) -> str:
    return _read(store, TIMEZONE_KEY)


def save_timezone(store: Store, zone: str) -> None:
    store.write_setting(TIMEZONE_KEY, json.dumps(zone))


def endpoint_host(url: str) -> str:
    return (urlsplit(url or "").hostname or "").lower()


def settable(cfg: Config, key: str) -> bool:
    """Whether setup may set this key: no file sets it. A value in config.yaml or the environment
    always wins, so saving another one in the database would change nothing."""
    return key in cfg.missing or key in cfg.saved


def adopt_saved(cfg: Config, store: Store) -> None:
    """Fill from the database whatever `sigbot setup` saved there and config.yaml and the
    environment leave unset: the bot's Signal account, the model endpoint and its key, the timezone.

    The account is a pair, and a pair half set in a file is left alone: a number from one place
    and a UUID from another could name two different accounts. The saved model key is used only
    with the endpoint it was typed for: if a file names an endpoint on another host, the key stays
    unused."""
    def take(**values: str) -> None:
        for key, value in values.items():
            setattr(cfg, key, value)
        cfg.missing = tuple(key for key in cfg.missing if key not in values)
        cfg.saved = tuple(dict.fromkeys((*cfg.saved, *values)))

    number, uuid = saved_identity(store)
    if number and uuid and all(settable(cfg, key) for key in IDENTITY_KEYS):
        take(bot_number=number, bot_uuid=uuid)
    base_url, key = saved_endpoint(store)
    if base_url and settable(cfg, "llm_base_url"):
        take(llm_base_url=base_url)
    if key and settable(cfg, "llm_api_key") and cfg.llm_base_url and endpoint_host(cfg.llm_base_url) == endpoint_host(base_url):
        take(llm_api_key=key)
    zone = saved_timezone(store)
    if zone and settable(cfg, "timezone"):
        take(timezone=zone)


def blocker(cfg: Config, keys: tuple[str, ...] = SETUP_KEYS) -> str:
    """Why the bot or a command cannot run yet, for the `keys` it needs: what is still missing
    after adopt_saved, and the two ways to settle it. "" when nothing is missing."""
    lacking = [key for key in keys if key in cfg.missing]
    whats, wheres = [], []
    if any(key in lacking for key in ENDPOINT_KEYS):
        whats.append("no model key" if "llm_base_url" not in lacking else "no model endpoint and key")
        wheres.append("LLM_BASE_URL and its key in .env")
    if "timezone" in lacking:
        whats.append("no timezone")
        wheres.append("timezone in config.yaml")
    if any(key in lacking for key in IDENTITY_KEYS):
        whats.append("no Signal account for the bot")
        wheres.append("BOT_NUMBER and BOT_UUID in .env")
    if not whats:
        return ""
    return f"{', '.join(whats)} — run `sigbot setup` (Docker: {SETUP_COMMAND}), or set {', '.join(wheres)}"


def in_docker() -> bool:
    return Path("/.dockerenv").exists()


@dataclass(frozen=True)
class Account:
    """One account on the Signal bridge. `uuid` is "" when the bridge does not report it."""
    number: str
    uuid: str = ""


@dataclass(frozen=True)
class BridgeStatus:
    """What the last look at the Signal bridge found. `checked` False = nobody has looked yet."""
    checked: bool = False
    error: str = ""
    accounts: tuple[Account, ...] = ()

    @property
    def reachable(self) -> bool:
        return self.checked and not self.error


@dataclass(frozen=True)
class ReplyModelStatus:
    """What the endpoint's catalogue says about the configured reply model.

    `checked` False means no catalogue answer is available and the checklist must not infer
    anything. The capability fields are None when the endpoint does not publish them.
    """
    checked: bool = False
    error: str = ""
    found: bool | None = None
    tools: bool | None = None
    images: bool | None = None
    confirmed: bool = False  # the operator deliberately chose this id for this endpoint in setup


@dataclass(frozen=True)
class Step:
    key: str
    title: str
    state: str     # DONE, TODO, or WAITING on an earlier step
    summary: str   # one line for the list: the value when done, what is missing otherwise
    how: str       # what to do about it, for the detail pane
    required: bool = True
    action: str = ""  # the in-console action Enter runs; "" = settled in a file, outside the console


@dataclass(frozen=True)
class TimezoneChoice:
    """One selectable timezone, with a human-facing label and the text filtering searches."""
    zone: str
    label: str
    search: str
    country_search: str
    zone_search: str


def _commands(docker: bool) -> dict[str, str]:
    if docker:
        return {
            "setup": SETUP_COMMAND,
            "bridge": "docker compose up -d signal-api",
            "start": "docker compose --profile bot up -d",
        }
    return {"setup": "sigbot setup", "bridge": "docker compose up -d signal-api", "start": "python -m sigbot"}


def start_command(docker: bool) -> str:
    return _commands(docker)["start"]


def timezone_error(name: str) -> str:
    """Why `name` cannot be the timezone; "" when it is a zone name this system knows."""
    try:
        ZoneInfo(name)
    except Exception:
        return f"{name!r} is not a timezone name"
    return ""


def canonical_timezone(name: str) -> str:
    """The zone name as the tz database spells it, whatever case it was typed in; unchanged when
    no zone has that name."""
    return next((zone for zone in available_timezones() if zone.lower() == name.lower()), name)


def _tz_table_lines(name: str) -> list[str]:
    """Lines of one tzdb metadata table from the same zoneinfo installation Python is using."""
    for root in TZPATH:
        path = Path(root) / name
        if path.is_file():
            try:
                return [line for line in path.read_text(encoding="utf-8").splitlines()
                        if line and not line.startswith("#")]
            except OSError:
                return []
    return []


def _country_names() -> dict[str, str]:
    names = {}
    for line in _tz_table_lines("iso3166.tab"):
        code, _, name = line.partition("\t")
        if code and name:
            names[code] = name
    return names


def _zone_rows() -> list[tuple[tuple[str, ...], str, str]]:
    """(country codes, zone, comment) rows. zone.tab names each country's own zone; zone1970.tab
    is the newer fallback on systems that no longer ship it."""
    lines = _tz_table_lines("zone.tab") or _tz_table_lines("zone1970.tab")
    rows = []
    for line in lines:
        parts = line.split("\t")
        if len(parts) >= 3:
            rows.append((tuple(parts[0].split(",")), parts[2], parts[3] if len(parts) > 3 else ""))
    return rows


def _offset_label(zone: str, now: datetime) -> str:
    try:
        offset = now.astimezone(ZoneInfo(zone)).utcoffset()
    except Exception:
        return ""
    minutes = int((offset.total_seconds() if offset else 0) // 60)
    sign = "+" if minutes >= 0 else "-"
    minutes = abs(minutes)
    return f"UTC{sign}{minutes // 60:02d}:{minutes % 60:02d}"


@lru_cache(maxsize=1)
def timezone_choices() -> tuple[TimezoneChoice, ...]:
    """The selectable real-world zones, labelled and indexed with country names from the tzdb.

    The metadata tables are part of the same tzdata installation `available_timezones` reads. If
    they are absent, the picker still lists zones; it only loses country-name filtering."""
    available = set(available_timezones())
    countries = _country_names()
    grouped: dict[str, dict[str, list[str]]] = {}
    for codes, zone, comment in _zone_rows():
        if zone not in available:
            continue
        entry = grouped.setdefault(zone, {"countries": [], "aliases": [], "comments": []})
        for code in codes:
            name = countries.get(code, "")
            if name and name not in entry["countries"]:
                entry["countries"].append(name)
            for term in COUNTRY_ALIASES.get(code, ()):
                if term not in entry["aliases"]:
                    entry["aliases"].append(term)
        if comment and comment not in entry["comments"]:
            entry["comments"].append(comment)
    if "UTC" in available and "UTC" not in grouped:
        grouped["UTC"] = {"countries": [], "aliases": ["coordinated universal time"], "comments": []}
    if not grouped:
        grouped = {zone: {"countries": [], "aliases": [], "comments": []} for zone in sorted(available)}

    now = datetime.now(UTC)
    choices = []
    for zone, entry in grouped.items():
        offset = _offset_label(zone, now)
        country_label = ", ".join(entry["countries"][:2])
        if len(entry["countries"]) > 2:
            country_label += f" +{len(entry['countries']) - 2} more"
        place = country_label or ("Coordinated Universal Time" if zone == "UTC" else "")
        label = f"{place} — {zone} ({offset})" if place else f"{zone} ({offset})"
        zone_search = f"{zone} {zone.replace('_', ' ')}"
        country_search = " ".join([*entry["countries"], *entry["aliases"]])
        search = " ".join([zone_search, country_search, *entry["comments"], offset.removeprefix("UTC")])
        choices.append(TimezoneChoice(zone, label, search, country_search, zone_search))
    return tuple(sorted(choices, key=lambda choice: choice.label.lower()))


def _terms(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def _text_matches(terms: list[str], text: str) -> bool:
    words = _terms(text)
    return all(any(word == term if len(term) <= 2 else word.startswith(term) for word in words)
               for term in terms)


def match_timezones(query: str, choices: tuple[TimezoneChoice, ...] | None = None) -> list[TimezoneChoice]:
    """Choices matching every word-like part of `query`, with country matches before zones and
    incidental matches in the tzdb's descriptive comments."""
    choices = timezone_choices() if choices is None else choices
    terms = _terms(query)
    if not terms:
        return list(choices)
    ranked = []
    for choice in choices:
        if _text_matches(terms, choice.country_search):
            rank = 0
        elif _text_matches(terms, choice.zone_search):
            rank = 1
        elif _text_matches(terms, choice.search):
            rank = 2
        else:
            continue
        ranked.append((rank, choice.label.lower(), choice))
    return [choice for _, _, choice in sorted(ranked, key=lambda item: (item[0], item[1]))]


def endpoint_error(url: str) -> str:
    """Why `url` cannot be a model endpoint; "" when it is an http(s) URL with a host."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return "That is not a URL: it starts with https:// (or http://) and names a host."
    return ""


def checklist(cfg: Config, settings, bridge: BridgeStatus, docker: bool = False,
              model_status: ReplyModelStatus | None = None) -> list[Step]:
    """Every setup step in the order a new install meets them. `settings` is None until the
    database exists; `cfg` is the deploy-time Config with its `missing` keys."""
    run = _commands(docker)
    reopen = f"Then close this console and open it again ({run['setup']}): files are read at start."
    steps: list[Step] = []

    # 1. the database: everything setup saves goes into it
    steps.append(Step(
        "database", "Database", DONE if settings is not None else TODO,
        cfg.db_path if settings is not None else "not created yet",
        "The database holds the chat history, every runtime setting, and what you enter in this "
        "checklist. Creating it copies the runtime values in config.yaml into it once; after that "
        "they are changed in the Settings tab.\n\n"
        "Press Enter to create it now.",
        action="create_database"))

    # 2. the model endpoint and its key
    lacking = [key for key in ENDPOINT_KEYS if key in cfg.missing]
    here = [key for key in ENDPOINT_KEYS if settable(cfg, key)]
    host = endpoint_host(cfg.llm_base_url) or cfg.llm_base_url
    model_how = "The bot answers through an OpenAI-compatible model endpoint, and needs its key.\n\n"
    if not here:
        model_how += "Both are set in .env (LLM_BASE_URL and its key): change them there. " + reopen
    elif here == ["llm_api_key"]:
        model_how += (f"Press Enter and paste the key for {host}, the endpoint LLM_BASE_URL in .env names. "
                      "It is saved in the database. To use another endpoint, change LLM_BASE_URL in "
                      ".env, or empty it to choose the endpoint here.")
    elif here == ["llm_base_url"]:
        model_how += ("Press Enter to type the endpoint that the key in .env (LLM_API_KEY) is for. "
                      "It is saved in the database; LLM_BASE_URL in .env wins over it.")
    else:
        model_how += ("Press Enter to type the endpoint and paste its key. OpenRouter is filled in to "
                      "start with; any other OpenAI-compatible URL works, for example "
                      "https://api.openai.com/v1 for OpenAI (an API key, not a ChatGPT subscription). "
                      "Both are saved in the database; LLM_BASE_URL and a key in .env win over them.")
    if here:
        model_how += "\n\nA bot that is already running uses a change from its next start."
    if not lacking:
        model_state = DONE
        model_summary = f"key for {host} ({'saved by setup' if 'llm_api_key' in cfg.saved else 'from .env'})"
    elif settings is None:
        model_state, model_summary = WAITING, "needs the database"
    else:
        model_state = TODO
        model_summary = {("llm_base_url",): "no endpoint yet", ("llm_api_key",): f"no key for {host}"}.get(
            tuple(lacking), "no endpoint or key yet")
    steps.append(Step("model_key", "Model key", model_state, model_summary, model_how,
                      action="model_key" if here else ""))

    # 3. the timezone
    zone_here = settable(cfg, "timezone")
    zone_error = timezone_error(cfg.timezone) if cfg.timezone else "not set"
    zone_how = "Reminders and the nightly journal run on local time.\n\n"
    if zone_here:
        zone_how += ("Press Enter and choose your country or nearest city from the list; typing "
                     "there only filters the choices. It is saved in the database; a timezone in "
                     "config.yaml wins over it.\n\nA bot that is already running uses a new timezone "
                     "from its next start.")
    else:
        zone_how += "It is set in config.yaml (timezone): change it there. " + reopen
    if not zone_error:
        zone_state = DONE
        zone_summary = f"{cfg.timezone} ({'saved by setup' if 'timezone' in cfg.saved else 'from config.yaml'})"
    elif zone_here and settings is None:
        zone_state, zone_summary = WAITING, "needs the database"
    else:
        zone_state, zone_summary = TODO, zone_error
    steps.append(Step("timezone", "Timezone", zone_state, zone_summary, zone_how,
                      action="timezone" if zone_here else ""))

    # 4. the reply model
    model = settings.get("model") if settings is not None else ""
    if settings is None:
        model_state, model_summary = WAITING, "needs the database"
    elif lacking:
        model_state, model_summary = WAITING, "needs the model endpoint and key"
    else:
        model_state, model_summary = (DONE, model) if model else (TODO, "none chosen")
    model_note = ""
    if settings is not None and model and model_status is not None and model_status.checked:
        if model_status.error:
            model_summary = f"{model} (unchecked)"
            model_note = (f"The endpoint's model list could not be read, so {model} could not be checked: "
                          f"{model_status.error}")
        elif model_status.found is False:
            if model_status.confirmed:
                model_summary = f"{model} (not in catalog)"
                model_note = (f"You confirmed {model} yourself, but the endpoint's current model list does "
                              "not contain it. Replies will fail if the list is right.")
            else:
                model_state, model_summary = TODO, "not served by the endpoint"
                model_note = (f"The endpoint's current model list does not contain {model}. It may have been "
                              "retired or renamed; press Enter and choose one it does serve.")
        elif model_status.tools is False:
            if model_status.confirmed:
                model_summary = f"{model} (no tool calling)"
                model_note = (f"You confirmed {model} yourself, but the endpoint says it has no tool calling. "
                              "sigbot's memory, reminders, search and other tools will not work with it.")
            else:
                model_state, model_summary = TODO, "no tool calling"
                model_note = (f"The endpoint says {model} has no tool calling. sigbot's memory, reminders, "
                              "search and other tools need that; press Enter and choose a tool-capable model.")
        elif model_status.images is False and not settings.get("vision_model"):
            model_summary = f"{model} (text only)"
            model_note = (f"The endpoint says {model} takes no images. Photos will fail unless a vision "
                          "model is configured; prefer a model with image input.")
    model_how = ("The model that writes the bot's replies, by the id your endpoint knows it under. Model "
                 "catalogs change, so this step reads the endpoint's live list instead of trusting a "
                 "hardcoded example.\n\n"
                 "Press Enter to choose one, or to type an id yourself when the endpoint's list is incomplete.")
    if model_note:
        model_how += "\n\n" + model_note
    steps.append(Step("reply_model", "Reply model", model_state, model_summary, model_how, action="edit_model"))

    # 5. the Signal bridge
    if "signal_api_url" in cfg.missing:
        bridge_state, bridge_summary = TODO, "no SIGNAL_API_URL in .env"
    elif not bridge.checked:
        bridge_state, bridge_summary = TODO, "checking…"
    elif bridge.error:
        bridge_state, bridge_summary = TODO, f"not reachable: {bridge.error}"
    else:
        bridge_state, bridge_summary = DONE, cfg.signal_api_url
    steps.append(Step(
        "bridge", "Signal bridge", bridge_state, bridge_summary,
        "The bot talks to Signal through the signal-api container.\n\n"
        f"Start it with:  {run['bridge']}\n"
        "It needs half a minute before it answers. Press Enter to look again.",
        action="check_bridge"))

    # 6. the bot's own Signal account
    identity = bool(cfg.bot_number and cfg.bot_uuid)
    saved = settings is not None and saved_identity(settings.store) == (cfg.bot_number, cfg.bot_uuid)
    on_bridge = {account.number for account in bridge.accounts}
    if identity and bridge.reachable and cfg.bot_number not in on_bridge:
        account_state, account_summary = TODO, f"the bridge has no account {cfg.bot_number}"
    elif identity:
        account_state = DONE
        account_summary = f"{cfg.bot_number} ({'saved by setup' if saved else 'from .env'})"
    elif settings is None:
        account_state, account_summary = WAITING, "needs the database"
    elif not bridge.reachable:
        account_state, account_summary = WAITING, "needs the Signal bridge"
    else:
        account_state, account_summary = TODO, "no number yet"
    steps.append(Step(
        "account", "Bot's Signal account", account_state, account_summary,
        "The bot needs a Signal account of its own. Two ways to get one:\n\n"
        "Register a number: a spare number that can receive one SMS or call. You type the number, "
        "solve a captcha in a browser, and type the code Signal sends.\n\n"
        "Link to an existing account: scan a QR code with a phone that already has Signal. The bot "
        "then reads and writes as that account.\n\n"
        "Press Enter to start. The number and its id are saved in the database.",
        action="account"))

    # 7. the operator: the person who owns this install
    if settings is None or not identity:
        operator_state = WAITING
        operator_summary = "needs the database" if settings is None else "needs the bot's Signal account"
    else:
        operator, allowed = settings.get("operator"), settings.get("dm_allowlist")
        if operator and operator in allowed:
            operator_state, operator_summary = DONE, settings.name_of(operator) or operator
        elif operator:
            operator_state, operator_summary = TODO, "the operator is not on dm_allowlist"
        else:
            operator_state, operator_summary = TODO, "the bot does not know who you are yet"
    steps.append(Step(
        "operator", "You (the operator)", operator_state, operator_summary,
        "The bot answers private messages only from people on its allowlist, and sends its own "
        "notices to one operator. Both should be you.\n\n"
        "Send the bot any private message from your phone, then press Enter here and pick yourself "
        "from the people it has seen.",
        action="operator"))

    # 8. a group (optional: private chat works without one)
    if settings is None or not identity:
        group_state = WAITING
        group_summary = "needs the database" if settings is None else "needs the bot's Signal account"
    else:
        groups = settings.get("group_ids")
        group_state = DONE if groups else TODO
        group_summary = f"{len(groups)} group{'s' if len(groups) != 1 else ''}" if groups else "none (optional)"
    steps.append(Step(
        "groups", "Groups", group_state, group_summary,
        "Being added to a group is not enough: the bot answers only in the groups chosen here.\n\n"
        "Add the bot's number to a group from your phone, then press Enter and tick the group. "
        "Private chat works without any group.",
        required=False, action="groups"))
    return steps


def outstanding(steps: list[Step]) -> list[Step]:
    """The required steps that are not done."""
    return [step for step in steps if step.required and step.state != DONE]


def needs_setup(cfg: Config, settings) -> bool:
    """Whether the console should open on the Setup tab: something required is still open, judged
    without looking at the Signal bridge (an unreachable bridge is a running-state problem, not an
    unfinished install)."""
    steps = checklist(cfg, settings, BridgeStatus())
    return any(step.key != "bridge" for step in outstanding(steps))
