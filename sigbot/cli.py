"""Operator command line: probe models, run the binding evals, run the journal pass, and read or
change runtime settings. Every command reads the same config file the bot does (SIGBOT_CONFIG,
default config.yaml) and works on the same database."""
from __future__ import annotations

import argparse
import asyncio
import base64
import io
import os
import sys

import httpx
import yaml

from dotenv import load_dotenv
from PIL import Image

from sigbot.config import ENDPOINT_KEYS, REQUIRED, SETUP_KEYS, config_path, load_config
from sigbot.providers import build_llm

REASONING_OFF = {"reasoning": {"enabled": False}}  # probes must measure the model, not its thinking budget


def red_png() -> str:
    image = Image.new("RGB", (32, 32), (255, 0, 0))
    out = io.BytesIO()
    image.save(out, "PNG")
    return base64.b64encode(out.getvalue()).decode()


def probe_wav() -> str:
    """The bundled speech clip ("sigbot, remind us …") — real transcription content, not silence."""
    with open(os.path.join(os.path.dirname(__file__), "assets", "probe.wav"), "rb") as f:
        return base64.b64encode(f.read()).decode()


async def one(llm, model: str, capability: str) -> str:
    """One real request for a capability; the answer is checked, not just non-empty."""
    try:
        if capability == "text":
            r = await llm.chat.completions.create(model=model, messages=[{"role": "user", "content": "say hi"}],
                                                  max_tokens=30, extra_body=REASONING_OFF)
            text = r.choices[0].message.content or ""
            return "ok" if text.strip() else "empty"
        if capability == "image":
            r = await llm.chat.completions.create(model=model, messages=[{"role": "user", "content": [
                {"type": "text", "text": "what colour is this? one word"},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64," + red_png()}},
            ]}], max_tokens=30, extra_body=REASONING_OFF)
            text = (r.choices[0].message.content or "").casefold()
            return "ok" if "red" in text else f"wrong-answer" if text.strip() else "empty"
        if capability == "audio":
            r = await llm.chat.completions.create(model=model, messages=[{"role": "user", "content": [
                {"type": "text", "text": "transcribe this audio exactly"},
                {"type": "input_audio", "input_audio": {"data": probe_wav(), "format": "wav"}},
            ]}], max_tokens=100, extra_body=REASONING_OFF)
            text = (r.choices[0].message.content or "").casefold()
            return "ok" if "sigbot" in text or "remind" in text else "wrong-answer" if text.strip() else "empty"
        # tools: a burst of 5, since single calls can pass where parallel load fails rate limits
        async def tool_call():
            return await llm.chat.completions.create(
                model=model, messages=[{"role": "user", "content": "what is the weather? use the tool"}],
                tools=[{"type": "function", "function": {"name": "get_weather", "description": "get weather",
                                                         "parameters": {"type": "object", "properties": {}}}}],
                max_tokens=100, extra_body=REASONING_OFF)
        results = await asyncio.gather(*(tool_call() for _ in range(5)), return_exceptions=True)
        called = sum(1 for r in results
                     if not isinstance(r, Exception) and getattr(r.choices[0].message, "tool_calls", None))
        return "ok" if called == 5 else f"{called}/5"
    except Exception as e:
        return type(e).__name__


def probed_roles(cfg) -> dict[str, set[str]]:
    """Which capabilities each configured model must prove. The chat model is probed for images when it
    is the one that sees photos (vision_model empty), not only when a separate vision model is set."""
    text_models = set(cfg.models or [cfg.model])
    image_models = {cfg.vision_model} - {"none"}
    if cfg.vision_model == "":
        image_models |= text_models
    image_models -= {""}
    return {"text": text_models, "image": image_models,
            "audio": set(cfg.transcribe_models), "tools": text_models}


def load_cli_config(*, console: bool = False):
    """.env, then the deploy-time config from config_path(). What `sigbot setup` saves in the
    database (the bot's Signal account, the model endpoint and key, the timezone) may be absent:
    live_settings reads it back. The console opens with anything absent: its Setup tab says what is."""
    load_dotenv()
    return load_config(config_path(), optional=REQUIRED if console else SETUP_KEYS)


def live_settings(cfg, needs: tuple[str, ...] = ()):
    """The runtime-settings view of a just-loaded config: what the bot actually uses, yaml-seeded
    on a fresh database. Every CLI command measures or edits this, never the raw deploy config.
    `needs` names the setup values the command cannot run without; one still missing ends it with
    a message saying how to settle it."""
    from sigbot.onboarding import adopt_saved, blocker
    from sigbot.settings import Settings
    from sigbot.store import Store

    store = Store(cfg.db_path)
    adopt_saved(cfg, store)
    if missing := blocker(cfg, needs):
        raise SystemExit(missing)
    return Settings(store, cfg)


async def models_test() -> None:
    cfg = live_settings(load_cli_config(), needs=ENDPOINT_KEYS)
    llm = build_llm(cfg, os.environ)
    roles = probed_roles(cfg)
    for model in sorted(set().union(*roles.values())):
        parts = [f"{capability}={await one(llm, model, capability)}"
                 for capability in ("text", "image", "audio", "tools") if model in roles[capability]]
        print(f"{model}: " + " ".join(parts))


