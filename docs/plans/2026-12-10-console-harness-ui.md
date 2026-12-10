# Console UI to coding-harness grade: Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Make `sigbot chat` look and behave like a professional coding-harness TUI (Claude Code, Codex
CLI, opencode): content first, quiet chrome, a live sense of what the bot is doing, and a real composer.

**Architecture:** The Chat tab stops being one `Static` re-rendered from a string every second. A pure
view model (`sigbot/tui/transcript.py`) turns the store's rows into `Item`s; a `Transcript` container
keeps one widget per item, keyed and updated in place, and Textual does the wrapping. The app draws in
the terminal's own ANSI colours, so the same palette holds on a 16-colour SSH session and on a
truecolor desktop. Setup and Settings get the same visual language.

**Tech stack:** Python 3.12, Textual 8.2.8 (`Content`/`Span`, `TextArea`, `VerticalScroll.anchor`,
`ansi-dark` theme, command `Provider`), Rich 15, pytest + pytest-asyncio (`asyncio_mode = "auto"`),
pytest-textual-snapshot (added in Task 1).

---

## 0. Read this first

**Before you start.** The working tree carries a large set of uncommitted changes. Commit or stash
them, then branch: `git switch -c console-harness-ui`. Every task ends with a commit.

**Run things.**

| What | Command |
|---|---|
| all tests | `.venv/bin/python -m pytest -q -p no:cacheprovider` (≈1 min; must stay green after every task) |
| one test | `.venv/bin/python -m pytest -q tests/test_transcript.py::test_name -v` |
| snapshots | `.venv/bin/python -m pytest -q tests/test_tui_snapshots.py` |
| accept new snapshots | `.venv/bin/python -m pytest -q tests/test_tui_snapshots.py --snapshot-update` (only after looking at them) |
| pictures for review | `.venv/bin/python scripts/console_shots.py /tmp/shots` (SVG; PNG too on macOS) |

**Files you will touch.**

| File | Role today | After |
|---|---|---|
| `sigbot/tui/app.py` | app shell, bindings, CSS | shell, theme, clock, palette, Ctrl+C rules |
| `sigbot/tui/chat.py` | Chat tab *and* a 300-line string renderer | Chat tab only: reads the store, syncs the transcript |
| `sigbot/tui/transcript.py` | (new) | pure view model: `Item`, `build_items`, humanizers |
| `sigbot/tui/messages.py` | (new) | `ItemView` and `Transcript` widgets |
| `sigbot/tui/composer.py` | (new) | `Composer` (TextArea) and the slash-command menu |
| `sigbot/tui/style.py` | (new) | the shell CSS and the palette rules |
| `sigbot/tui/palette.py` | (new) | command-palette provider |
| `sigbot/formatting.py` | `to_signal` | plus `styled_spans` (what Signal shows) |
| `sigbot/tui/settings.py`, `sigbot/tui/setup.py` | tabs | restyled tables and detail panes |
| `sigbot/tui/help.py` | key list | updated keys |

**Rules for the implementer.**
- No raw colour names in widget code. Use theme variables (`$secondary`, `$text-muted`…) in CSS and
  in `Content` spans. The one exception is Rich `Text` inside `DataTable` cells, which can't resolve
  variables: there, use the ANSI names in `style.CELL` (Task 18).
- Text from the store is never markup: every `Static` gets `markup=False` or a `Content` object.
- Don't fake streaming. The bot sends whole messages to Signal; the console shows real state only.
- Look at every snapshot change in `scripts/console_shots.py` output before `--snapshot-update`.

---

## 1. Diagnosis: why it looks like it does

Evidence comes from your Pi screenshot and from rendering the current tabs at 116×28 with realistic
data.

1. **The Pi draws in 16 colours.** Downgrading the theme's colours to 16 gives exactly your
   screenshot. The orange warning becomes `bright_red`, which explains the red banner and red footer
   keys. The primary blue becomes `cyan`, which explains the teal tab bar and input. The green stays
   `bright_green`. The likely cause is `docker compose exec` giving the
   container `TERM=xterm` with no `COLORTERM`. → Tasks 2, 3.
2. **The transcript is one `Static`, re-rendered from a string every second.** Styling is done by
   searching rendered strings for `"] "` and `": "`. Wrapping is done by hand (`_wrap_cells`,
   `_trace_hanging_indent`). Every change calls `scroll_end`, so a reader scrolled up is pulled back
   down. Each turn can't be expanded on its own, and there's no room for live state. → Tasks 4–10.
3. **Chrome eats about a third of the screen.** At 28 rows: title bar 1 (it repeats the terminal's own
   title), tabs 2, banner 2, status 1, input 3 (a "tall" border, which draws `▕` artefacts on
   Terminal.app), footer 1. That's 10 rows, or 36%. The target is 6 rows (21%). → Tasks 3, 12.
4. **Colour has no roles.** Seven hues mean nothing in particular: `bright_cyan`, `bright_green`,
   `bright_magenta`, `bright_blue` and `yellow` hard-coded in `chat.py`, plus theme warning and success.
   Red shows up on a permanent banner, so it reads as an error. → Tasks 3, 8.
5. **Replies show raw formatting.** `**dentist at 10:30**` is printed literally. The phone shows bold.
   → Task 5.
6. **Traces repeat themselves.** The pre-persona draft is shown even when the persona left it
   untouched, so the answer appears twice. The accounting line is long and unrounded:
   `outcome: answered · no tools · persona rewrite: no · tokens 8002 in / 65 out`. → Task 6.
7. **There's no sense of liveness.** Between Enter and the reply, nothing on screen moves. → Tasks 6, 8.
8. **The input box is a single-line `Input`.** It has no multi-line, no history, and no completion for
   the bot's slash commands. → Tasks 11, 13.
9. **Traces can only be expanded all at once.** Ctrl+T cycles every turn; one turn can't be opened.
   → Task 14.
10. **Ctrl+C quits at once, even mid-sentence.** There's no copy. → Task 15.
11. **The footer advertises `^p palette`, but the palette only holds Textual's generic commands.**
    → Task 16.
12. **Settings repeats "🤖 models" on every row.** Emoji widths vary on Terminal.app, the filter box
    takes 3 rows, and the table scrolls sideways. In Setup the Status column runs off-screen.
    → Tasks 17, 18.

## 2. Target

Chat at 116×28, in the terminal's own colours. This was rendered from a working prototype of Tasks
4–12, fed by the same store data as the current UI:

```
 Setup   Settings   Chat
 ───────────────────━━━━──────────────────────────────────────────────────────────────────────────
 › what's on the calendar for friday? also remind me to call mum at 6                         14:13
   ✻ nim/nvidia/nemotron-3-ultra-550b-a55b  3.1s
     The user asks two things: what's on Friday, and a reminder.
     … +1 lines
   → search_history  query="friday dentist dinner" limit=20 · 0.4s
   ⎿ 3 messages found
   → set_reminder  when="2026-12-11T18:00" text="call mum" · 0.1s
   ⎿ reminder #41 set for Fri 18:00

 ● Friday you have dentist at 10:30 and the team dinner at 19:00.          (bold as on the phone) 14:13
   5.8s · 16.4k in · 185 out · persona rewrote it

 › and what about saturday?                                                                  queued
   ⠹ waiting for the bot to pick it up · 2s
╭─────────────────────────────────────────────────────────────────────────────────────────────────╮
│ Message sigbot · your real DM, replies also reach your phone · / for commands                   │
╰────────────────────────────────── ● bot reading · nemotron-3-ultra-550b-a55b · traces compact ──╯
 ^t traces  ^o expand  ? keys
```

**Palette roles** (Textual's `ansi-dark` theme maps these to your terminal's palette):

| Role | Variable | ANSI | Used for |
|---|---|---|---|
| text | `$text` | terminal foreground | message bodies, tool names |
| quiet | `$text-muted` | dim | times, work rows, accounting, placeholder, hints |
| you | `$secondary` | cyan | `›`, focused borders, footer keys, inline `monospace` |
| bot | `$primary` | blue | `●` |
| live | `$success` | green | `● bot reading` |
| attention | `$warning` | yellow | spinner, stale queue, cap notes, "no bot reading" |
| failure | `$error` | red | exceptions and send failures, nothing else |

**Glyphs:** `›` you · `●` bot · `✻` model call (reasoning hangs under it) · `→` tool call ·
`⎿` tool result · `✎` pre-persona draft (expanded only) · `!` warning · `⠋…⠏` waiting/working ·
`── Tue 9 Dec ──` day change. Don't use `⏺`: Terminal.app draws it two cells wide.

**Spacing:** one blank line before every message (`›`, `●`, queued, day); work rows indented 2; the
accounting line sits directly under its answer.

**Chrome budget:** at most 6 rows at 28 high (tabs 2, composer 3, footer 1). Status lives in the
composer's bottom border.

## 3. Behaviour that must survive (today's tests guard these)

- A sent line shows at once, muted, marked `queued`, and becomes history exactly once.
- A line queued more than 10 minutes shows `not sent: too old` (in `$warning`).
- With no live console pump, Enter sends nothing and keeps the draft.
- An identity switch clears both the transcript and the draft, and a stale draft is never queued.
- On SQLite busy, the draft is kept and a retry queues it once.
- A turn trace attaches to the exact reply in `reply_ts`. An unmatched trace stays under its prompt.
  `cap_drop` and `send_failure` notes go under the prompt they belong to.
- Ctrl+T cycles traces compact → full → hidden.
- Message text is never read as markup (brackets stay literal).
- Setup opens with its list focused; Chat opens with the message box focused.
- Letter keys (`t`, `l`, `q`, `1`–`3`) never fire while typing.

---

## Phase 0: Guardrails

### Task 1: Deterministic scenarios, an injectable clock, and snapshot baselines

You can't judge UI work you can't see, and snapshots fail on wall-clock time. This task builds the
harness every later task leans on.

**Files:**
- Modify: `pyproject.toml` (`[dependency-groups] dev`)
- Modify: `sigbot/tui/app.py` (`ConsoleApp.__init__`)
- Modify: `sigbot/tui/chat.py` (every `time.time() * 1000`)
- Create: `tests/tui_scenarios.py`
- Create: `tests/test_tui_snapshots.py`
- Create: `scripts/console_shots.py`

**Step 1: Add the snapshot plugin.** In `pyproject.toml`:

```toml
[dependency-groups]
dev = ["pytest>=8", "pytest-asyncio>=0.24", "pytest-textual-snapshot>=1.0"]
```

Run: `.venv/bin/pip install "pytest-textual-snapshot>=1.0"`
Expected: installs `pytest-textual-snapshot` and `syrupy`.

**Step 2: Write the failing test for the clock.** Append to `tests/test_tui.py`:

