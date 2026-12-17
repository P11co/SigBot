from __future__ import annotations

import asyncio
import functools
import logging
import os
import sqlite3
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

import httpx
from dotenv import load_dotenv

from sigbot.bot import Bot
from sigbot.brain import Brain, Captioner
from sigbot.checks import Catalogue
from sigbot.config import SETUP_KEYS, config_path, load_config
from sigbot.console import CONSOLE_MAX_AGE, PUMP_BEAT_SECONDS, ConsoleError, database_busy, resolve_sender
from sigbot.event_dump import EventDumper
from sigbot.hearing import Transcriber
from sigbot.journal import Journal
from sigbot.links import Links
from sigbot.memory import MemoryStore, migrate_db_memories
from sigbot import model_catalogue
from sigbot.model_choice import THINK_MODEL_NAME, think_model
from sigbot.onboarding import adopt_saved, blocker
from sigbot.decisions import DecisionClient, decisions_url
from sigbot.deciders import startup_warning
from sigbot.honesty import HonestyCheck
from sigbot.reply_gate import ReplyGate
from sigbot.heartbeat import Heartbeat
from sigbot.models import Message, parse_envelope
from sigbot.providers import build_llm, split
from sigbot.redo import Offers
from sigbot.router import Router
from sigbot.scheduler import run_scheduler
from sigbot.signal_client import SignalClient
from sigbot.settings import Settings
from sigbot.store import Store
from sigbot.tasks import TASK_TOOLS, Tasks
from sigbot.tools import Tool, ToolRegistry
from sigbot.tools.actions import action_tools
from sigbot.tools.bill import bill_tools
from sigbot.tools.catch_up import catch_up_tool
from sigbot.tools.history import history_tools
from sigbot.tools.inspect_image import inspect_image_tool
from sigbot.tools.lookup_help import lookup_help_tool
from sigbot.tools.inspect_source import inspect_source_tool
from sigbot.tools.members import group_members_tool
from sigbot.tools.memory import memory_tools
from sigbot.tools.point_to import point_to_tool
from sigbot.tools.read_file import read_file_tool
from sigbot.tools.read_link import read_link_tool
from sigbot.tools.think import Thinker
from sigbot.tools.reminders import reminder_tools
from sigbot.tools.web_search import search_provider_in_use, web_search_tool
from sigbot.voice import Voice

log = logging.getLogger("sigbot")
_tasks: set[asyncio.Task] = set()

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
LOG_DIR = Path("data/logs")
LOG_FILE_BYTES = 2 * 1024 * 1024
LOG_BACKUPS = 4  # sigbot.log + 4 rotated files = 5 files of 2 MB


async def pump(
    signal: SignalClient, router: Router, event_dumper: EventDumper | None = None, heartbeat: Heartbeat | None = None
) -> None:
    """Feed events to the router; each message gets its own task so slow LLM calls don't block logging."""
    dumper = event_dumper or EventDumper.from_env()
    async for event in signal.receive():
        if heartbeat is not None:
            heartbeat.write()  # any frame at all proves the receive pipeline is alive
        dumper.write(event)
        try:
            msg = parse_envelope(event)
        except Exception as e:
            # wire input: one malformed event must not kill the pump. Keys only — never content.
            keys = sorted((event.get("envelope") or {}).keys()) if isinstance(event, dict) else []
            log.warning("dropping an event it can't parse (%s); envelope keys: %s", type(e).__name__, keys)
            continue
        if msg is None:
            continue
        handler = router.on_event if hasattr(router, "on_event") else router.on_message
        task = asyncio.create_task(handler(msg))
        _tasks.add(task)
        task.add_done_callback(_finished)