async def evals_run(cases_path: str, only_model: str | None, limit: int | None) -> None:
    """The binding evals: one number per model — how often what it stores matches
    what was asked. Costs real model calls; cases are invented text."""
    from sigbot.evalbinding import evaluate, load_cases
    from sigbot.memory import MemoryStore

    cfg = live_settings(load_cli_config(), needs=(*ENDPOINT_KEYS, "timezone"))
    llm = build_llm(cfg, os.environ)
    cases = load_cases(cases_path)[:limit]
    import tempfile

    from sigbot.store import Store

    memory = MemoryStore(tempfile.mkdtemp(prefix="evalmem-"), Store(":memory:"))  # invented cases; nothing touches real memory
    persona = cfg.get("persona")  # the live setting — the file is bootstrap-only after migration
    models = [only_model] if only_model else list(cfg.models or [cfg.model])
    async with httpx.AsyncClient(timeout=30) as web_http:
        for model in models:
            report = await evaluate(cfg, llm, persona, model, cases, memory, web_http)
            modes = report.failures_by_mode()
            breakdown = " ".join(f"{m}={n}" for m, n in sorted(modes.items())) or "no failures"
            print(f"{model}: {report.score}  ({breakdown})")
            for r in report.results:
                if not r.passed:
                    print(f"  FAIL [{r.mode}] {r.case.request!r}: {r.detail}")

async def journal_run(force: bool) -> None:
    """The nightly memory pass on demand: write pending journal days, then consolidate.
    Runs against the same database and memory folder the live bot uses — writes are atomic and
    receipted through the usual path, so a manual pass is safe while the bot is up, but it costs
    real model calls. --force consolidates every memory-folder chat even when nothing triggers it
    (backed-off files included), which is the way to watch a first cleanup happen."""
    import logging

    from sigbot.journal import Journal
    from sigbot.memory import MemoryStore
    from sigbot.store import Store

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    cfg = live_settings(load_cli_config(), needs=(*ENDPOINT_KEYS, "timezone"))
    store = Store(cfg.db_path)
    memory = MemoryStore(cfg.memory_dir, store, cfg=cfg)
    llm = build_llm(cfg, os.environ, max_retries=2, timeout=90)
    written = await Journal(cfg, store, memory, llm).run_once(force_consolidate=force)
    print(f"done: {written} journal day(s) written")


def has_terminal() -> bool:
    """Whether both sides of this invocation are an interactive terminal."""
    return sys.stdin.isatty() and sys.stdout.isatty()


def console_run(initial_tab: str) -> None:
    """Start the terminal console, or fail plainly before emitting any terminal control sequences."""
    command = {"chat": "sigbot chat", "setup": "sigbot setup"}.get(initial_tab, "sigbot config")
    if not has_terminal():
        print(f"{command} needs an interactive terminal; use sigbot config list|get|set|reset for scripted access",
              file=sys.stderr)
        raise SystemExit(2)
    try:
        cfg = load_cli_config(console=True)
    except yaml.YAMLError:
        print(f"{command}: invalid YAML in {config_path()}", file=sys.stderr)
        raise SystemExit(1) from None
    except FileNotFoundError:
        print(f"{command}: no {config_path()} here — copy config.example.yaml to it first", file=sys.stderr)
        raise SystemExit(1) from None
    except (TypeError, ValueError) as e:
        print(f"{command}: {e}", file=sys.stderr)
        raise SystemExit(1) from None
    from sigbot.tui.app import run_console
    run_console(cfg, initial_tab=initial_tab)


def config_run(action: str, key: str | None, value: str | None) -> None:
    """sigbot config list|get|set|reset — the terminal surface of the settings layer, against the
    same database the running bot reads. Writes validate exactly as /admin's do."""
    from sigbot.setting_cmds import do_get, do_reset, do_set, listing

    settings = live_settings(load_cli_config())
    if action == "list":
        print(listing(settings))
    elif action == "get":
        print(do_get(settings, key))
    elif action == "set":
        print(do_set(settings, key, value or ""))
    elif action == "reset":
        print(do_reset(settings, key))


def main() -> None:
    parser = argparse.ArgumentParser(prog="sigbot")
    sub = parser.add_subparsers(dest="command", required=True)
    models = sub.add_parser("models")
    models.add_subparsers(dest="models_command", required=True).add_parser("test")
    ev = sub.add_parser("evals", help="binding evals: measure whether models store what they promise")
    ev.add_argument("--cases", default="evals/promise_cases.jsonl")
    ev.add_argument("--model", default=None, help="just this model instead of every configured one")
    ev.add_argument("--limit", type=int, default=None, help="only the first N cases (for development)")
    jr = sub.add_parser("journal", help="the nightly memory pass: journal writing, then consolidation")
    jr_run = jr.add_subparsers(dest="journal_command", required=True).add_parser(
        "run", help="run the pass now, against the live database and memory folder")
    jr_run.add_argument("--force", action="store_true",
                        help="consolidate every memory-folder chat even when nothing triggers it")
    sub.add_parser("setup", help="first-run setup: what a new install needs, settled step by step")
    chat = sub.add_parser("chat", help="terminal operator console: setup, settings and the real operator DM")
    chat.add_argument("--tab", choices=["setup", "settings", "chat"], default="chat", help="the tab to open first")
    cf = sub.add_parser("config", help="runtime settings: list, get, set, reset — no restart needed")
    cf.add_argument("action", nargs="?", choices=["list", "get", "set", "reset"])
    cf.add_argument("key", nargs="?", default=None)
    cf.add_argument("value", nargs="?", default=None)
    args = parser.parse_args()
    if args.command == "setup":
        console_run("setup")
    elif args.command == "chat":
        console_run(args.tab)
    elif args.command == "config":
        if args.action is None:
            console_run("settings")
            return
        if args.action != "list" and not args.key:
            parser.error(f"config {args.action} needs a key")
        config_run(args.action, args.key, args.value)
    elif args.command == "models" and args.models_command == "test":
        asyncio.run(models_test())
    elif args.command == "journal" and args.journal_command == "run":
        asyncio.run(journal_run(args.force))
    elif args.command == "evals":
        asyncio.run(evals_run(args.cases, args.model, args.limit))


if __name__ == "__main__":
    main()