```python
@pytest.mark.asyncio
async def test_the_chat_tab_reads_time_from_the_app_clock():
    """Snapshots and timing tests need a fixed now; the console takes it from one place."""
    settings = make_cfg(dm_allowlist=["uuid-alice"])
    settings.set("operator", "uuid-alice")
    settings.store.console_pump_beat(5_000)  # a heartbeat at t=5s
    cfg = settings.cfg
    cfg.db_path = ":memory:"
    app = ConsoleApp(cfg, initial_tab="chat", store=settings.store, clock=lambda: 6_000)
    async with app.run_test():
        assert app.clock() == 6_000
        assert "no running bot" not in str(app.chat_tab().query_one("#health", Static).content)
```

Run: `.venv/bin/python -m pytest -q tests/test_tui.py::test_the_chat_tab_reads_time_from_the_app_clock -v`
Expected: FAIL with `TypeError: ... unexpected keyword argument 'clock'`.

**Step 3: Implement.** In `sigbot/tui/app.py` add `import time` and `from collections.abc import Callable`, then:

```python
    def __init__(self, cfg, initial_tab: str = "settings", store: Store | None = None, bridge=None,
                 model_catalogue_loader=None, clock: Callable[[], float] | None = None):
        super().__init__()
        self.clock = clock or (lambda: time.time() * 1000)  # ms; tests and snapshots pin it
```

In `sigbot/tui/chat.py`, replace each `time.time() * 1000` with `self.app_ref.clock()` (three places:
`conversation_lines`, `_refresh_chat`, `submitted`) and drop `import time` if unused.

Run the test again. Expected: PASS. Run the full suite. Expected: all pass.

**Step 4: Shared scenarios.** Create `tests/tui_scenarios.py`:

```python
"""Console scenarios shared by the TUI tests, the snapshot tests and scripts/console_shots.py, so the
picture in review is the picture under test. Time is pinned: NOW is 2026-12-09 14:30 in Asia/Seoul."""
from __future__ import annotations

from sigbot.onboarding import Account
from sigbot.tui.app import ConsoleApp
from tests.fakes import make_cfg
from tests.test_tui_setup import FakeBridge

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
    })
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
    })
    store.console_add("uuid-alice", None, "Alice", "and what about saturday?", ts=NOW - 2_000)
    cfg = settings.cfg
    cfg.db_path = ":memory:"
    bridge = FakeBridge(accounts=[Account(cfg.bot_number, "uuid-bot")])
    return ConsoleApp(cfg, initial_tab=tab, store=store, bridge=bridge, clock=lambda: NOW)
```

**Step 5: Snapshot tests.** Create `tests/test_tui_snapshots.py`:

```python
"""What each tab looks like, at the Pi screenshot's size and at 80×24. A change here is reviewed as a
picture (scripts/console_shots.py) before --snapshot-update accepts it."""
import pytest

from tests.tui_scenarios import console_scenario

SIZES = [(116, 28), (80, 24)]


@pytest.mark.parametrize("size", SIZES, ids=lambda s: f"{s[0]}x{s[1]}")
@pytest.mark.parametrize("tab", ["chat", "setup", "settings"])
def test_console_tab_looks_right(snap_compare, tab, size):
    assert snap_compare(console_scenario(tab), terminal_size=size)


def test_chat_without_a_bot_looks_right(snap_compare):
    assert snap_compare(console_scenario("chat", bot_running=False), terminal_size=(116, 28))
```

Run: `.venv/bin/python -m pytest -q tests/test_tui_snapshots.py --snapshot-update`, then without the flag.
Expected: 7 snapshots written, then 7 passed. These are the "before" pictures.

**Step 6: Review script.** Create `scripts/console_shots.py`:

```python
"""Render every console scenario to SVG (and PNG on macOS) for a human to look at.

usage: python scripts/console_shots.py OUT_DIR"""
import asyncio
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tests.tui_scenarios import console_scenario  # noqa: E402

SIZES = [(116, 28), (80, 24)]


async def main(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    for tab in ("chat", "setup", "settings"):
        for width, height in SIZES:
            app = console_scenario(tab)
            async with app.run_test(size=(width, height)) as pilot:
                await pilot.pause(0.3)
                app.save_screenshot(f"{tab}-{width}x{height}.svg", path=str(out))
    if shutil.which("qlmanage"):
        svgs = [str(p) for p in out.glob("*.svg")]
        subprocess.run(["qlmanage", "-t", "-s", "1800", "-o", str(out), *svgs], capture_output=True)
    print(f"wrote {len(list(out.iterdir()))} files to {out}")


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1])))
```

Run: `.venv/bin/python scripts/console_shots.py /tmp/shots`
Expected: `wrote 12 files to /tmp/shots`: 6 SVGs, plus 6 PNGs on macOS.

**Step 7: Commit.**

```bash
git add pyproject.toml sigbot/tui/app.py sigbot/tui/chat.py tests/tui_scenarios.py tests/test_tui_snapshots.py tests/__snapshots__ scripts/console_shots.py tests/test_tui.py
git commit -m "test(console): pinned clock, shared scenarios and snapshot baselines"
```

### Task 2: Full colour on the Pi

**Files:** Modify `README.md` (Terminal operator console section) and `docs/setup.md` wherever
`docker compose exec bot sigbot chat` appears. Also update your own `open-sigbot-pi-tui.sh` (not in
the repo).

**Step 1: Confirm the cause.** On the Pi, run:
`docker compose exec bot sh -c 'echo "TERM=$TERM COLORTERM=$COLORTERM"'`
Expected: `TERM=xterm COLORTERM=`. That means Textual detects 16 colours.

**Step 2: Pass the caller's terminal through.** Replace each documented launch with:

```bash
docker compose exec -e TERM -e COLORTERM bot sigbot chat
```

