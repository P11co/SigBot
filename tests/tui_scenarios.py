"""Console scenarios shared by the TUI tests, the snapshot tests and scripts/console_shots.py, so the
picture in review is the picture under test. Time is pinned: NOW is 2026-12-09 14:30 in Asia/Seoul."""
from __future__ import annotations

from sigbot.onboarding import Account
from sigbot.tui.app import ConsoleApp
from tests.fakes import make_cfg
from tests.test_tui_setup import FakeBridge, catalog_model, catalogue_loader

NOW = 1_796_794_200_000
MODEL = "nim/nvidia/nemotron-3-ultra-550b-a55b"


def console_scenario(tab: str = "chat", *, bot_running: bool = True) -> ConsoleApp:
    settings = make_cfg(dm_allowlist=["uuid-alice"])
    settings.set("operator", "uuid-alice")
    settings.set("model", MODEL)
    store = settings.store
    if bot_running:
        store.console_pump_beat(NOW - 1_000)
    asked = NOW - 600_000
    store.add_message(ts=asked, chat="uuid-alice", sender="uuid-alice", sender_name="Alice",
                      text="what's on the calendar for friday? also remind me to call mum at 6")
    store.add_message(ts=asked + 9_000, chat="uuid-alice", sender="uuid-bot", sender_name="sigbot", is_bot=True,
                      text="Friday you have **dentist at 10:30** and the team dinner at 19:00.\n\n"
                           "I've set a reminder:\n- 18:00 — call mum\n\nWant me to move the dinner reminder too?")
    store.trace_add("uuid-alice", asked, "turn", {
        "models": [[MODEL, 3.1], [MODEL, 2.2]],
        "tools": ["search_history", "set_reminder"],
        "tool_details": [
            {"name": "search_history", "seconds": 0.4, "arguments": '{"query": "friday dentist dinner", "limit": 20}',
             "result": "3 messages found\n[Mon] Alice: dentist friday 10:30\n[Tue] Bob: dinner fri 7pm?"},
            {"name": "set_reminder", "seconds": 0.1, "arguments": '{"when": "2026-12-11T18:00", "text": "call mum"}',
             "result": "reminder #41 set for Fri 18:00"},
        ],
        "draft": "Friday: dentist 10:30, team dinner 19:00. Reminder set for 18:00 to call mum.",
        "persona_rewritten": True,
        "usage": [{"prompt_tokens": 8002, "completion_tokens": 65}, {"prompt_tokens": 8410, "completion_tokens": 120}],
        "reasoning": "The user asks two things: what's on Friday, and a reminder.\nSearch history, then set it.",
        "outcome": "answered", "reply_ts": asked + 9_000,
    }, ts=asked + 9_000)
    later = NOW - 120_000
    store.add_message(ts=later, chat="uuid-alice", sender="uuid-alice", sender_name="Alice", text="ok so ood so far")
    store.add_message(ts=later + 2_000, chat="uuid-alice", sender="uuid-bot", sender_name="sigbot", is_bot=True,
                      text="Glad it's clear! 😊 Let me know if you want to switch models or need anything else.")
    store.trace_add("uuid-alice", later, "turn", {
        "models": [[MODEL, 2.0]], "tools": [], "tool_details": [],
        "draft": "Glad it's clear! 😊 Let me know if you want to switch models or need anything else.",
        "persona_rewritten": False, "usage": [{"prompt_tokens": 8002, "completion_tokens": 65}],
        "reasoning": 'They typed "ood": a typo for "good".\nA short acknowledgment is enough.',
        "outcome": "answered", "reply_ts": later + 2_000,
    }, ts=later + 2_000)
    store.console_add("uuid-alice", None, "Alice", "and what about saturday?", ts=NOW - 2_000)
    cfg = settings.cfg
    cfg.db_path = ":memory:"
    bridge = FakeBridge(accounts=[Account(cfg.bot_number, "uuid-bot")])
    # A fixed model list: with a model set, the Setup tab checks it, and a snapshot must never use the network.
    catalogue = catalogue_loader({MODEL: catalog_model(MODEL)})
    return ConsoleApp(cfg, initial_tab=tab, store=store, bridge=bridge, clock=lambda: NOW,
                      model_catalogue_loader=catalogue)