async def console_pump(store: Store, router: Router, poll: float = 1.0,
                       max_age: float = CONSOLE_MAX_AGE) -> None:
    """Admit console-typed messages into the same router path as Signal messages.

    Rows are parsed and resolved before they are claimed, then deleted before router admission:
    delivery is at-most-once, matching the Signal pump. SQLite lock contention leaves the pending
    rows untouched and retries the batch in order.

    Every pass records a heartbeat (Store.console_pump_beat): the console queues text only while one
    is fresh. A row older than `max_age` seconds is dropped unanswered: it was typed while no bot was
    reading, and an answer now would reply to something long past.
    """
    last_beat = None
    while True:
        try:
            if last_beat is None or time.monotonic() - last_beat >= PUMP_BEAT_SECONDS:
                store.console_pump_beat()
                last_beat = time.monotonic()
            now = time.time() * 1000
            for row in store.console_pending():
                if now - row["ts"] > max_age * 1000:
                    if store.console_delete(row["ts"]):
                        log.warning("dropped a console message typed %d min ago, while no bot was reading it",
                                    (now - row["ts"]) // 60000)
                    continue
                msg = None
                try:
                    raw_uuid, raw_number = row["sender_uuid"], row["sender_number"]
                    if (not all(value is None or isinstance(value, str) for value in (raw_uuid, raw_number))
                            or not isinstance(row["sender_name"], str) or not isinstance(row["text"], str)):
                        raise ConsoleError("invalid console inbox fields")
                    uuid, number = resolve_sender(store, raw_uuid, raw_number)
                    chat = uuid or number
                    assert chat is not None
                    timer = store.chat_state(chat)["timer_seconds"]
                    msg = Message(timestamp=row["ts"], sender_uuid=uuid, sender_number=number,
                                  sender_name=row["sender_name"], text=row["text"], expires_in=timer)
                except ConsoleError:
                    pass
                if not store.console_delete(row["ts"]):
                    continue  # another console pump won the claim; only that pump may admit this row
                if msg is None:
                    log.warning("dropping malformed console inbox row keys=ts,sender_uuid,sender_number")
                    continue
                task = asyncio.create_task(router.on_message(msg))
                _tasks.add(task)
                task.add_done_callback(_finished)
        except sqlite3.OperationalError as exc:
            if not database_busy(exc):
                raise
            log.warning("console inbox is busy; retrying")
        await asyncio.sleep(poll)


def _finished(task: asyncio.Task) -> None:
    _tasks.discard(task)
    if not task.cancelled() and task.exception():
        log.error("message handling failed", exc_info=task.exception())


def prune_once(cfg, store, now: float) -> int:
    """Delete logged messages older than history_days (0 = keep forever). Timestamps are in ms."""
    if cfg.history_days <= 0:
        return 0
    return store.prune(int((now - cfg.history_days * 86400) * 1000))


def dead_yaml_warnings(cfg) -> list[str]:
    """The legacy-key warnings, gated: on the seeding startup the yaml keys are CONSUMED, so warning
    that they're ignored would be a lie — they fire from the second startup on. Extracted so the suite can pin
    the gate: an inversion here would warn about keys that were just used."""
    return [] if cfg.first_run else cfg.warnings_for_legacy(cfg.cfg.legacy)


async def reconcile_once(cfg, store, memory, signal, now_ts: int, startup: bool = False):
    """One reconciliation pass and everything that follows from it: the served groups' names,
    members and member profile names (groups.reconcile), operator notices for removals and
    returns, the join notice for newly seen groups. A failed or non-authoritative read changes
    nothing."""
    from sigbot import groups as gl
    from sigbot.bot import post
    from sigbot.disclosure import join_notice
    from sigbot.signal_client import group_recipient

    out = await gl.reconcile(cfg, store, signal, now_ts)
    if out is None:
        return None
    if startup:
        for gid in out.never_seen:
            log.warning("a group in group_ids has never been seen (handle %s) — wrong id, or the bot was never added", gl.handle_of(gid))
        for gid in cfg.group_ids:
            if store.chat_state(gid)["first_seen_at"]:
                log.info("serving %s: %s", cfg.group_names.get(gid) or "unnamed group",
                         ", ".join(cfg.names_in(gid)) or "no members known yet")
    for gid in out.removals:
        st = store.chat_state(gid)
        log.warning("removal confirmed for group handle %s; operator notified", gl.handle_of(gid))
        await gl.dm_operator(cfg, store, signal, cfg, gl.removal_notice(store, gid, now_ts, st["removed_at"] + gl.GRACE_SECONDS))
    for gid in out.returned:
        await gl.dm_operator(cfg, store, signal, cfg, gl.return_notice(store, gid))
    for gid in out.seen + out.reborn:
        if store.chat_state(gid)["notice_sent_at"]:
            continue
        try:
            await post(signal, store, cfg, group_recipient(gid), gid, join_notice(cfg))
            store.mark_notice_sent(gid, now_ts)
        except Exception:
            log.exception("join notice posting failed for one group; retried at the next pass")
    return out


LIFECYCLE_PERIOD = 300  # five minutes: local API reads are free, and group_ids edits propagate fast


async def lifecycle_loop(cfg, store, memory, signal) -> None:
    """Recurring reconciliation plus the erasure sweep. Nothing here ever throws."""
    from sigbot import groups as gl
    while True:
        await asyncio.sleep(LIFECYCLE_PERIOD)
        try:
            now = int(time.time())
            await reconcile_once(cfg, store, memory, signal, now)
            erased = await gl.sweep(cfg, store, memory, signal, cfg, now,
                                    attachments_dir=cfg.get("attachments_dir") or None,
                                    events_dir="data/events",
                                    archive_dir=cfg.get("archive_dir") or None)
            for handle in erased:
                await gl.dm_operator(cfg, store, signal, cfg,
                                     f"Erasure complete for removed group {handle} — nothing stored for it remains live.")
        except Exception:
            log.exception("lifecycle pass failed; next in five minutes")


async def timer_notice_poster(cfg, store, signal, chat: str, text: str) -> None:
    """The Router's disclosure channel: posts to the group, or to the DM itself."""
    from sigbot.bot import post
    from sigbot.signal_client import group_recipient
    recipient = group_recipient(chat) if cfg.serves(chat) else chat
    await post(signal, store, cfg, recipient, chat, text)


async def prune_loop(cfg, store) -> None:
    while True:
        try:
            if n := prune_once(cfg, store, time.time()):
                log.info("pruned %d old messages", n)
        except Exception:
            log.exception("pruning failed")
        await asyncio.sleep(3600)


async def fetch_catalogue(
    http: httpx.AsyncClient, base_url: str, tries: int = 3, pause: float = 5, api_key: str = ""
) -> Catalogue:
    """The provider's model list, retried a few times: it's what tells which models are text-only."""
    catalogue = await Catalogue.fetch(http, base_url, api_key)
    for _ in range(tries - 1):
        if catalogue.models is not None:
            break
        await asyncio.sleep(pause)
        catalogue = await Catalogue.fetch(http, base_url, api_key)
    return catalogue


async def fetch_catalogues(cfg, http: httpx.AsyncClient, env=os.environ) -> dict[str | None, Catalogue]:
    """Model lists by provider name (None = llm_base_url)."""
    key = getattr(cfg, "llm_api_key", "") if model_catalogue.enabled(cfg) else ""
    catalogues = {None: await fetch_catalogue(http, cfg.llm_base_url, api_key=key)}
    for name, p in cfg.providers.items():
        catalogues[name] = await fetch_catalogue(http, p["base_url"], api_key=env.get(p.get("key_env", ""), ""))
    return catalogues


def check_models(cfg, catalogues: dict[str | None, Catalogue]) -> None:
    """Log what's wrong with the configured models, and note which models /model offers are text-only
    (a chat that picks one ignores photos and says so). Providers that don't publish capabilities (for example
    NVIDIA NIM) only get checked for the id; list their text-only models in text_only_models."""
    for name, catalogue in catalogues.items():
        if catalogue.models is None:
            log.warning("couldn't check the %s models (%s); text-only ones are only those in text_only_models",
                        name or "default", catalogue.error)

    def look_up(model: str) -> tuple[Catalogue, str]:
        name, real = split(cfg, model)
        return catalogues[name], real

    def warn(model: str, prefix: str = "", images: bool = True) -> None:
        catalogue, real = look_up(model)
        if catalogue.models is not None:
            for warning in catalogue.warnings(real, images=images):
                log.warning("%s%s", prefix, warning)

    warn(cfg.model)
    if cfg.vision_model and cfg.vision_model != "none":
        warn(cfg.vision_model, "vision model: ")
    for model in cfg.models:
        if model != cfg.model:
            warn(model, "models list: ", images=False)
        catalogue, real = look_up(model)
        if catalogue.info(real).images is False and model not in cfg.text_only_models:
            cfg.set("text_only_models", [*cfg.text_only_models, model])
    if cfg.text_only_models:
        log.info("text-only models (photos ignored): %s", ", ".join(cfg.text_only_models))
    for model in cfg.transcribe_models:
        catalogue, real = look_up(model)
        if catalogue.models is not None and catalogue.info(real).audio is False:
            log.warning("transcribe model: %s: no audio input", real)
    if cfg.transcribe_models and all(look_up(m)[0].info(look_up(m)[1]).found is False for m in cfg.transcribe_models):
        log.warning("transcribe models: none of the configured models is reachable")
    # Only bare names go to the thinker container, which accepts nothing else, and only when THINK_URL
    # names one; every other id runs in-process through the provider client in its provider's own form.
    bad_names = [n for n in cfg.think_models
                 if cfg.think_url and "/" not in n and not THINK_MODEL_NAME.fullmatch(n)]
    for name in bad_names:
        log.warning("think_models: left out %r, the thinker refuses it (lowercase letters, digits, . _ - only)", name)
    if bad_names:
        cfg.set("think_models", [n for n in cfg.think_models if n not in bad_names])


def build_tools(
    cfg, store, web_http: httpx.AsyncClient, memory: MemoryStore, links: Links | None = None,
    signal: SignalClient | None = None, llm=None, transcriber: Transcriber | None = None, persona: str = "",
    rehearse: bool = True,
) -> list[Tool]:
    """Tools for replies to messages (the nightly journal has its own: memory tools only)."""
    tools: list[Tool] = []
    tools.append(lookup_help_tool(cfg, store))
    tools.append(inspect_source_tool())
    tools += history_tools(store, transcriber, cfg.name_of, cfg=cfg)
    if llm is not None:  # catch_up summarises long stretches with extra model calls
        tools.append(catch_up_tool(store, llm, cfg, memory))
    # Search tools exist only when search is configured now: capabilities() and create_reminder's needs
    # check go by which tools exist, so an unconfigured deployment never claims to search.
    provider = search_provider_in_use(cfg.search_provider, cfg.search_api_keys)
    if provider:
        tools.append(web_search_tool(cfg, web_http))
    if cfg.link_reader == "tavily":
        if provider == "tavily":
            tools.append(read_link_tool(store, cfg, web_http))
        else:
            # Tavily link reading needs Tavily keys; with another provider configured the keys
            # would be sent to Tavily for nothing — refuse rather than leak them across providers.
            log.warning("link_reader is tavily but web search isn't configured with tavily (search_provider %r); "
                        "link reading disabled", cfg.search_provider)
    elif cfg.link_reader != "off":
        log.warning("unknown link_reader %r; link reading disabled", cfg.link_reader)
    tools += memory_tools(memory, links)
    # create_reminder names the tools a task will have, so the model can say up front whether a job can
    # be scheduled. Derived by building the task toolset itself — a hand-filtered list drifts.
    task_tool_objects = build_task_tools(cfg, store, web_http, memory, signal)
    tools.append(next(t for t in task_tool_objects if t.name == "group_members"))  # the same object tasks use
    task_names = [t.name for t in task_tool_objects]
    # A task is rehearsed the moment it's made — the asker sees whether it can work while they're
    # still there. The rehearsal runner shares nothing with the scheduler's but the store.
    rehearser = None
    if llm is not None and rehearse:
        rehearser = Tasks(cfg, store, llm, persona, task_tool_objects, memory).rehearse
    tools += reminder_tools(store, task_tools=task_names, rehearse=rehearser)
    tools += bill_tools()
    if signal is not None:
        tools += action_tools(signal, store, cfg.bot_uuid, cfg.bot_name, cfg.name_of)
        caption = Captioner(cfg, store, llm, signal.attachment) if llm is not None else None
        tools.append(point_to_tool(store, signal, cfg, caption, transcriber))
        tools.append(read_file_tool(store, signal.attachment, cfg, llm))
        if llm is not None:
            tools.append(inspect_image_tool(store, signal.attachment, cfg, llm))
    return tools


def build_task_tools(cfg, store, web_http: httpx.AsyncClient, memory: MemoryStore, signal=None) -> list[Tool]:
    """What a scheduled task may use while it runs with nobody there (sigbot.tasks): lookups only, and
    memory tools without /link access, so it never reaches another chat."""
    tools = history_tools(store, name_of=cfg.name_of, cfg=cfg)
    if search_provider_in_use(cfg.search_provider, cfg.search_api_keys):
        tools.append(web_search_tool(cfg, web_http))
    from sigbot.tools.actions import poll_results_tool
    tools.append(poll_results_tool(store, cfg.name_of))  # read-only: a task may report a tally, never close
    tools.append(group_members_tool(cfg, store, signal))
    return tools + [t for t in memory_tools(memory) if t.name in TASK_TOOLS]


def build_router(
    cfg, store, llm, persona: str, signal: SignalClient, web_http: httpx.AsyncClient, memory: MemoryStore,
    model_state=None,
) -> Router:
    links = Links(store, signal)
    thinker = Thinker(store, web_http, cfg, signal=signal, llm=llm) if (cfg.think_url or cfg.think_models) else None
    transcriber = Transcriber(cfg, store, llm, signal.attachment)
    tools = ToolRegistry(build_tools(cfg, store, web_http, memory, links, signal, llm, transcriber, persona)
                         + ([thinker.tool()] if thinker else []),
                         # Network reads fail fast enough for the model to try another way; everything else
                         # gets the generous default (a half-cancelled action is worse than a slow one).
                         timeouts={"web_search": 20.0, "read_link": 20.0})
    # decisions_url is "" unless LLM_BASE_URL is OpenRouter: then the client never sends anything
    decisions = DecisionClient(web_http, decisions_url(cfg.llm_base_url), cfg.llm_api_key)
    brain = Brain(cfg, store, llm, persona, tools, fetch_attachment=signal.attachment, memory=memory,
                  transcriber=transcriber, honesty=HonestyCheck(decisions, cfg))
    voice = Voice(llm, cfg)  # always built: whether voice is ON is a live read of voice_models
    offers = Offers(store, cfg)
    bot = Bot(cfg, store, signal, brain.reply, links, voice=voice, model_http=web_http, model_state=model_state,
              offers=offers)
    if thinker:
        thinker.say = bot.say  # think_hard answers arrive later, as replies to the request
        thinker.model_for = functools.partial(think_model, cfg, store)
    gate = ReplyGate(decisions, cfg).should_answer  # always wired: an inactive gate answers everything
    async def poster(chat: str, text: str) -> None:
        await timer_notice_poster(cfg, store, signal, chat, text)
    return Router(cfg, store, bot.handle, gate=gate, transcriber=transcriber, process_batch=bot.respond_batch,
                  poster=poster, offers=offers)


async def main() -> None:
    cfg = load_config(config_path(), optional=SETUP_KEYS)
    store = Store(cfg.db_path, sticker_dir=cfg.sticker_packs_dir)
    adopt_saved(cfg, store)  # what `sigbot setup` saved, for whatever the files leave unset
    if missing := blocker(cfg):
        raise SystemExit(missing)
    cfg = Settings(store, cfg)  # runtime settings: the object every consumer holds from here on
    for warning in dead_yaml_warnings(cfg):
        log.warning("%s", warning)
    if warning := startup_warning(cfg):
        log.warning("%s", warning)
    if not cfg.model:
        raise SystemExit("no reply model configured — set it with /admin settings set model <id> "
                         "(config.yaml only seeds it on the very first startup)")
    memory = MemoryStore(cfg.memory_dir, store, cfg=cfg)
    persona = ""  # persona.md was seeded into the settings table at first startup and is never read again
    llm = build_llm(cfg, os.environ, max_retries=2, timeout=90)
    async with (
        httpx.AsyncClient(base_url=cfg.signal_api_url, timeout=60) as signal_http,
        httpx.AsyncClient(timeout=30) as web_http,
    ):
        catalogues = await fetch_catalogues(cfg, web_http)
        check_models(cfg, catalogues)
        model_state = model_catalogue.RefreshState()
        if model_catalogue.enabled(cfg):  # seed the shared free-model snapshot for /model; never on opt-out
            model_catalogue.remember(cfg, catalogues[None])
        signal = SignalClient(signal_http, cfg.bot_number)
        if cfg.get("operator") and cfg.get("operator") not in cfg.get("dm_allowlist"):
            log.warning("operator is not on dm_allowlist — its replies to notices would be dropped")
        await reconcile_once(cfg, store, memory, signal, int(time.time()), startup=True)
        if moved := migrate_db_memories(memory, cfg):  # group name is known now, for the folder name
            log.info("moved %d old memories into memory files", moved)
        router = build_router(cfg, store, llm, persona, signal, web_http, memory, model_state=model_state)
        from sigbot.version import VERSION

        log.info("sigbot %s running as %s with %s (photos: %s)", VERSION, cfg.bot_number, cfg.model, cfg.vision_model or cfg.model)
        journal = Journal(cfg, store, memory, llm)  # catches up now, then nightly at journal_hour
        tasks = Tasks(cfg, store, llm, persona, build_task_tools(cfg, store, web_http, memory, signal), memory)
        heartbeat = Heartbeat(cfg.watchdog_heartbeat) if cfg.watchdog_heartbeat else None
        if heartbeat is not None:
            heartbeat.beat_now()  # a missing file always means trouble, even before the first frame
        await asyncio.gather(
            pump(signal, router, heartbeat=heartbeat), console_pump(store, router),
            run_scheduler(cfg, store, signal, tasks.result),
            prune_loop(cfg, store), journal.run(), lifecycle_loop(cfg, store, memory, signal),
            model_catalogue.refresh_loop(cfg, web_http, model_state),
        )


def setup_logging(level: str | int, log_dir: str | Path = LOG_DIR) -> list[logging.Handler]:
    """Log to the console and to <log_dir>/sigbot.log (rotating), so logs survive restarts."""
    Path(log_dir).mkdir(parents=True, exist_ok=True)
    handlers: list[logging.Handler] = [
        logging.StreamHandler(),
        RotatingFileHandler(Path(log_dir) / "sigbot.log", maxBytes=LOG_FILE_BYTES, backupCount=LOG_BACKUPS,
                            encoding="utf-8"),
    ]
    root = logging.getLogger()
    root.setLevel(level)
    for handler in handlers:
        handler.setFormatter(logging.Formatter(LOG_FORMAT))
        root.addHandler(handler)
    return handlers


def run() -> None:
    load_dotenv()
    setup_logging(os.environ.get("LOG_LEVEL", "INFO"))
    asyncio.run(main())