(`-e NAME` with no value copies the caller's value.) Add one sentence to the README: "`-e TERM -e
COLORTERM` lets the console use as many colours as your terminal has." Change the launcher script the
same way.

**Step 3: Verify.** Run Step 1 again with `-e TERM -e COLORTERM`.
Expected: `TERM=xterm-256color`. On iTerm2 or Ghostty, `COLORTERM=truecolor` too. Terminal.app sends
no COLORTERM and gets 256 colours.

**Step 4: Commit.** `git commit -am "docs(console): pass the caller's TERM and COLORTERM into the container"`

---

## Phase 1: The shell

### Task 3: Terminal-native theme, no title bar, quiet tabs, footer and scrollbars

**Files:**
- Create: `sigbot/tui/style.py`
- Modify: `sigbot/tui/app.py` (`CSS`, `__init__`, `compose`)
- Test: `tests/test_tui.py`

**Step 1: Write the failing tests.**

```python
@pytest.mark.asyncio
async def test_console_draws_in_the_terminals_own_colours_without_a_title_bar():
    from textual.widgets import Footer, Header

    app, _ = console_app()
    async with app.run_test():
        assert app.ansi_color is True and app.theme == "ansi-dark"
        assert not app.query(Header)
        assert app.query_one(Footer).show_command_palette is False


@pytest.mark.asyncio
async def test_a_light_terminal_can_ask_for_the_light_theme(monkeypatch):
    monkeypatch.setenv("SIGBOT_CONSOLE_THEME", "ansi-light")
    app, _ = console_app()
    async with app.run_test():
        assert app.theme == "ansi-light"
    monkeypatch.setenv("SIGBOT_CONSOLE_THEME", "neon")  # unknown: the default, never a crash
    app, _ = console_app()
    async with app.run_test():
        assert app.theme == "ansi-dark"
```

Run: `.venv/bin/python -m pytest -q tests/test_tui.py -k "own_colours or light_terminal" -v`
Expected: FAIL (`ansi_color` is False, and a Header exists).

**Step 2: Create `sigbot/tui/style.py`.**

```python
"""The console's look in one place: the shell CSS and the palette rules from
docs/plans/2026-12-10-console-harness-ui.md §2. Widgets keep their own DEFAULT_CSS for layout."""
from __future__ import annotations

THEMES = ("ansi-dark", "ansi-light")

# Rich Text in DataTable cells can't use theme variables; under the ANSI themes these names are the
# terminal's own palette, the same colours the variables resolve to.
CELL = {"done": "green", "todo": "yellow", "waiting": "bright_black", "group": "bold"}

APP_CSS = """
Screen { background: ansi_default; }
* { scrollbar-size-vertical: 1; scrollbar-background: ansi_default; scrollbar-color: $text-muted; }
Tabs { background: ansi_default; }
Tab { color: $text-muted; }
Tab.-active { color: $text; text-style: bold; }
Underline > .underline--bar { background: ansi_default; color: $secondary; }
Footer, FooterKey { background: ansi_default; color: $text-muted; }
FooterKey .footer-key--key { background: ansi_default; color: $secondary; text-style: bold; }
Input { border: round $text-muted; background: ansi_default; }
Input:focus { border: round $secondary; }
DataTable { background: ansi_default; }
DataTable > .datatable--header { background: ansi_default; color: $text-muted; text-style: bold; }
TabbedContent, ContentSwitcher, TabPane { height: 1fr; }
#settings-main, #conversation-scroll, #setup-main { height: 1fr; min-height: 3; }
#settings-table, #setup-table { width: 55%; }
#detail-scroll, #setup-detail-scroll { width: 45%; padding-left: 1; }
#setup-summary { color: $text-muted; margin-bottom: 1; }
#editor { height: 7; }
#log-panel { height: 8; border-top: solid $text-muted; display: none; background: ansi_default; }
#chat-banner { color: $text-muted; }
#health { color: $text-muted; }
"""
```

**Step 3: Use it in `sigbot/tui/app.py`.**

```python
import os
from sigbot.tui.style import APP_CSS, THEMES

class ConsoleApp(App):
    CSS = APP_CSS
    ...
    def __init__(self, cfg, initial_tab="settings", store=None, bridge=None, model_catalogue_loader=None, clock=None):
        super().__init__(ansi_color=True)
        wanted = os.environ.get("SIGBOT_CONSOLE_THEME", THEMES[0])
        self.theme = wanted if wanted in THEMES else THEMES[0]
        ...

    def compose(self) -> ComposeResult:
        with TabbedContent(initial=self.initial_tab):
            ...
        yield RichLog(id="log-panel", wrap=True)
        yield Footer(show_command_palette=False)
```

Remove the `Header` import and `TITLE` stays (it names the terminal window/tab).

**Step 4:** Run the two tests. Expected: PASS. Run the full suite. Expected: PASS.

**Step 5: Review and accept snapshots.** Run `scripts/console_shots.py`. Check each tab:
- no title row
- tabs muted with a cyan underline on the active one
- footer keys cyan, not red
- one-cell scrollbars

Then `pytest tests/test_tui_snapshots.py --snapshot-update`.
SVG exports draw ANSI colours with a fixed palette, so judge final colours in a real terminal
(Section 5 QA).

**Step 6: Commit.** `git commit -am "feat(console): terminal-native ANSI theme, no title bar, quiet chrome"`

---

## Phase 2: The transcript as data, then as widgets

### Task 4: Humanizers and the tool-argument summary

**Files:**
- Create: `sigbot/tui/transcript.py`
- Create: `tests/test_transcript.py`
- Later (Task 10) delete `ChatTab._arguments_summary` / `_usage_summary`.

**Step 1: Write the failing test.** Create `tests/test_transcript.py`:

```python
from sigbot.tui.transcript import arguments_summary, duration, tokens


def test_numbers_read_like_a_harness_status_line():
    assert [tokens(n) for n in (950, 8002, 16412, 1_250_000)] == ["950", "8.0k", "16.4k", "1.2M"]
    assert [duration(s) for s in (2.04, 59.94, 62.5)] == ["2.0s", "59.9s", "1m 02s"]


def test_tool_arguments_read_as_key_value_pairs():
    assert arguments_summary('{"query": "friday", "limit": 20}') == 'query="friday" limit=20'
    assert arguments_summary('{"ids": [1, 2]}') == "ids=[1,2]"
    assert arguments_summary("not json\n  at all") == "not json at all"
    assert arguments_summary("") == ""
```

Run: `.venv/bin/python -m pytest -q tests/test_transcript.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'sigbot.tui.transcript'`.

**Step 2: Implement.** Create `sigbot/tui/transcript.py`:

```python
"""The operator DM as display items: plain data, no widgets.

ChatTab reads the store and calls build_items; the Transcript widget mounts one widget per item and
keeps it, keyed by Item.key, across refreshes. Everything about order, trace linking, queued and
in-flight state is decided here, where tests can check it without running Textual.
"""
from __future__ import annotations

import json


def tokens(n: int) -> str:
    """950 -> "950", 8002 -> "8.0k", 1_250_000 -> "1.2M"."""
    if n < 1000:
        return str(n)
    if n < 1_000_000:
        return f"{n / 1000:.1f}k"
    return f"{n / 1_000_000:.1f}M"


def duration(seconds: float) -> str:
    """2.04 -> "2.0s", 62.5 -> "1m 02s"."""
    if seconds < 60:
        return f"{seconds:.1f}s"
    minutes, rest = divmod(int(round(seconds)), 60)
    return f"{minutes}m {rest:02d}s"


def arguments_summary(raw: object) -> str:
    """Tool input as key=value pairs, values as compact JSON, no braces."""
    text = str(raw or "").strip()
    if not text:
        return ""
    try:
        value = json.loads(text)
    except (TypeError, json.JSONDecodeError):
        return " ".join(text.split())
    if not isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return " ".join(f"{key}={json.dumps(item, ensure_ascii=False, separators=(',', ':'))}"
                    for key, item in value.items())
```

**Step 3:** Run the test. Expected: PASS.

**Step 4: Commit.** `git add sigbot/tui/transcript.py tests/test_transcript.py && git commit -m "feat(console): humanized numbers and tool-argument summary"`

### Task 5: Show replies the way Signal does

The bot stores a reply as the model wrote it, and `bot.py` runs `to_signal` on the way to Signal.
The console must read the same conversion. It must not use Markdown: Signal has five styles and no
lists or headings.

**Files:**
- Modify: `sigbot/formatting.py` (add `styled_spans`)
- Test: `tests/test_formatting.py`

**Step 1: Write the failing test.** Append to `tests/test_formatting.py`:

```python
import pytest

from sigbot.formatting import styled_spans


@pytest.mark.parametrize("source, shown, spans", [
    ("**bold** and *it*", "bold and it", [(0, 4, "**"), (9, 11, "*")]),
    ("**a *b* c**", "a b c", [(2, 3, "*"), (0, 5, "**")]),
    ("2*3*4", "2*3*4", []),
    ("`a*b`", "a*b", [(0, 3, "`")]),
    ("||secret|| ~gone~", "secret gone", [(0, 6, "||"), (7, 11, "~")]),
    ("# Heading", "Heading", [(0, 7, "**")]),
    ("plain [x] text", "plain [x] text", []),
    ("Friday **dentist at 10:30**\n- 18:00", "Friday dentist at 10:30\n- 18:00", [(7, 23, "**")]),
])
def test_styled_spans_is_what_signal_shows(source, shown, spans):
    assert styled_spans(source) == (shown, spans)
```

Run: `.venv/bin/python -m pytest -q tests/test_formatting.py -k styled_spans -v`
Expected: FAIL with `ImportError: cannot import name 'styled_spans'`.

**Step 2: Implement.** Append to `sigbot/formatting.py`:

```python
def styled_spans(text: str) -> tuple[str, list[tuple[int, int, str]]]:
    """What Signal shows for `text`: (the visible characters, [(start, end, marker)]).

    Reads to_signal's output the way signal-cli's "styled" mode does: a well-formed pair styles its
    content, a backslash before a marker shows the marker itself. Offsets index the visible text;
    nested pairs give nested spans, inner first. The terminal console uses this to draw a reply as
    the phone does."""
    out: list[str] = []
    spans: list[tuple[int, int, str]] = []
    _visible(to_signal(text), out, spans)
    return "".join(out), spans


def _visible(s: str, out: list[str], spans: list[tuple[int, int, str]]) -> None:
    i, n = 0, len(s)
    while i < n:
        c = s[i]
        if c == "\\" and i + 1 < n and s[i + 1] in SPECIAL:
            out.append(s[i + 1])
            i += 2
            continue
        span = _span(s, i) if c in SPECIAL else None
        if span is None:
            out.append(c)
            i += 1
            continue
        marker, end = span
        inner = s[i + len(marker):end]
        start = sum(map(len, out))
        if marker[0] == "`":  # monospace: no nested styles; escapes still show their marker
            _visible_plain(inner, out)
        else:
            _visible(inner, out, spans)
        spans.append((start, sum(map(len, out)), marker))
        i = end + len(marker)


def _visible_plain(s: str, out: list[str]) -> None:
    i = 0
    while i < len(s):
        if s[i] == "\\" and i + 1 < len(s) and s[i + 1] in SPECIAL:
            out.append(s[i + 1])
            i += 2
        else:
            out.append(s[i])
            i += 1
```

**Step 3:** Run the test. Expected: 8 passed. Run `tests/test_formatting.py` whole. Expected: PASS.

**Step 4: Commit.** `git commit -am "feat(formatting): styled_spans, what Signal shows for a reply"`

### Task 6: `build_items`: the DM as ordered items, including live state

**Files:**
- Modify: `sigbot/tui/transcript.py`
- Test: `tests/test_transcript.py`

**Step 1: Write the failing tests.** Append to `tests/test_transcript.py`:

```python
from zoneinfo import ZoneInfo

from sigbot.tui.transcript import Step, build_items, turn_meta

TZ = ZoneInfo("Asia/Seoul")
NOW = 1_796_794_200_000


def msg(ts, text, bot=False):
    return {"ts": ts, "text": text, "is_bot": bot}


def trace(id_, msg_ts, kind, detail):
    return {"id": id_, "msg_ts": msg_ts, "kind": kind, "detail": detail}


def build(rows, traces=(), pending=(), alive=True):
    return build_items(list(rows), list(traces), list(pending), tz=TZ, now_ms=NOW, bot_name="sigbot",
                       bot_alive=alive)


def kinds(items):
    return [item.kind for item in items]


def test_work_attaches_to_its_own_answer_and_notes_stay_under_the_prompt():
    items = build([msg(NOW, "question"), msg(NOW + 1, "unrelated", True), msg(NOW + 2, "actual", True)], [
        trace(1, NOW, "turn", {
            "models": [["m", 0.2]], "reasoning": "why", "persona_rewritten": True, "draft": "draft text",
            "tool_details": [{"name": "memory_write", "arguments": '{"fact": "x"}', "result": "saved", "seconds": 0.25}],
            "usage": [], "outcome": "ok", "reply_ts": NOW + 2}),
        trace(2, NOW, "cap_drop", {"message": "daily cap reached"}),
    ])
    assert kinds(items) == ["user", "note", "bot", "work", "bot"]
    assert [s.kind for s in items[3].steps] == ["model", "reasoning", "tool", "result", "draft"]
    assert items[3].steps[2].detail == 'fact="x" · 0.2s'
    assert items[4].meta == "0.5s · persona rewrote it"


def test_the_draft_is_left_out_when_the_persona_did_not_change_it():
    items = build([msg(NOW, "q"), msg(NOW + 1, "hi", True)],
                  [trace(1, NOW, "turn", {"draft": "hi", "outcome": "answered", "reply_ts": NOW + 1})])
    assert all(step.kind != "draft" for item in items for step in item.steps)


def test_an_unmatched_turn_stays_under_its_prompt_with_its_own_accounting():
    items = build([msg(NOW, "question"), msg(NOW + 1, "unrelated", True)],
                  [trace(1, NOW, "turn", {"draft": "unmatched", "outcome": "no_text"})])
    assert kinds(items) == ["user", "work", "bot"]
    assert items[1].meta == "no reply text" and items[1].steps[-1].text == "unmatched"


def test_queued_stale_and_in_flight_states():
    items = build([msg(NOW - 1000, "hi")], [trace(1, NOW - 1000, "turn", {})],
                  pending=[{"ts": NOW, "text": "next?"}])
    assert kinds(items)[-2:] == ["queued", "busy"] and items[-1].text == "waiting for the bot to pick it up"
    assert kinds(build([], pending=[{"ts": NOW - 700_000, "text": "old"}])) == ["stale"]
    working = build([msg(NOW - 3000, "thinking?")])
    assert working[-1].kind == "busy" and working[-1].text == "sigbot is working"
    assert working[-1].since_ms == NOW - 3000
    assert kinds(build([msg(NOW - 3000, "x")], alive=False)) == ["user"]  # no bot: the status says why
    assert kinds(build([msg(NOW - 3000, "x"), msg(NOW - 1000, "y", True)]))[-1] == "bot"


def test_a_day_change_gets_a_separator_but_the_first_message_does_not():
    items = build([msg(NOW - 86_400_000, "yesterday"), msg(NOW, "today")], [trace(1, NOW, "turn", {})])
    assert kinds(items) == ["user", "day", "user", "work"]
    assert items[1].text == "Wed 9 Dec"


def test_turn_meta_is_one_short_line():
    detail = {"usage": [{"prompt_tokens": 8002, "completion_tokens": 65}], "models": [["m", 2.0]],
              "outcome": "answered"}
    assert turn_meta(detail) == "2.0s · 8.0k in · 65 out"
    assert turn_meta({"usage": [{"prompt_tokens": 10, "completion_tokens": 2, "estimated": True}]}) == "~10 in · ~2 out"
    assert turn_meta({"outcome": "exception"}) == "failed"
```

Check the date: `NOW - 86_400_000` in Asia/Seoul is `Tue 8 Dec`, and `NOW` is `Wed 9 Dec`.
The separator names the new day, so `Wed 9 Dec`. If your NOW differs, fix the literal, not the code.

Run: `.venv/bin/python -m pytest -q tests/test_transcript.py -v`
Expected: FAIL with `ImportError: cannot import name 'Step'`.

**Step 2: Implement.** Add to `sigbot/tui/transcript.py`, below the humanizers:

```python
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from sigbot.console import CONSOLE_MAX_AGE

OUTCOMES = {"no_text": "no reply text", "exception": "failed"}


@dataclass(frozen=True)
class Step:
    """One line of a turn's work."""
    kind: str         # "model" | "reasoning" | "tool" | "result" | "draft" | "exception"
    text: str
    detail: str = ""  # muted tail: arguments, timing


@dataclass(frozen=True)
class Item:
    key: str           # stable across refreshes; the widget for a key is updated, never re-created
    kind: str          # "day" | "user" | "queued" | "stale" | "work" | "bot" | "note" | "busy"
    text: str = ""
    time: str = ""
    steps: tuple[Step, ...] = ()
    meta: str = ""     # the turn's accounting line
    since_ms: int = 0  # "busy": when the wait began, for the live elapsed counter


def _seconds(value: object) -> float | None:
    return float(value) if isinstance(value, (int, float)) else None


def turn_meta(detail: dict) -> str:
    """'5.3s · 16.4k in · 185 out · persona rewrote it': time, tokens, and only what's unusual."""
    seconds = sum(s for _, s in detail.get("models") or [] if _seconds(s) is not None)
    seconds += sum(t["seconds"] for t in detail.get("tool_details") or [] if _seconds(t.get("seconds")) is not None)
    parts = [duration(seconds)] if seconds else []
    if usage := detail.get("usage") or []:
        guess = "~" if any(u.get("estimated") for u in usage) else ""
        prompt = sum(int(u.get("prompt_tokens") or 0) for u in usage)
        completion = sum(int(u.get("completion_tokens") or 0) for u in usage)
        parts.append(f"{guess}{tokens(prompt)} in · {guess}{tokens(completion)} out")
    if detail.get("persona_rewritten"):
        parts.append("persona rewrote it")
    outcome = detail.get("outcome")
    if outcome not in (None, "answered", "ok"):
        parts.append(OUTCOMES.get(outcome, str(outcome)))
    return " · ".join(parts)


def work_item(trace: dict, reply: str | None) -> Item:
    """A turn trace as steps. `reply` is the answer it produced, or None when none is shown: then the
    draft is the only text there is; otherwise it is a step only when the persona changed it."""
    detail = trace["detail"]
    steps = [Step("model", str(model), duration(s) if _seconds(s) is not None else "")
             for model, s in detail.get("models") or []]
    if reasoning := detail.get("reasoning"):
        steps.append(Step("reasoning", str(reasoning)))
    tools = detail.get("tool_details") or []
    for tool in tools:
        timing = duration(tool["seconds"]) if _seconds(tool.get("seconds")) is not None else ""
        tail = " · ".join(filter(None, (arguments_summary(tool.get("arguments")), timing)))
        steps.append(Step("tool", str(tool.get("name") or "unknown"), tail))
        if result := tool.get("result"):
            steps.append(Step("result", str(result)))
    if not tools:
        steps.extend(Step("tool", str(name)) for name in detail.get("tools") or [])
    draft = str(detail.get("draft") or "")
    if draft and (reply is None or (detail.get("persona_rewritten") and draft != reply)):
        steps.append(Step("draft", draft))
    if exception := detail.get("exception"):
        steps.append(Step("exception", str(exception)))
    return Item(f"w:{trace['id']}", "work", steps=tuple(steps), meta="" if reply is not None else turn_meta(detail))


def build_items(rows: list[dict], traces: list[dict], pending: list[dict], *, tz: ZoneInfo, now_ms: float,
                bot_name: str, bot_alive: bool) -> list[Item]:
    """The DM in display order. `rows` are store.recent rows, `traces` this chat's trace rows,
    `pending` this chat's console_inbox rows."""
    bot_ts = {row["ts"] for row in rows if row["is_bot"]}
    for_reply: dict[int, list[dict]] = {}
    under_prompt: dict[int, list[dict]] = {}
    traced: set[int] = set()
    for trace in traces:
        traced.add(trace["msg_ts"])
        if trace["kind"] == "turn" and trace["detail"].get("reply_ts") in bot_ts:
            for_reply.setdefault(trace["detail"]["reply_ts"], []).append(trace)
        elif trace["kind"] in ("turn", "cap_drop", "send_failure"):
            under_prompt.setdefault(trace["msg_ts"], []).append(trace)

    entries = sorted([(row["ts"], False, row) for row in rows] + [(row["ts"], True, row) for row in pending],
                     key=lambda entry: (entry[0], entry[1]))
    items: list[Item] = []
    day = None
    for ts, is_pending, row in entries:
        local = datetime.fromtimestamp(ts / 1000, tz)
        if day is not None and local.date() != day:
            items.append(Item(f"day:{local.date()}", "day", f"{local:%a} {local.day} {local:%b}"))
        day = local.date()
        stamp = f"{local:%H:%M}"
        if is_pending:
            stale = now_ms - ts > CONSOLE_MAX_AGE * 1000
            items.append(Item(f"q:{ts}", "stale" if stale else "queued", row["text"], stamp))
        elif row["is_bot"]:
            turns = for_reply.get(ts, [])
            items.extend(work_item(trace, row["text"]) for trace in turns)
            meta = " · ".join(filter(None, (turn_meta(trace["detail"]) for trace in turns)))
            items.append(Item(f"b:{ts}", "bot", row["text"], stamp, meta=meta))
        else:
            items.append(Item(f"u:{ts}", "user", row["text"], stamp))
            for trace in under_prompt.get(ts, []):
                if trace["kind"] == "turn":
                    items.append(work_item(trace, None))
                else:
                    items.append(Item(f"n:{trace['id']}", "note", str(trace["detail"].get("message") or trace["kind"])))

    # Live state, derived without any bot change: a queued line waits for the pump; a consumed line
    # with no trace and no answer yet is being worked on. Both give up after the console's max age.
    if bot_alive and entries:
        ts, is_pending, row = entries[-1]
        fresh = now_ms - ts <= CONSOLE_MAX_AGE * 1000
        if is_pending and fresh:
            items.append(Item(f"busy:{ts}", "busy", "waiting for the bot to pick it up", since_ms=ts))
        elif not is_pending and not row["is_bot"] and ts not in traced and fresh:
            items.append(Item(f"busy:{ts}", "busy", f"{bot_name} is working", since_ms=ts))
    return items
```

**Step 3:** Run `tests/test_transcript.py`. Expected: all pass.

**Step 4: Commit.** `git commit -am "feat(console): transcript view model with live state"`

### Task 7: What each trace mode shows

**Files:** Modify `sigbot/tui/transcript.py`; test in `tests/test_transcript.py`.

**Step 1: Write the failing test.**

```python
from sigbot.tui.transcript import visible_steps


def test_compact_caps_tall_steps_and_hides_the_draft_full_shows_everything():
    steps = (Step("result", "one\ntwo\nthree\nfour"), Step("reasoning", "a\nb"), Step("draft", "d"))
    compact = visible_steps(steps, full=False)
    assert [s.text for s in compact] == ["one\ntwo\n… +2 lines", "a\n… +1 lines"]
    assert visible_steps(steps, full=True) == list(steps)
```

Run it. Expected: FAIL with `ImportError`.

**Step 2: Implement.** Add to `transcript.py`:

```python
# Compact mode shows this many lines of a step before "… +N lines"; full mode shows everything.
COMPACT_LINES = {"result": 2, "reasoning": 1, "exception": 2}


def visible_steps(steps: tuple[Step, ...], *, full: bool) -> list[Step]:
    """The steps a trace mode shows: compact caps tall steps and hides the draft; full shows all."""
    shown = []
    for step in steps:
        if step.kind == "draft" and not full:
            continue
        limit = None if full else COMPACT_LINES.get(step.kind)
        lines = step.text.splitlines() or [""]
        if limit is not None and len(lines) > limit:
            step = Step(step.kind, "\n".join(lines[:limit]) + f"\n… +{len(lines) - limit} lines", step.detail)
        shown.append(step)
    return shown
```

**Step 3:** Run it. Expected: PASS. **Step 4: Commit.** `git commit -am "feat(console): trace modes as a pure function"`

### Task 8: One widget per item

**Files:**
- Create: `sigbot/tui/messages.py`
- Create: `tests/test_tui_transcript.py`

**Step 1: Write the failing tests.** Create `tests/test_tui_transcript.py`:

```python
import pytest
from textual.app import App
from textual.widgets import Static

from sigbot.tui.messages import ItemView, Transcript, signal_content
from sigbot.tui.transcript import Item, Step


class Host(App):
    def __init__(self):
        super().__init__(ansi_color=True)
        self.theme = "ansi-dark"

    def compose(self):
        yield Transcript(id="t")


def texts(widget) -> str:
    return "\n".join(str(s.content) for s in widget.query(Static) if s.display)


def test_a_reply_shows_signal_styles_not_markers():
    content = signal_content("Friday **dentist** and `code`")
    assert content.plain == "Friday dentist and code"
    assert [(s.start, s.end, s.style) for s in content.spans] == [(7, 14, "bold"), (19, 23, "$secondary")]


@pytest.mark.asyncio
async def test_work_rows_follow_the_trace_mode_and_expand_on_their_own():
    app = Host()
    async with app.run_test() as pilot:
        t = app.query_one(Transcript)
        work = Item("w:1", "work", steps=(Step("tool", "search", "q=1 · 0.4s"), Step("result", "a\nb\nc")),
                    meta="0.4s")
        await t.sync([Item("u:1", "user", "hi", "14:00"), work], "compact")
        await pilot.pause()
        view = t.views()["w:1"]
        assert "… +1 lines" in texts(view) and "c" not in texts(view).splitlines()
        view.toggle()
        await pilot.pause()
        assert "c" in texts(view).splitlines()
        await t.sync([Item("u:1", "user", "hi", "14:00"), work], "hidden")
        await pilot.pause()
        assert view.display is False


@pytest.mark.asyncio
async def test_the_busy_row_counts_seconds_from_the_clock():
    app = Host()
    async with app.run_test() as pilot:
        t = app.query_one(Transcript)
        t.clock = lambda: 12_400
        await t.sync([Item("busy:1", "busy", "sigbot is working", since_ms=10_000)], "compact")
        await pilot.pause()
        assert "sigbot is working · 2s" in texts(t)
```

Run: `.venv/bin/python -m pytest -q tests/test_tui_transcript.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'sigbot.tui.messages'`.

**Step 2: Implement.** Create `sigbot/tui/messages.py`:

```python
"""The transcript's widgets: one per Item, a glyph column and a body that Textual wraps, so a
continuation line hangs under its text at any width and no code measures cells by hand."""
from __future__ import annotations

import time
from collections.abc import Callable

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.content import Content, Span
from textual.reactive import reactive
from textual.widgets import Static

from sigbot.formatting import styled_spans
from sigbot.tui.transcript import Item, visible_steps

SIGNAL_STYLES = {"**": "bold", "*": "italic", "~": "strike", "||": "reverse", "`": "$secondary", "```": "$secondary"}
GLYPHS = {"user": "›", "queued": "›", "stale": "›", "bot": "●", "note": "!"}
STEP_GLYPHS = {"model": "✻", "reasoning": " ", "tool": "→", "result": "⎿", "draft": "✎", "exception": "!"}
SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"


def signal_content(text: str) -> Content:
    """A reply as the phone shows it: Signal's five styles, nothing else."""
    plain, spans = styled_spans(text)
    return Content(plain, [Span(start, end, SIGNAL_STYLES[marker]) for start, end, marker in spans])


class Row(Horizontal):
    """Glyph, body, and an optional right-hand time."""
    DEFAULT_CSS = """
    Row { height: auto; }
    Row > .glyph { width: 2; }
    Row > .body { width: 1fr; }
    Row > .time { width: auto; padding-left: 2; color: $text-muted; }
    """

    def __init__(self, glyph: str, body: str | Content, *, time: str = "", classes: str = ""):
        super().__init__(classes=classes)
        self.parts = (glyph, body, time)

    def compose(self) -> ComposeResult:
        glyph, body, stamp = self.parts
        yield Static(glyph, classes="glyph", markup=False)
        yield Static(body, classes="body", markup=False)
        if stamp:
            yield Static(stamp, classes="time", markup=False)


class ItemView(Vertical):
    """The widget for one Item. A changed item, mode or expansion recomposes this widget only."""
    DEFAULT_CSS = """
    ItemView { height: auto; }
    ItemView.user, ItemView.queued, ItemView.stale, ItemView.bot, ItemView.day { margin-top: 1; }
    ItemView.user .glyph { color: $secondary; text-style: bold; }
    ItemView.user .body { text-style: bold; }
    ItemView.queued, ItemView.queued .time { color: $text-muted; }
    ItemView.stale .body, ItemView.stale .time { color: $warning; }
    ItemView.bot .glyph { color: $primary; }
    ItemView.note { color: $warning; padding-left: 2; }
    ItemView.day { color: $text-muted; text-align: center; }
    ItemView.work { padding-left: 2; color: $text-muted; }
    ItemView.work .model > .glyph { color: $secondary; }
    ItemView.work .tool > .body { color: $text; }
    ItemView.work .exception { color: $error; }
    ItemView.work:focus { background: $boost; }
    ItemView .meta { color: $text-muted; padding-left: 2; }
    ItemView.busy { padding-left: 2; color: $warning; }
    """
    item: reactive[Item] = reactive(Item("", ""), recompose=True)
    mode: reactive[str] = reactive("compact", recompose=True)
    expanded: reactive[bool] = reactive(False, recompose=True)

    def __init__(self, item: Item, mode: str, clock: Callable[[], float] = lambda: time.time() * 1000):
        super().__init__(classes=item.kind)
        self.can_focus = item.kind == "work"
        self.clock = clock
        self.set_reactive(ItemView.item, item)
        self.set_reactive(ItemView.mode, mode)

    def compose(self) -> ComposeResult:
        item = self.item
        self.display = not (self.mode == "hidden" and item.kind == "work")
        if item.kind == "day":
            yield Static(f"── {item.text} ──", markup=False)
        elif item.kind == "work":
            for step in visible_steps(item.steps, full=self.mode == "full" or self.expanded):
                tail = f"  {step.detail}" if step.detail else ""
                body = Content.assemble((step.text, "bold") if step.kind == "tool" else step.text, tail)
                yield Row(STEP_GLYPHS[step.kind], body, classes=step.kind)
            if item.meta and self.mode != "hidden":
                yield Static(item.meta, classes="meta", markup=False)
        elif item.kind == "busy":
            yield Static("", id="spinner", markup=False)
        else:
            body = signal_content(item.text) if item.kind == "bot" else item.text
            mark = {"queued": "queued", "stale": "not sent: too old"}.get(item.kind, item.time)
            yield Row(GLYPHS[item.kind], body, time=mark)
            if item.meta and self.mode != "hidden":
                yield Static(item.meta, classes="meta", markup=False)

    def on_mount(self) -> None:
        if self.item.kind == "busy":
            self.set_interval(0.1, self.spin)
            self.spin()

    def spin(self) -> None:
        elapsed = max(0.0, (self.clock() - self.item.since_ms) / 1000)
        frame = SPINNER[int(elapsed * 10) % len(SPINNER)]
        self.query_one("#spinner", Static).update(f"{frame} {self.item.text} · {elapsed:.0f}s")

    def on_click(self) -> None:
        self.toggle()

    def key_enter(self) -> None:
        self.toggle()

    def toggle(self) -> None:
        if self.item.kind == "work":
            self.expanded = not self.expanded
```

`Transcript` is added in Task 9. Add a temporary stub so the import works:
`class Transcript(VerticalScroll): pass`. The two widget tests need Task 9; run only the
`signal_content` test now:

Run: `.venv/bin/python -m pytest -q tests/test_tui_transcript.py::test_a_reply_shows_signal_styles_not_markers -v`
Expected: PASS.

**Step 3: Commit.** `git add sigbot/tui/messages.py tests/test_tui_transcript.py && git commit -m "feat(console): item widgets with glyph column and Signal styles"`

### Task 9: The transcript container: keyed, pinned to the bottom

**Files:** Modify `sigbot/tui/messages.py` (replace the stub); test in `tests/test_tui_transcript.py`.

**Step 1: Write the failing tests.**

```python
@pytest.mark.asyncio
async def test_sync_keeps_widgets_for_kept_keys_and_mounts_new_ones_in_order():
    app = Host()
    async with app.run_test() as pilot:
        t = app.query_one(Transcript)
        await t.sync([Item("u:1", "user", "hello"), Item("q:2", "queued", "next")], "compact")
        first = t.views()["u:1"]
        await t.sync([Item("u:1", "user", "hello"), Item("u:2", "user", "next"), Item("b:3", "bot", "hi")], "compact")
        await pilot.pause()
        assert [v.item.key for v in t.query_children(ItemView)] == ["u:1", "u:2", "b:3"]
        assert t.views()["u:1"] is first


@pytest.mark.asyncio
async def test_new_items_follow_the_bottom_but_never_pull_a_reader_back_down():
    app = Host()
    async with app.run_test(size=(60, 10)) as pilot:
        t = app.query_one(Transcript)
        items = [Item(f"b:{n}", "bot", f"line {n}") for n in range(30)]
        await t.sync(items, "compact")
        await pilot.pause(0.2)
        assert t.scroll_y == t.max_scroll_y > 0
        t.scroll_home(animate=False)
        await pilot.pause()
        await t.sync(items + [Item("b:99", "bot", "new")], "compact")
        await pilot.pause(0.2)
        assert t.scroll_y == 0 and t.has_new_below()
        t.scroll_end(animate=False)
        await pilot.pause()
        await t.sync(items + [Item("b:99", "bot", "new"), Item("b:100", "bot", "newer")], "compact")
        await pilot.pause(0.2)
        assert t.scroll_y == t.max_scroll_y and not t.has_new_below()
```

Run them. Expected: FAIL (`'Transcript' object has no attribute 'sync'`).

**Step 2: Implement.** Replace the stub in `messages.py`:

```python
class Transcript(VerticalScroll):
    """The conversation: keyed ItemViews, pinned to the bottom while the reader is there (anchor),
    left alone once they scroll up."""
    DEFAULT_CSS = "Transcript { height: 1fr; padding: 0 1; }"

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.mode = "compact"
        self.clock: Callable[[], float] = lambda: time.time() * 1000

    def on_mount(self) -> None:
        self.anchor()

    def views(self) -> dict[str, ItemView]:
        return {view.item.key: view for view in self.query_children(ItemView)}

    def has_new_below(self) -> bool:
        """Content below the visible part: the status line offers "↓ new below"."""
        return self.scroll_y < self.max_scroll_y

    async def sync(self, items: list[Item], mode: str) -> None:
        """Make the children match `items`: update kept keys in place, mount new ones in order,
        remove the rest. A refresh that changes nothing touches no widget."""
        self.mode = mode
        current = self.views()
        wanted = {item.key for item in items}
        gone = [view for key, view in current.items() if key not in wanted]
        if gone:
            await self.remove_children(gone)
        previous: ItemView | None = None
        for item in items:
            view = current.get(item.key)
            if view is None or view in gone:
                view = ItemView(item, mode, self.clock)
                if previous is not None:
                    await self.mount(view, after=previous)
                elif self.children:
                    await self.mount(view, before=0)
                else:
                    await self.mount(view)
            else:
                view.item, view.mode = item, mode
            previous = view
```

**Step 3:** Run `tests/test_tui_transcript.py`. Expected: all pass.

**Step 4: Commit.** `git commit -am "feat(console): keyed transcript that follows the bottom"`

### Task 10: Put the transcript in the Chat tab; delete the string renderer

**Files:**
- Modify: `sigbot/tui/chat.py`
- Modify: `tests/test_tui.py`

**Step 1: Rewrite the rendering half of `chat.py`.** Keep identity, linking and submission as they
are. Replace `compose`, `tick` and `_refresh_chat`, and delete these:
- `_clip`, `_block`
- `_arguments_summary`, `_usage_summary`
- `trace_lines`, `conversation_lines`
- `_append_message_text`, `_append_trace_text`
- `_wrap_cells`, `_trace_hanging_indent`, `_wrap_logical_part`
- `conversation_content`, `last_render`

```python
from zoneinfo import ZoneInfo

from sigbot.tui.messages import Transcript
from sigbot.tui.transcript import build_items

    def compose(self) -> ComposeResult:
        yield Static(BANNER, id="chat-banner", markup=False)
        yield Static("", id="chat-empty", markup=False)
        yield Transcript(id="conversation-scroll")
        yield Static("", id="health", markup=False)
        yield Input(placeholder="type a message exactly as you would in Signal", id="chat-input")

    def on_mount(self) -> None:
        self.query_one(Transcript).clock = self.app_ref.clock
        self._ticking = False
        self.refresh_state()
        self.set_interval(1.0, self.tick)

    async def tick(self) -> None:
        if self._ticking:  # a slow refresh is still running; the next interval will catch up
            return
        self._ticking = True
        try:
            await self._refresh_chat()
        except sqlite3.OperationalError as exc:
            if not database_busy(exc):
                raise
            self.query_one("#health", Static).update("database busy — retrying chat refresh")
        finally:
            self._ticking = False

    async def _refresh_chat(self) -> None:
        if not self.app_ref.db_ready or self.store is None or not self.link():
            return
        now = self.app_ref.clock()
        pending = self.store.console_pending()
        alive = pump_alive(self.store, now)
        items = build_items(self.store.recent(self.chat_key, 50), self.store.traces(self.chat_key),
                            self.pending_for_chat(pending), tz=ZoneInfo(self.settings.timezone or "UTC"),
                            now_ms=now, bot_name=self.settings.bot_name, bot_alive=alive)
        empty = self.query_one("#chat-empty", Static)
        empty.display = not items
        empty.update("(no messages yet)" + ("\n" + PHONE_HINT if not self.uuid and self.number else ""))
        await self.query_one(Transcript).sync(items, self.trace_mode)
        oldest = pending[0]["ts"] if pending else None
        if not alive:
            status = NO_BOT
        elif oldest and now - oldest > 3000:
            status = "the bot is slow to pick up console messages; typed messages stay queued until it does"
        else:
            model = chat_models(self.settings, self.store, self.chat_key)[0]
            status = f"reply model: {model} · traces: {self.trace_mode}"
        self.query_one("#health", Static).update(status)
```

`refresh_state`, `submitted`, and `ConsoleApp.action_toggle_traces` called `self.tick()`
synchronously. Change those calls to `self.call_later(self.tick)`; in `action_toggle_traces`,
`chat.call_later(chat.tick)`. In `_set_identity`, replace `self.query_one("#conversation", Static).update("")` with
`self.query_one(Transcript).remove_children()`.

**Step 2: Port the tests.** In `tests/test_tui.py`, add the helper:

```python
def transcript_text(app) -> str:
    """The visible transcript, top to bottom, as plain text."""
    from sigbot.tui.messages import Transcript

    return "\n".join(str(s.content) for s in app.chat_tab().query_one(Transcript).query(Static) if s.display)
```

Then go through the tests:

| Old test | Change |
|---|---|
| `…queues_console_inbox_and_health_is_honest` | `await pilot.pause()` after submit. Use `transcript_text(app)` for `"hello bot"` and `"queued"`. The dim-span check becomes `chat.query_one(Transcript).views()[f"q:{ts}"].has_class("queued")` |
| `…renders_operator_and_bot_history_and_traces` | assert via `transcript_text`. The draft shows only with `persona_rewritten: True` and after `app.action_toggle_traces()` to full |
| `…queued_console_message_becomes_history…` | after the swap, `views()` has `u:{ts}` and no `q:{ts}` |
| `…history_with_brackets_is_plain_text…` | `transcript_text` contains the literal brackets |
| `…trace_helpers_format_compact_arguments…` | delete (covered by `test_tool_arguments_read_as_key_value_pairs`) |
| `…conversation_content_uses_colored_block_rails…`, `…wraps_long_rows…` | delete (rails are gone; Textual wraps; snapshots at 80 cols cover it) |
| `…trace_modes_collapse_expand_and_hide…` | delete (covered by Tasks 7 and 8 tests) |
| `…exact_trace_links…`, `…unmatched_turn_trace…` | keep one app-level wiring check each on `transcript_text` order; the detail lives in `tests/test_transcript.py` |
| `…banner_wraps_and_layout_regions…` | `#conversation-scroll` is now the `Transcript`; its height stays `1fr` |
| tests calling `chat.tick()` | `await chat.tick()` |

Run: `.venv/bin/python -m pytest -q tests/test_tui.py tests/test_tui_transcript.py tests/test_transcript.py -v`
Expected: all pass. Then the full suite. Expected: all pass.

**Step 3: Snapshots.** Run `scripts/console_shots.py` and check Chat against Section 2:
- glyph column with hanging continuation lines
- bold "dentist at 10:30"
- one-line accounting
- the queued row and the spinner visible at the bottom
- draft hidden

Accept with `--snapshot-update`.

**Step 4: Commit.** `git commit -am "feat(console): chat transcript as keyed widgets; drop the string renderer"`

---

## Phase 3: Composer and status

### Task 11: A composer that behaves like a harness prompt

Enter sends. Ctrl+J starts a new line, and so does Shift+Enter where the terminal reports it.
Up on the first line walks back through what you sent, and Down returns to your draft. Esc clears.

**Files:**
- Create: `sigbot/tui/composer.py`
- Create: `tests/test_tui_composer.py`
- Modify: `sigbot/tui/chat.py` (`Input` → `Composer`)
- Modify: `tests/test_tui.py`

**Step 1: Write the failing tests.** Create `tests/test_tui_composer.py`:

```python
import pytest
from textual.app import App

from sigbot.tui.composer import Composer


class Host(App):
    def __init__(self):
        super().__init__()
        self.sent = []

    def compose(self):
        yield Composer(id="c")

    def on_composer_submitted(self, message):
        self.sent.append(message.text)
        message.composer.remember(message.text)
        message.composer.clear()


@pytest.mark.asyncio
async def test_enter_sends_and_ctrl_j_starts_a_new_line():
    app = Host()
    async with app.run_test() as pilot:
        app.query_one(Composer).focus()
        await pilot.press("h", "i", "ctrl+j", "x", "enter")
        await pilot.pause()
        assert app.sent == ["hi\nx"] and app.query_one(Composer).text == ""


@pytest.mark.asyncio
async def test_up_and_down_walk_the_history_and_return_to_the_draft():
    app = Host()
    async with app.run_test() as pilot:
        c = app.query_one(Composer)
        c.history = ["first", "second"]
        c.focus()
        await pilot.press("d", "up")
        assert c.text == "second"
        await pilot.press("up")
        assert c.text == "first"
        await pilot.press("down", "down")
        assert c.text == "d"


@pytest.mark.asyncio
async def test_escape_clears_and_an_empty_enter_sends_nothing():
    app = Host()
    async with app.run_test() as pilot:
        app.query_one(Composer).focus()
        await pilot.press("a", "escape", "enter")
        await pilot.pause()
        assert app.query_one(Composer).text == "" and app.sent == []
```

Run them. Expected: FAIL with `ModuleNotFoundError`.

**Step 2: Implement.** Create `sigbot/tui/composer.py`:

```python
"""The message box: a TextArea that sends on Enter, like a coding harness's prompt."""
from __future__ import annotations

from dataclasses import dataclass

from textual import events
from textual.message import Message
from textual.widgets import TextArea


class Composer(TextArea):
    """Enter sends; Ctrl+J (or Shift+Enter where the terminal reports it) starts a new line; Up on
    the first line and Down on the last walk through what was sent before; Esc clears."""

    DEFAULT_CSS = """
    Composer { height: auto; min-height: 3; max-height: 10; margin: 0 1; padding: 0 1;
               border: round $text-muted; background: ansi_default; }
    Composer:focus { border: round $secondary; }
    Composer > .text-area--placeholder { color: $text-muted; }
    Composer > .text-area--cursor-line { background: ansi_default; }
    """

    @dataclass
    class Submitted(Message):
        composer: "Composer"
        text: str

    def __init__(self, **kwargs):
        kwargs.setdefault("soft_wrap", True)
        kwargs.setdefault("highlight_cursor_line", False)
        kwargs.setdefault("show_line_numbers", False)
        super().__init__(**kwargs)
        self.history: list[str] = []
        self._walk: int | None = None  # index into history while walking it
        self._draft = ""

    def remember(self, text: str) -> None:
        if text and (not self.history or self.history[-1] != text):
            self.history.append(text)
        self._walk = None

    async def _on_key(self, event: events.Key) -> None:
        if event.key == "enter":
            event.stop()
            event.prevent_default()
            if self.text.strip():
                self.post_message(self.Submitted(self, self.text.strip()))
            return
        if event.key in ("shift+enter", "ctrl+j"):
            event.stop()
            event.prevent_default()
            self.insert("\n")
            return
        if event.key == "escape" and self.text:
            event.stop()
            event.prevent_default()
            self.clear()
            self._walk = None
            return
        await super()._on_key(event)

    def action_cursor_up(self, select: bool = False) -> None:
        if select or self.cursor_location[0] > 0 or not self.history:
            return super().action_cursor_up(select)
        if self._walk is None:
            self._draft, self._walk = self.text, len(self.history)
        if self._walk > 0:
            self._walk -= 1
            self._show(self.history[self._walk])

    def action_cursor_down(self, select: bool = False) -> None:
        last_line = self.cursor_location[0] >= self.document.line_count - 1
        if select or self._walk is None or not last_line:
            return super().action_cursor_down(select)
        self._walk += 1
        if self._walk >= len(self.history):
            self._walk = None
            self._show(self._draft)
        else:
            self._show(self.history[self._walk])

    def _show(self, text: str) -> None:
        self.text = text
        self.move_cursor(self.document.end)
```

**Step 3:** Run `tests/test_tui_composer.py`. Expected: 3 passed.

**Step 4: Use it in the Chat tab.** In `chat.py`, `compose` yields
`Composer(id="chat-input", placeholder=…)` in place of the `Input`. The handler becomes
`@on(Composer.Submitted, "#chat-input")` with the same body; it calls `event.composer.remember(text)`
and `event.composer.clear()` only after a successful queue. History comes from the DM itself, so it
survives restarts. In `_refresh_chat`, after reading rows:
`self.query_one(Composer).history = [r["text"] for r in rows if not r["is_bot"]]` (assign only when
the composer isn't mid-walk: `if composer._walk is None`).

`ConsoleApp.check_action` already treats any `TextArea` as typing, so letter keys stay inert.
In `tests/test_tui.py`, replace `Input.Submitted(box, …)` calls with typing and `pilot.press("enter")`,
or post `Composer.Submitted(box, text)`. Keep each assertion.

Run the full suite. Expected: PASS. **Commit:** `git commit -am "feat(console): multi-line composer with sent-message history"`

### Task 12: Status in the composer's border; the banner becomes the placeholder

This frees 3 rows: the banner (2) and the health line (1).

**Files:** Modify `sigbot/tui/chat.py` and `tests/test_tui.py`.

**Step 1: Write the failing tests.**

```python
from sigbot.tui.chat import status_line


def test_status_line_says_whether_a_bot_reads_which_model_and_how_traces_show():
    assert status_line(alive=True, slow=False, model="nim/x/model-a", mode="compact", new_below=False).plain \
        == "● bot reading · model-a · traces compact"
    assert status_line(alive=True, slow=False, model="m", mode="full", new_below=True).plain.endswith("↓ new below")
    assert status_line(alive=True, slow=True, model="m", mode="compact", new_below=False).plain.startswith(
        "● bot is slow to pick up")
    assert status_line(alive=False, slow=False, model="m", mode="compact", new_below=False).plain \
        == "○ no bot is reading console messages · sending is paused"


@pytest.mark.asyncio
async def test_the_dm_warning_lives_in_the_placeholder_and_refusals_are_toasts(monkeypatch):
    from sigbot.tui.composer import Composer

    app, settings = console_app(initial_tab="chat", bot_running=False)
    notes = []
    monkeypatch.setattr(app, "notify", lambda message, **kw: notes.append((message, kw.get("severity"))))
    async with app.run_test() as pilot:
        box = app.chat_tab().query_one(Composer)
        assert "your real DM" in str(box.placeholder) and not app.query("#chat-banner")
        assert "no bot is reading" in str(box.border_subtitle)
        box.text = "hello"
        await pilot.press("enter")
        await pilot.pause()
        assert notes and notes[-1][1] == "warning" and "not sent" in notes[-1][0]
        assert box.text == "hello" and settings.store.console_pending() == []
```

Run them. Expected: FAIL (`cannot import name 'status_line'`).

**Step 2: Implement.** In `chat.py`:

```python
from textual.content import Content

def status_line(*, alive: bool, slow: bool, model: str, mode: str, new_below: bool) -> Content:
    """The composer's bottom-border line: is a bot reading, which model answers, how traces show."""
    if not alive:
        return Content.assemble(("○ ", "$warning"), ("no bot is reading console messages · sending is paused", "$warning"))
    head = ("● ", "$warning") if slow else ("● ", "$success")
    state = "bot is slow to pick up" if slow else "bot reading"
    tail = f" · {model.split('/')[-1]} · traces {mode}" + (" · ↓ new below" if new_below else "")
    return Content.assemble(head, state, tail)
```

- `compose`: drop `#chat-banner` and `#health`. The composer placeholder is
  `f"Message {bot_name} · your real DM, replies also reach your phone · / for commands"`, set in
  `on_mount` once settings exist. The empty state (`#chat-empty`) carries the full `BANNER` text and
  `PHONE_HINT`.
- `_refresh_chat`: set `composer.border_subtitle = status_line(alive=alive, slow=…, model=…, mode=self.trace_mode, new_below=transcript.has_new_below())`.
  `link()` failures set `border_subtitle` to the `ConsoleError` text in `$warning`.
- `submitted`: `NOT_SENT` → `self.app_ref.notify(NOT_SENT, severity="warning", timeout=8)`.
  Database busy becomes `notify("database busy — message not sent; press Enter to retry", severity="warning")`.
- Remove `#chat-banner` and `#health` from `style.APP_CSS`.
- `console_app()` in `tests/test_tui.py` already takes `bot_running`; use it.

Run the full suite. Expected: PASS. Then fix the tests that read `#health`: they now read
`str(composer.border_subtitle)` or captured notes. The test
`test_banner_wraps_and_layout_regions_keep_flexible_height` loses its banner assertion.

**Step 3: Snapshots.** Review: the bottom chrome is the composer (3 rows) plus the footer (1). The status
sits in the composer's bottom border. The no-bot snapshot shows the yellow `○` line.
Then `--snapshot-update`.

**Step 4: Commit.** `git commit -am "feat(console): status in the composer border, toasts for refusals"`

### Task 13: Slash-command menu

**Files:**
- Modify: `sigbot/bot.py` (lift the instant-lane verbs into `COMMAND_VERBS`)
- Create: `sigbot/tui/commands.py`
- Modify: `sigbot/tui/composer.py`, `sigbot/tui/chat.py`
- Test: `tests/test_tui_composer.py`

**Step 1: Write the failing tests.**

```python
from sigbot.bot import COMMAND_VERBS
from sigbot.tui.commands import COMMANDS, complete


def test_the_menu_knows_exactly_the_commands_the_bot_answers():
    assert {verb for verb, _ in COMMANDS} == set(COMMAND_VERBS) | {"/help", "/version"}


def test_completion_filters_by_prefix():
    assert [verb for verb, _ in complete("/mo")] == ["/model"]
    assert complete("hello") == [] and complete("/model 2") == []


@pytest.mark.asyncio
async def test_tab_completes_the_highlighted_command_and_enter_does_not_send_a_fragment():
    from sigbot.tui.composer import CommandMenu

    app = MenuHost()
    async with app.run_test() as pilot:
        app.query_one(Composer).focus()
        await pilot.press("/", "m", "o")
        await pilot.pause()
        assert app.query_one(CommandMenu).display
        await pilot.press("tab")
        assert app.query_one(Composer).text == "/model " and not app.query_one(CommandMenu).display
        await pilot.press("enter")
        assert app.sent == ["/model"]
```

with a `MenuHost` that yields `CommandMenu(id="menu")` and `Composer(id="c")`, and sets
`composer.menu = menu` in `on_mount`.

Run them. Expected: FAIL (`cannot import name 'COMMAND_VERBS'`).

**Step 2: Implement.**

In `sigbot/bot.py`, above the instant-lane function (around line 195):

```python
# Every slash verb answered from pure code (the instant lane). The console's command menu lists these.
COMMAND_VERBS = ("/link", "/unlink", "/model", "/settings", "/admin", "/persona", "/tasks", "/cancel",
                 "/privacy", "/usage")
```

Make the function `return verb in COMMAND_VERBS`.

Create `sigbot/tui/commands.py`:

```python
"""The bot's slash commands, for the composer's menu. A test keeps this equal to bot.COMMAND_VERBS."""
from __future__ import annotations

COMMANDS: tuple[tuple[str, str], ...] = (
    ("/help", "what I can do"),
    ("/version", "the running version"),
    ("/model", "see or switch the AI models for this chat"),
    ("/tasks", "what's scheduled here"),
    ("/cancel", "cancel one scheduled task: /cancel <id>"),
    ("/settings", "this chat's settings"),
    ("/usage", "this month's tokens and searches"),
    ("/persona", "see or shape my personality here"),
    ("/link", "link a group to this private chat"),
    ("/unlink", "unlink a group"),
    ("/privacy", "what is kept about you, and where"),
    ("/admin", "operator: settings, persona, deciders, removed groups"),
)


def complete(text: str) -> list[tuple[str, str]]:
    """Commands that `text` could be the start of; none once a space follows the verb."""
    if not text.startswith("/") or " " in text:
        return []
    return [(verb, about) for verb, about in COMMANDS if verb.startswith(text.lower())]
```

In `sigbot/tui/composer.py`, add the menu and route keys to it while it is open:

```python
from textual.widgets import OptionList
from textual.widgets.option_list import Option

from sigbot.tui.commands import complete


class CommandMenu(OptionList):
    DEFAULT_CSS = """
    CommandMenu { display: none; height: auto; max-height: 8; margin: 0 1; border: round $text-muted;
                  background: ansi_default; }
    """

    def show_for(self, text: str) -> None:
        matches = complete(text)
        self.clear_options()
        self.add_options([Option(f"{verb}  {about}", id=verb) for verb, about in matches])
        self.display = bool(matches)
        if matches:
            self.highlighted = 0

    def chosen(self) -> str | None:
        if not self.display or self.highlighted is None:
            return None
        return self.get_option_at_index(self.highlighted).id
```

In `Composer`:
- add `self.menu: CommandMenu | None = None`
- add `def on_text_area_changed(self, event): if self.menu: self.menu.show_for(self.text)`
- in `_on_key`, before the `enter` branch: if `event.key in ("tab", "enter")` and
  `(verb := self.menu and self.menu.chosen())`, then stop and prevent default, set
  `self.text = verb + " "`, move the cursor to the end, set `self.menu.display = False`, and return.
- in `action_cursor_up` and `action_cursor_down`: if `self.menu and self.menu.display`, call
  `self.menu.action_cursor_up()` / `self.menu.action_cursor_down()` and return.
- `escape` closes the menu first.

A complete verb followed by Enter (no menu: the text has a space or matches nothing) sends as usual.
Once the text is `/model `, `complete` returns `[]`, so the menu closes and the next Enter sends.

In `chat.py`, `compose` yields `CommandMenu(id="command-menu")` just above the composer, and
`on_mount` sets `composer.menu`.

Run the tests. Expected: PASS. Full suite: PASS. **Commit:** `git commit -am "feat(console): slash-command menu from the bot's own command list"`

---

## Phase 4: Interaction

### Task 14: Expand one turn

**Files:** Modify `sigbot/tui/app.py`, `sigbot/tui/chat.py`, `sigbot/tui/help.py`; test in `tests/test_tui.py`.

**Step 1: Write the failing test.**

```python
@pytest.mark.asyncio
async def test_ctrl_o_expands_the_latest_turn_only():
    from tests.tui_scenarios import console_scenario
    from sigbot.tui.messages import ItemView, Transcript

    app = console_scenario("chat")
    async with app.run_test(size=(116, 40)) as pilot:
        await pilot.pause(0.3)
        works = [v for v in app.chat_tab().query_one(Transcript).query_children(ItemView) if v.item.kind == "work"]
        await pilot.press("ctrl+o")
        await pilot.pause()
        assert works[-1].expanded and not works[0].expanded
```

Run it. Expected: FAIL (no `ctrl+o` binding).

**Step 2: Implement.**
- `app.py`: add `Binding("ctrl+o", "expand_last", "expand")` to `BINDINGS` and `"expand_last"` to
  `CONTEXT_ACTIONS`. `action_applies` returns `active == "chat"` for it.
  `def action_expand_last(self): self.chat_tab().expand_last()`.
- `chat.py`:

```python
    def expand_last(self) -> None:
        works = [v for v in self.query_one(Transcript).query_children(ItemView) if v.item.kind == "work"]
        if works:
            works[-1].toggle()
        else:
            self.app_ref.notify("no trace to expand yet", timeout=3)
```

- Work rows are focusable: Tab moves from the composer into them, and Enter or a click toggles one
  (Task 8 code).
- `help.py`: the Chat section becomes:

```
Chat
  Enter         send · Ctrl+J new line · Up/Down earlier messages · Esc clear
  /             commands: Tab or Enter completes, Up/Down choose
  Ctrl+O        open or close the latest turn's trace
  Tab, Enter    move to a turn's trace and open or close it
  Ctrl+T        traces for every turn: compact → full → hidden
  Ctrl+C        copy the selection, clear the box, or press twice to quit
  Ctrl+P        command palette
```

Run: PASS. **Commit:** `git commit -am "feat(console): expand one turn with ctrl+o, enter or a click"`

### Task 15: Ctrl+C copies, clears, then quits on the second press

**Files:** Modify `sigbot/tui/app.py`; test in `tests/test_tui.py` (update
`test_console_keybindings_and_banner_wrapping_contract`).

**Step 1: Write the failing tests.**

```python
@pytest.mark.asyncio
async def test_ctrl_c_clears_the_box_first_and_quits_only_when_pressed_twice(monkeypatch):
    from sigbot.tui.composer import Composer

    app, _ = console_app(initial_tab="chat")
    notes = []
    monkeypatch.setattr(app, "notify", lambda message, **kw: notes.append(message))
    async with app.run_test() as pilot:
        box = app.chat_tab().query_one(Composer)
        box.text = "half a thought"
        await pilot.press("ctrl+c")
        assert box.text == "" and app.is_running
        await pilot.press("ctrl+c")
        assert app.is_running and "press Ctrl+C again to quit" in notes
        await pilot.press("ctrl+c")
        await pilot.pause()
    assert not app.is_running


def test_ctrl_c_stays_a_priority_binding():
    keys = {binding.key: binding for binding in ConsoleApp.BINDINGS}
    assert keys["ctrl+c"].priority is True and keys["ctrl+c"].action == "copy_or_quit"
```

Run them. Expected: FAIL.

**Step 2: Implement.** In `app.py`:

```python
        Binding("ctrl+c", "copy_or_quit", "quit", priority=True),
    ...
    QUIT_WINDOW_MS = 2000

    def action_copy_or_quit(self) -> None:
        """Copy a selection; else clear a typed message; else quit on a second press within 2s."""
        if selected := self.screen.get_selected_text():
            self.copy_to_clipboard(selected)
            self.screen.clear_selection()
            self.notify("copied", timeout=2)
            return
        focused = self.focused
        if isinstance(focused, TextArea) and focused.text:
            focused.clear()
            return
        now = self.clock()
        if now - getattr(self, "_quit_armed_at", -self.QUIT_WINDOW_MS) <= self.QUIT_WINDOW_MS:
            self.exit()
            return
        self._quit_armed_at = now
        self.notify("press Ctrl+C again to quit", timeout=2)

    def action_copy_last_reply(self) -> None:
        rows = self.store_obj.recent(self.chat_tab().chat_key, 50) if self.store_obj else []
        reply = next((r["text"] for r in reversed(rows) if r["is_bot"]), "")
        if reply:
            self.copy_to_clipboard(reply)
            self.notify("copied the last reply", timeout=2)
```

The test's clock is fixed, so the two presses are always "within 2s". A clock that advances would
need a second test; skip it unless a bug calls for one.

Copying uses OSC 52. iTerm2, Ghostty, kitty and WezTerm support it; Terminal.app doesn't. Say so in
the help text.

Run: PASS. **Commit:** `git commit -am "feat(console): ctrl+c copies, clears, then quits on a second press"`

### Task 16: A command palette with sigbot's own commands

**Files:** Create `sigbot/tui/palette.py`; modify `sigbot/tui/app.py`; test in `tests/test_tui.py`.

**Step 1: Write the failing test.**

```python
@pytest.mark.asyncio
async def test_the_palette_offers_console_commands():
    from sigbot.tui.palette import ACTIONS, ConsoleCommands

    assert ConsoleCommands in ConsoleApp.COMMANDS
    names = [name for name, _, _ in ACTIONS]
    assert {"Go to Chat", "Cycle traces", "Expand latest trace", "Copy last reply"} <= set(names)
```

**Step 2: Implement.** Create `sigbot/tui/palette.py`:

```python
"""Console commands for Textual's palette (Ctrl+P)."""
from __future__ import annotations

from functools import partial

from textual.command import DiscoveryHit, Hit, Hits, Provider

ACTIONS: tuple[tuple[str, str, str], ...] = (
    ("Go to Setup", "show_tab('setup')", "the first-run checklist"),
    ("Go to Settings", "show_tab('settings')", "every runtime setting"),
    ("Go to Chat", "show_tab('chat')", "your DM with the bot"),
    ("Cycle traces", "toggle_traces", "compact → full → hidden"),
    ("Expand latest trace", "expand_last", "open or close the newest turn's work"),
    ("Copy last reply", "copy_last_reply", "the bot's newest message, to the clipboard"),
    ("Show or hide logs", "toggle_logs", "the console log panel"),
    ("Keys", "help", "every key in one list"),
)


class ConsoleCommands(Provider):
    async def discover(self) -> Hits:
        for name, action, about in ACTIONS:
            yield DiscoveryHit(name, partial(self.app.run_action, action), help=about)

    async def search(self, query: str) -> Hits:
        matcher = self.matcher(query)
        for name, action, about in ACTIONS:
            if (score := matcher.match(name)) > 0:
                yield Hit(score, matcher.highlight(name), partial(self.app.run_action, action), help=about)
```

In `app.py`: `COMMANDS = App.COMMANDS | {ConsoleCommands}`.

Run: PASS. **Commit:** `git commit -am "feat(console): sigbot commands in the palette"`

---

## Phase 5: Setup and Settings speak the same language

### Task 17: Settings: groups as headings, values that fit, a readable detail pane

**Files:** Modify `sigbot/tui/settings.py` (`compose`, `refresh_rows`, `show_detail`); test in `tests/test_tui.py`.

**Step 1: Write the failing tests.**

```python
@pytest.mark.asyncio
async def test_settings_names_each_group_once_without_emoji_and_never_scrolls_sideways():
    from textual.widgets import DataTable

    app, _ = console_app()
    async with app.run_test(size=(116, 28)):
        table = app.settings_tab().query_one("#settings-table", DataTable)
        groups = [str(table.get_row_at(i)[0]) for i in range(table.row_count)]
        named = [g for g in groups if g]
        assert named == list(dict.fromkeys(named))          # each group once, at its first row
        assert all(g[0].isalpha() for g in named)           # no leading emoji
        assert not table.show_horizontal_scrollbar


@pytest.mark.asyncio
async def test_settings_detail_says_changed_or_default_in_words():
    app, settings = console_app()
    settings.set("daily_cap", 7)
    async with app.run_test():
        tab = app.settings_tab()
        tab.show_detail("daily_cap")
        detail = str(tab.query_one("#detail", Static).content)
        assert "changed from the default" in detail and "Default: no" not in detail
```

Run them. Expected: FAIL.

**Step 2: Implement.**
- `refresh_rows`: show the group label only on a group's first row and strip its emoji:
  `label = group.label.split(" ", 1)[1] if not group.label[0].isalnum() else group.label`. Put it in
  the cell as `Text(label, style=CELL["group"])` on the first row and `Text("")` after. Truncate the
  value cell to 36 characters with `…`; the full value stays in the detail pane.
- CSS (`style.APP_CSS`): `#settings-table { overflow-x: hidden; }` and
  `#filter { border: none; height: 1; padding: 0 1; }`. Change the filter placeholder to
  `"/ filter settings"`.
- `show_detail`: build `Content.assemble` lines.
  - first line: the key in bold, then `  ({kind})` in `$text-muted`
  - `current  {display}`
  - `"default"` if `is_default`, else `"changed from the default"`
  - a blank line, then the description
  - the restart note in `$warning`
  - the secret note in `$text-muted`

Run: PASS. Snapshots: review Settings at both sizes; accept. **Commit:** `git commit -am "feat(console): settings grouped once, values that fit, worded detail"`

### Task 18: Setup: coloured state marks, no sideways scroll, a progress summary

**Files:** Modify `sigbot/tui/setup.py` (`MARKS` use, `refresh_steps`, the summary line); test in `tests/test_tui_setup.py`.

**Step 1: Write the failing test.**

```python
@pytest.mark.asyncio
async def test_setup_list_fits_and_says_how_far_along_it_is():
    from textual.widgets import DataTable
    from tests.tui_scenarios import console_scenario

    app = console_scenario("setup")
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause(0.3)
        table = app.setup_tab().query_one("#setup-table", DataTable)
        assert not table.show_horizontal_scrollbar
        summary = str(app.setup_tab().query_one("#setup-summary", Static).content)
        assert summary.startswith("Setup ·") and "of" in summary
```

**Step 2: Implement.**
- Marks: `Text(mark, style=CELL["done"])` for done, `CELL["todo"]` for todo, `CELL["waiting"]` for
  waiting.
- Status cell: truncate to the column's share of the width. Use 32 characters with `…`; the detail
  pane already shows the full text.
- `#setup-table { overflow-x: hidden; }`.
- Summary: `Setup · 6 of 7 done · next: Signal bridge` in `$text-muted`. When all are done:
  `Setup · all done`.

Run: PASS. Snapshots: review and accept. **Commit:** `git commit -am "feat(console): setup marks in colour, fits its width, progress summary"`

---

## Phase 6 (optional, bot side): live work while the bot thinks

Today the spinner says *that* the bot is working. Harnesses show *what*: the tool running now.
This needs the bot to write progress, and the Pi runs the new bot only after a deploy.

### Task 19: Progress rows from the Brain

**Files:**
- Modify: `sigbot/brain.py`, at the tool call (the `stats.tool_details.append` block, around line 565)
  and at model-call start in `_complete` (around line 587)
- Modify: `sigbot/store.py`: `trace_add` accepts `kind="progress"`, and the ring prune keeps at most 20
  progress rows per message
- Modify: `sigbot/tui/transcript.py`: `build_items` shows the progress steps of the in-flight
  message as a `work` item above the `busy` row, and ignores progress rows once a `turn` row exists
  for that `msg_ts`
- Tests: `tests/test_console_trace.py`, `tests/test_transcript.py`

**Design.** Only for the operator DM, using the same `resolve_identity` check as
`_write_console_trace`. Write one `progress` row per tool start, as
`{"step": "tool", "name": …, "arguments": …[:400]}`, and one per model call start, as
`{"step": "model", "model": …}`. A failed write never breaks a reply: log a warning and go on. The
final `turn` row supersedes them, and the next prune removes them. Each new row costs a few small
SQLite writes per turn, and only in the operator's DM.

Follow the same TDD rhythm:
1. A Brain test: an operator-DM reply with one tool writes a model `progress` row, then a tool row,
   before the `turn` row. A group reply writes none.
2. A `build_items` test: an in-flight message with two progress rows shows `work` (2 steps) then
   `busy` with the running tool's name in its text: `sigbot is running search_history`.

**Commit:** `git commit -am "feat(console): live progress rows for the operator DM"`

---

## 5. Definition of done (the 99%)

Automated:
- [ ] Full suite green; snapshot tests for every tab at 116×28 and 80×24, plus no-bot Chat.
- [ ] No `bright_*`/colour-name literals in `sigbot/tui/*.py` outside `style.CELL`:
  `grep -nE '"(bright_)?(red|green|yellow|blue|magenta|cyan)"' sigbot/tui/*.py` lists only `style.py`.
- [ ] `chat.py` has no wrapping or string-styling code (`grep -n "_wrap\|divide_line\|cell_len" sigbot/tui/chat.py` is empty).

Manual QA on the Pi:
1. Launch with `docker compose exec -e TERM -e COLORTERM bot sigbot chat` from Terminal.app, then
   from iTerm2 or Ghostty. Colours follow each terminal's palette. Nothing is red unless something failed.
2. At 80×24 and at full screen: no horizontal scrollbars; replies wrap with a hanging indent under the
   text, not under the glyph.
3. Switch the terminal to a light profile and relaunch with `SIGBOT_CONSOLE_THEME=ansi-light`.
   Everything stays readable.
4. Send "what's on friday?". You should see, in order:
   1. `›` with `queued`, and a spinner reading "waiting for the bot to pick it up"
   2. the spinner switching to "sigbot is working · Ns"
   3. work rows, then `●` with the answer and a one-line accounting under it
5. Scroll up while a reply arrives. You aren't pulled down, and the border says `↓ new below`.
   Scrolling to the end follows again.
6. Ctrl+O opens the latest turn; Enter on a focused turn toggles it; Ctrl+T cycles every turn.
7. Type `/mo`, press Tab: `/model ` appears; Enter sends it. Up recalls the last message; Ctrl+J
   makes a new line.
8. With text typed, Ctrl+C clears it. Ctrl+C twice quits.
9. Stop the bot (`docker compose stop bot`; the console keeps the DB open). Within 20 s the border
   reads `○ no bot is reading…`, and Enter shows a toast and keeps the draft.

## 6. Out of scope, the last 1%

- **Streaming reply text.** The bot sends whole messages to Signal; showing tokens the phone never
  sees would be fake.
- **Images and attachments in the console.** The console is text-only by design (the banner said so).
- **Persisting the theme choice from the palette.** Use `SIGBOT_CONSOLE_THEME`.
- **Mouse text selection inside the composer while the menu is open.** Leave it as Textual's default.
