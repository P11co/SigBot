import logging
import os
import time

import pytest
from textual import actions
from textual.widgets import Input, Static

from sigbot.console import database_exists
from sigbot.tui.app import ConsoleApp
from sigbot.tui.composer import Composer

from tests.fakes import make_cfg


def console_app(initial_tab="settings", bot_running=True):
    settings = make_cfg(dm_allowlist=["uuid-alice"])
    settings.set("operator", "uuid-alice")
    if bot_running:
        settings.store.console_pump_beat()  # what a running bot's console pump writes
    cfg = settings.cfg
    cfg.db_path = ":memory:"
    return ConsoleApp(cfg, initial_tab=initial_tab, store=settings.store), settings


def status_text(app) -> str:
    """The chat status line in the composer's bottom border."""
    return str(app.chat_tab().query_one(Composer).border_subtitle)


def transcript_text(app) -> str:
    """The visible transcript, top to bottom, as plain text."""
    from sigbot.tui.messages import ItemView, Transcript

    views = app.chat_tab().query_one(Transcript).query_children(ItemView)
    return "\n".join(str(s.content) for v in views if v.display for s in v.query(Static) if s.display)


@pytest.mark.asyncio
async def test_settings_tab_browses_settings_and_masks_secrets():
    app, settings = console_app()
    settings.set("search_api_keys", ["never-visible"])
    async with app.run_test() as pilot:
        await pilot.pause()
        tab = app.settings_tab()
        assert "model" in tab.rows
        key = "search_api_keys"
        tab.show_detail(key)
        detail = str(tab.query_one("#detail", Static).content)
        assert "(hidden)" in detail
        assert "never-visible" not in detail


@pytest.mark.asyncio
async def test_settings_edit_and_reset_through_headless_app():
    app, settings = console_app()
    async with app.run_test() as pilot:
        tab = app.settings_tab()
        tab.open_editor("daily_cap")
        editor = tab.query_one("#line-editor")
        editor.value = "12"
        tab.save_editor()
        assert settings.get("daily_cap") == 12
        tab.reset_selected()
        assert "press r again" in str(tab.query_one("#settings-error", Static).content)
        # reset_selected uses the table cursor; select daily_cap first
        index = tab.rows.index("daily_cap")
        tab.query_one("#settings-table").move_cursor(row=index)
        tab.pending_reset = ""
        tab.reset_selected()
        assert "press r again" in str(tab.query_one("#settings-error", Static).content)
        tab.reset_selected()
        assert settings.get("daily_cap") == 200


@pytest.mark.asyncio
async def test_secret_entry_is_masked_and_never_rendered():
    app, settings = console_app()
    async with app.run_test() as pilot:
        tab = app.settings_tab()
        tab.open_editor("search_api_keys")
        tab.add_secret("typed-secret")
        assert settings.get("search_api_keys") == ["typed-secret"]
        assert "typed-secret" not in str(tab.query_one("#detail", Static).content)
        assert "typed-secret" not in str(tab.query_one("#settings-error", Static).content)


@pytest.mark.asyncio
async def test_chat_input_queues_console_inbox_and_health_is_honest():
    from sigbot.tui.messages import Transcript

    app, settings = console_app(initial_tab="chat")
    async with app.run_test() as pilot:
        chat = app.chat_tab()
        assert chat.chat_key == "uuid-alice"
        box = chat.query_one("#chat-input", Composer)
        box.text = "hello bot"
        chat.submitted(Composer.Submitted(box, "hello bot"))
        await pilot.pause()
        pending = settings.store.console_pending()
        assert len(pending) == 1 and pending[0]["text"] == "hello bot"
        rendered = transcript_text(app)
        assert "hello bot" in rendered and "queued" in rendered
        assert chat.query_one(Transcript).views()[f"q:{pending[0]['ts']}"].has_class("queued")
        settings.store.console_delete(pending[0]["ts"])
        settings.store.console_add("uuid-alice", None, "Alice", "hello bot")
        app.clock = lambda: time.time() * 1000 + 10_000  # ten seconds on: the line is still queued
        await chat.tick()
        assert "slow to pick up" in status_text(app)


@pytest.mark.asyncio
async def test_chat_refuses_to_queue_when_no_bot_reads_the_console_inbox(monkeypatch):
    """A bot without the console pump (stopped, or older than the console) never writes its heartbeat:
    typed text must not be queued for a reader that never comes."""
    app, settings = console_app(initial_tab="chat", bot_running=False)
    notes = []
    monkeypatch.setattr(app, "notify", lambda message, **kw: notes.append(message))
    async with app.run_test() as pilot:
        chat = app.chat_tab()
        assert "no bot is reading console messages" in status_text(app)
        box = chat.query_one("#chat-input", Composer)
        box.text = "hello bot"
        chat.submitted(Composer.Submitted(box, "hello bot"))
        assert settings.store.console_pending() == []
        assert box.text == "hello bot"  # the draft is kept for a retry
        assert notes and notes[-1].startswith("not sent")
        settings.store.console_pump_beat()  # the bot (re)starts
        chat.submitted(Composer.Submitted(box, "hello bot"))
        assert [row["text"] for row in settings.store.console_pending()] == ["hello bot"]
        assert box.text == ""


@pytest.mark.asyncio
async def test_a_queued_row_too_old_for_the_pump_is_marked_not_sent():
    from sigbot.console import CONSOLE_MAX_AGE

    app, settings = console_app(initial_tab="chat")
    old = int(time.time() * 1000) - (CONSOLE_MAX_AGE + 60) * 1000
    settings.store.console_add("uuid-alice", None, "Alice", "left over", ts=old)
    async with app.run_test() as pilot:
        chat = app.chat_tab()
        await chat.tick()
        rendered = transcript_text(app)
        assert "left over" in rendered and "not sent: too old" in rendered


@pytest.mark.asyncio
async def test_chat_renders_operator_and_bot_history_and_traces():
    app, settings = console_app(initial_tab="chat")
    store = settings.store
    store.add_message(ts=1000, chat="uuid-alice", sender="uuid-alice", sender_name="Alice", text="question")
    store.add_message(ts=1001, chat="uuid-alice", sender="uuid-bot", sender_name="sigbot", text="answer", is_bot=True)
    store.trace_add("uuid-alice", 1000, "turn", {
        "models": [["test/model", 0.2]], "tools": ["memory_write"], "draft": "draft text",
        "persona_rewritten": True, "usage": [{"prompt_tokens": 1, "completion_tokens": 2}], "outcome": "ok",
        "reply_ts": 1001,
    })
    store.trace_add("uuid-alice", 1000, "send_failure", {"message": "Signal refused it"})
    async with app.run_test() as pilot:
        chat = app.chat_tab()
        await chat.tick()
        await pilot.pause()
        rendered = transcript_text(app)
        assert "question" in rendered and "answer" in rendered
        assert "Signal refused it" in rendered
        assert "test/model  0.2s" in rendered
        assert "memory_write" in rendered
        assert "draft text" not in rendered  # compact hides the pre-persona draft
        assert "0.2s · 1 in · 2 out · persona rewrote it" in rendered
        assert chat.trace_mode == "compact"

        app.action_toggle_traces()  # compact → full
        await pilot.pause()
        assert chat.trace_mode == "full"
        assert "draft text" in transcript_text(app)

        app.action_toggle_traces()  # full → hidden
        await pilot.pause()
        rendered = transcript_text(app)
        assert "draft text" not in rendered
        assert "memory_write" not in rendered
        assert "Signal refused it" in rendered  # failures stay visible even when turn details are hidden

        app.action_toggle_traces()  # hidden → compact again
        await pilot.pause()
        assert "memory_write" in transcript_text(app)


@pytest.mark.asyncio
async def test_queued_console_message_becomes_history_without_duplicating():
    from sigbot.tui.messages import Transcript

    app, settings = console_app(initial_tab="chat")
    ts = settings.store.console_add("uuid-alice", None, "Alice", "hello bot")
    async with app.run_test() as pilot:
        chat = app.chat_tab()
        await chat.tick()
        rendered = transcript_text(app)
        assert rendered.count("hello bot") == 1
        assert "queued" in rendered
        settings.store.console_delete(ts)
        settings.store.add_message(ts=ts, chat="uuid-alice", sender="uuid-alice", sender_name="Alice",
                                   text="hello bot")
        await chat.tick()
        rendered = transcript_text(app)
        assert rendered.count("hello bot") == 1
        assert "queued" not in rendered
        views = chat.query_one(Transcript).views()
        assert f"u:{ts}" in views and f"q:{ts}" not in views


@pytest.mark.asyncio
async def test_chat_history_with_brackets_is_plain_text_not_markup():
    app, settings = console_app(initial_tab="chat")
    text = '[/abc+=, /def+=] — groups the bot serves, by internal id'
    settings.store.add_message(ts=1000, chat="uuid-alice", sender="uuid-bot", sender_name="sigbot",
                               text=text, is_bot=True)
    async with app.run_test() as pilot:
        await pilot.pause()
        assert text in transcript_text(app)


@pytest.mark.asyncio
async def test_missing_database_is_not_created_until_explicit_action(tmp_path):
    settings = make_cfg()
    cfg = settings.cfg
    cfg.db_path = str(tmp_path / "sigbot.db")
    app = ConsoleApp(cfg, store=None)
    # Constructor must not construct Store for a missing file.
    assert not os.path.exists(cfg.db_path)
    async with app.run_test() as pilot:
        assert not os.path.exists(cfg.db_path)
        app.create_database()
        app.settings_tab().refresh_state()
        assert os.path.exists(cfg.db_path)
        assert "model" in app.settings_tab().rows


@pytest.mark.asyncio
async def test_logging_handler_is_single_and_restored():
    root = logging.getLogger()
    before = list(root.handlers)
    app, settings = console_app()
    async with app.run_test() as pilot:
        assert len(root.handlers) == 1
        assert not isinstance(root.handlers[0], logging.StreamHandler)
    assert list(root.handlers) == before


def test_main_and_cli_imports_do_not_import_textual():
    import subprocess
    import sys

    code = "import sys, sigbot.main, sigbot.cli; assert 'textual' not in sys.modules"
    subprocess.run([sys.executable, "-c", code], check=True)


@pytest.mark.asyncio
async def test_second_settings_instance_sees_first_write_without_reload():
    from sigbot.settings import Settings

    app, settings = console_app()
    second = Settings(settings.store, settings.cfg)
    async with app.run_test() as pilot:
        tab = app.settings_tab()
        tab.open_editor("daily_cap")
        tab.query_one("#line-editor").value = "31"
        tab.save_editor()
        assert second.get("daily_cap") == 31


@pytest.mark.asyncio
async def test_line_editor_failure_stays_open_and_enter_saves():
    app, settings = console_app()
    async with app.run_test() as pilot:
        tab = app.settings_tab()
        tab.open_editor("daily_cap")
        line = tab.query_one("#line-editor", Input)
        line.value = "not-a-number"
        tab.save_editor()
        assert settings.get("daily_cap") == 200
        assert line.display and tab.editing == "daily_cap"
        line.value = "33"
        line.focus()
        await pilot.press("enter")
        await pilot.pause()
        assert settings.get("daily_cap") == 33
        assert not line.display


@pytest.mark.asyncio
async def test_secret_headless_append_remove_and_ctrl_s_never_exposes_values():
    app, settings = console_app()
    async with app.run_test() as pilot:
        tab = app.settings_tab()
        tab.open_editor("search_api_keys")
        secret = tab.query_one("#secret-input", Input)
        secret.focus()
        await pilot.press(*"typed-secret")
        await pilot.pause()
        assert secret.value == "typed-secret"
        await pilot.press("ctrl+s")
        await pilot.pause()
        assert secret.value == "typed-secret"  # Ctrl+S is not a secret-write path
        await pilot.press("enter")
        await pilot.pause()
        assert settings.get("search_api_keys") == ["typed-secret"]
        assert secret.value == "" and secret.display
        await pilot.press(*"second-secret")
        assert secret.value == "second-secret"
        await pilot.press("enter")
        await pilot.pause()
        assert settings.get("search_api_keys") == ["typed-secret", "second-secret"]
        tab.open_secret_position()
        position = tab.query_one("#secret-position", Input)
        position.focus()
        await pilot.press("1")
        assert position.value == "1"
        await pilot.press("enter")
        await pilot.pause()
        assert settings.get("search_api_keys") == ["second-secret"]
        visible = str(tab.query_one("#detail", Static).content) + str(tab.query_one("#settings-error", Static).content)
        visible += "\n".join(app.log_lines)
        assert "typed-secret" not in visible and "second-secret" not in visible


@pytest.mark.asyncio
async def test_chat_identity_pairing_and_model_pick_update_while_open():
    settings = make_cfg(dm_allowlist=["+15555550111"])
    settings.set("operator", "+15555550111")
    settings.set("models", ["picked/special"])
    settings.store.console_pump_beat()
    cfg = settings.cfg
    cfg.db_path = ":memory:"
    app = ConsoleApp(cfg, initial_tab="chat", store=settings.store)
    async with app.run_test() as pilot:
        chat = app.chat_tab()
        assert chat.chat_key == "+15555550111"
        assert chat.number == "+15555550111" and chat.uuid is None
        box = chat.query_one("#chat-input", Composer)
        box.text = "unsent draft"
        settings.store.learn_identity("uuid-alice", "+15555550111")
        await chat.tick()
        assert chat.chat_key == "uuid-alice" and chat.uuid == "uuid-alice"
        assert box.text == ""  # a switch never carries a draft into another thread
        assert "special" not in status_text(app)
        settings.store.set_chat_model("uuid-alice", "chat", "picked/special")
        await chat.tick()
        assert "· special ·" in status_text(app)


@pytest.mark.asyncio
async def test_stale_draft_is_not_queued_after_identity_switches_at_enter():
    app, settings = console_app(initial_tab="chat")
    async with app.run_test() as pilot:
        chat = app.chat_tab()
        assert chat.chat_key == "uuid-alice"
        box = chat.query_one("#chat-input", Composer)
        box.text = "draft for alice"
        event = Composer.Submitted(box, "draft for alice")
        settings.set("dm_allowlist", ["uuid-bob"])
        settings.set("operator", "uuid-bob")
        chat.submitted(event)
        assert settings.store.console_pending() == []
        assert chat.chat_key == "uuid-bob"
        assert box.text == ""


@pytest.mark.asyncio
async def test_exact_trace_links_do_not_follow_unrelated_interleaved_replies():
    """App-level wiring only; tests/test_transcript.py checks the linking rules in detail."""
    app, settings = console_app(initial_tab="chat")
    store = settings.store
    store.add_message(ts=1000, chat="uuid-alice", sender="uuid-alice", sender_name="Alice", text="question")
    store.add_message(ts=1001, chat="uuid-alice", sender="uuid-bot", sender_name="sigbot", text="unrelated command answer", is_bot=True)
    store.add_message(ts=1002, chat="uuid-alice", sender="uuid-bot", sender_name="sigbot", text="actual answer", is_bot=True)
    store.trace_add("uuid-alice", 1000, "turn", {
        "models": [["test/model", 0.2]],
        "tool_details": [{"name": "memory_write", "arguments": '{"fact": "invented"}', "result": "saved", "seconds": 0.25}],
        "draft": "draft text", "reasoning": "invented reasoning", "usage": [], "outcome": "ok", "reply_ts": 1002,
    })
    store.trace_add("uuid-alice", 1000, "cap_drop", {"message": "daily cap reached"})
    async with app.run_test() as pilot:
        await pilot.pause()
        rendered = transcript_text(app)
        prompt, cap = rendered.index("question"), rendered.index("daily cap reached")
        unrelated, work, actual = (rendered.index(t) for t in ("unrelated command answer", "memory_write", "actual answer"))
        assert prompt < cap < unrelated < work < actual  # work precedes its own answer, notes stay with the prompt


@pytest.mark.asyncio
async def test_unmatched_turn_trace_renders_under_its_prompt_not_a_later_reply():
    app, settings = console_app(initial_tab="chat")
    store = settings.store
    store.add_message(ts=1000, chat="uuid-alice", sender="uuid-alice", sender_name="Alice", text="question")
    store.add_message(ts=1001, chat="uuid-alice", sender="uuid-bot", sender_name="sigbot", text="unrelated answer", is_bot=True)
    store.trace_add("uuid-alice", 1000, "turn", {"draft": "unmatched draft", "outcome": "no_text"})
    async with app.run_test() as pilot:
        await pilot.pause()
        rendered = transcript_text(app)
        assert rendered.index("question") < rendered.index("unmatched draft") < rendered.index("unrelated answer")


def test_console_keybindings_and_banner_wrapping_contract():
    keys = {binding.key: binding for binding in ConsoleApp.BINDINGS}
    assert "ctrl+t,t" in keys and "ctrl+l,l" in keys
    assert keys["ctrl+c"].priority is True


@pytest.mark.asyncio
async def test_layout_regions_keep_flexible_height():
    app, settings = console_app(initial_tab="chat")
    async with app.run_test(size=(80, 24)) as pilot:
        assert str(app.query_one("#conversation-scroll").styles.height) == "1fr"
        assert str(app.query_one("#settings-main").styles.height) == "1fr"


@pytest.mark.asyncio
async def test_chat_submit_sqlite_busy_keeps_draft_and_retry_queues_once(tmp_path, monkeypatch):
    import sqlite3

    from sigbot.store import Store

    path = tmp_path / "sigbot.db"
    store = Store(path)
    store.db.execute("PRAGMA busy_timeout=0")
    seed = make_cfg()
    cfg = seed.cfg
    cfg.db_path = str(path)
    store.console_pump_beat()
    app = ConsoleApp(cfg, initial_tab="chat", store=store)
    notes = []
    monkeypatch.setattr(app, "notify", lambda message, **kw: notes.append(message))
    blocker = sqlite3.connect(path)
    blocker.execute("PRAGMA busy_timeout=0")
    try:
        async with app.run_test() as pilot:
            app.settings_obj.set("dm_allowlist", ["uuid-alice"])
            app.settings_obj.set("operator", "uuid-alice")
            chat = app.chat_tab()
            await chat.tick()
            box = chat.query_one("#chat-input", Composer)
            box.text = "busy draft"
            event = Composer.Submitted(box, "busy draft")
            blocker.execute("BEGIN IMMEDIATE")
            chat.submitted(event)
            assert box.text == "busy draft"
            assert store.console_pending() == []
            assert notes and "message not sent" in notes[-1]
            blocker.rollback()
            chat.submitted(event)
            assert [row["text"] for row in store.console_pending()] == ["busy draft"]
            assert box.text == ""
    finally:
        if blocker.in_transaction:
            blocker.rollback()
        blocker.close()
        store.db.close()


def focused_id(app):
    return app.focused.id if app.focused is not None else None


def offered(app):
    """The app's own actions that the footer offers right now."""
    out = set()
    for binding in ConsoleApp.BINDINGS:
        _, name, parameters = actions.parse(binding.action)
        if binding.show and app.check_action(name, parameters):
            out.add(name)
    return out


@pytest.mark.asyncio
async def test_keyboard_starts_on_the_settings_list_and_on_the_message_box():
    app, _ = console_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        assert focused_id(app) == "settings-table"
        await pilot.press("down", "down")
        assert app.settings_tab().selected_key() == app.settings_tab().rows[2]
    app, settings = console_app(initial_tab="chat")
    async with app.run_test() as pilot:
        await pilot.pause()
        assert focused_id(app) == "chat-input"
        await pilot.press(*"hello", "enter")
        await pilot.pause()
        assert [row["text"] for row in settings.store.console_pending()] == ["hello"]
        assert app.logs_visible is False


@pytest.mark.asyncio
async def test_tab_keys_switch_tabs_and_carry_the_keyboard_along():
    app, _ = console_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("f4")
        await pilot.pause()
        assert app.active_tab() == "chat" and focused_id(app) == "chat-input"
        await pilot.press("3", "2")  # typed into the message box, not taken as tab keys
        assert app.active_tab() == "chat" and app.query_one("#chat-input", Composer).text == "32"
        await pilot.press("f3")
        await pilot.pause()
        assert app.active_tab() == "settings" and focused_id(app) == "settings-table"
        await pilot.press("3")
        await pilot.pause()
        assert app.active_tab() == "chat"
        await pilot.press("f3")
        await pilot.pause()
        app.settings_tab().open_editor("daily_cap")
        await pilot.press("f4")
        await pilot.pause()
        await pilot.press("f3")
        await pilot.pause()
        assert focused_id(app) == "line-editor"  # an open editor keeps the keyboard on return


@pytest.mark.asyncio
async def test_filter_and_editor_keys_lead_back_to_the_settings_list():
    app, settings = console_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        tab = app.settings_tab()
        box = tab.query_one("#filter", Input)
        await pilot.press("slash")
        assert focused_id(app) == "filter" and box.value == ""
        await pilot.press(*"daily_cap")
        await pilot.pause()
        assert "daily_cap" in tab.rows and "model" not in tab.rows
        await pilot.press("down")
        assert focused_id(app) == "settings-table"
        box.focus()
        await pilot.press("enter")
        assert focused_id(app) == "settings-table"
        tab.query_one("#settings-table").move_cursor(row=tab.rows.index("daily_cap"))
        await pilot.press("enter")
        assert tab.editing == "daily_cap" and focused_id(app) == "line-editor"
        await pilot.press("escape")
        assert tab.editing == "" and focused_id(app) == "settings-table"
        assert tab.selected_key() == "daily_cap" and box.value == "daily_cap"
        await pilot.press("enter")
        tab.query_one("#line-editor", Input).value = "12"
        await pilot.press("enter")
        await pilot.pause()
        assert settings.get("daily_cap") == 12
        assert focused_id(app) == "settings-table" and tab.selected_key() == "daily_cap"
        await pilot.press("escape")
        await pilot.pause()
        assert box.value == "" and "model" in tab.rows
        assert focused_id(app) == "settings-table" and tab.selected_key() == "daily_cap"


@pytest.mark.asyncio
async def test_filter_without_a_match_says_so_and_keeps_the_keyboard_in_the_filter():
    app, _ = console_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        tab = app.settings_tab()
        await pilot.press("slash", *"zzzz")
        await pilot.pause()
        assert tab.rows == []
        assert "No setting matches" in str(tab.query_one("#detail", Static).content)
        await pilot.press("down", "enter")
        assert focused_id(app) == "filter"
        await pilot.press("escape")
        await pilot.pause()
        assert tab.rows and focused_id(app) == "settings-table"


@pytest.mark.asyncio
async def test_footer_offers_only_the_keys_that_apply():
    app, settings = console_app()
    settings.set("search_api_keys", ["never-visible"])
    always = {"toggle_logs", "help", "copy_or_quit"}
    async with app.run_test() as pilot:
        await pilot.pause()
        tab = app.settings_tab()
        assert offered(app) == always | {"show_tab", "focus_filter", "edit", "reset"}
        assert not app.check_action("show_tab", ("settings",)) and app.check_action("show_tab", ("chat",))
        tab.query_one("#settings-table").move_cursor(row=tab.rows.index("search_api_keys"))
        await pilot.pause()
        assert {"remove_secret", "clear_secret"} <= offered(app)
        tab.query_one("#settings-table").move_cursor(row=tab.rows.index("daily_cap"))
        await pilot.press("enter")
        assert offered(app) == always | {"show_tab", "save", "cancel"}
        await pilot.press("escape", "slash")
        assert offered(app) == always | {"show_tab", "cancel"}
        await pilot.press("escape", "f4")
        await pilot.pause()
        assert offered(app) == always | {"show_tab", "toggle_traces", "expand_last"}
        assert app.check_action("show_tab", ("settings",)) and not app.check_action("show_tab", ("chat",))


@pytest.mark.asyncio
async def test_key_list_opens_over_either_tab_and_holds_the_other_keys():
    app, _ = console_app()
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        await pilot.press("question_mark")
        await pilot.pause()
        assert type(app.screen).__name__ == "HelpScreen"
        box = app.screen.query_one("#help-box")
        assert box.region.height <= 24 and box.max_scroll_y == 0  # the whole list fits a small terminal
        await pilot.press("e", "f4", "l")
        await pilot.pause()
        assert app.active_tab() == "settings" and app.settings_tab().editing == "" and not app.logs_visible
        app.write_log("a line logged while the key list is open")
        await pilot.press("escape")
        await pilot.pause()
        assert type(app.screen).__name__ != "HelpScreen" and focused_id(app) == "settings-table"
        await pilot.press("f4")
        await pilot.pause()
        await pilot.press("f1")
        await pilot.pause()
        assert type(app.screen).__name__ == "HelpScreen"
        await pilot.press("f1")
        await pilot.pause()
        assert type(app.screen).__name__ != "HelpScreen" and focused_id(app) == "chat-input"


@pytest.mark.asyncio
async def test_log_panel_opens_inside_the_screen_on_both_tabs():
    for tab in ("settings", "chat"):
        app, _ = console_app(initial_tab=tab)
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            panel = app.query_one("#log-panel")
            assert panel.display is False
            await pilot.press("ctrl+l")
            await pilot.pause()
            assert panel.display is True
            assert panel.region.height == 8 and panel.region.bottom <= 24 - 1  # above the footer
            await pilot.press("ctrl+l")
            await pilot.pause()
            assert panel.display is False


@pytest.mark.asyncio
async def test_missing_database_puts_the_keyboard_on_the_create_button(tmp_path):
    settings = make_cfg()
    cfg = settings.cfg
    cfg.db_path = str(tmp_path / "sigbot.db")
    app = ConsoleApp(cfg, store=None)
    async with app.run_test() as pilot:
        await pilot.pause()
        assert focused_id(app) == "create-db"
        assert offered(app) == {"show_tab", "toggle_logs", "help", "copy_or_quit"}
        await pilot.press("f4")
        await pilot.pause()
        assert app.focused is None  # nothing to type into until a database exists
        await pilot.press("f3")
        await pilot.pause()
        assert focused_id(app) == "create-db" and not os.path.exists(cfg.db_path)
        await pilot.press("enter")
        await pilot.pause()
        assert os.path.exists(cfg.db_path)
        assert focused_id(app) == "settings-table" and "model" in app.settings_tab().rows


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
        assert "no bot is reading" not in status_text(app)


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


@pytest.mark.asyncio
async def test_up_in_the_message_box_recalls_what_you_sent_from_the_dm_itself():
    """History is read from the stored DM, so it survives a console restart."""
    app, settings = console_app(initial_tab="chat")
    settings.store.add_message(ts=1000, chat="uuid-alice", sender="uuid-alice", sender_name="Alice", text="earlier")
    settings.store.add_message(ts=1001, chat="uuid-alice", sender="uuid-bot", sender_name="sigbot", text="reply",
                               is_bot=True)
    async with app.run_test() as pilot:
        await pilot.pause()
        box = app.chat_tab().query_one(Composer)
        box.focus()
        await pilot.press("up")
        assert box.text == "earlier"


def test_status_line_says_whether_a_bot_reads_which_model_and_how_traces_show():
    from sigbot.tui.chat import status_line

    assert status_line(alive=True, slow=False, model="nim/x/model-a", mode="compact", new_below=False).plain \
        == "● bot reading · model-a · traces compact"
    assert status_line(alive=True, slow=False, model="m", mode="full", new_below=True).plain.endswith("↓ new below")
    assert status_line(alive=True, slow=True, model="m", mode="compact", new_below=False).plain.startswith(
        "● bot is slow to pick up")
    assert status_line(alive=False, slow=False, model="m", mode="compact", new_below=False).plain \
        == "○ no bot is reading console messages · sending is paused"


@pytest.mark.asyncio
async def test_the_dm_warning_lives_in_the_placeholder_and_refusals_are_toasts(monkeypatch):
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


@pytest.mark.asyncio
async def test_the_chat_tab_offers_the_bots_commands_as_you_type_a_slash():
    from sigbot.tui.composer import CommandMenu

    app, _ = console_app(initial_tab="chat")
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("/", "u")
        await pilot.pause()
        menu = app.chat_tab().query_one(CommandMenu)
        assert menu.display and menu.chosen() in ("/usage", "/unlink")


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
        await pilot.press("ctrl+o")
        await pilot.pause()
        assert not works[-1].expanded


@pytest.mark.asyncio
async def test_ctrl_c_clears_the_box_first_and_quits_only_when_pressed_twice(monkeypatch):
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


@pytest.mark.asyncio
async def test_ctrl_c_copies_a_selection_in_the_message_box_and_keeps_the_text(monkeypatch):
    app, _ = console_app(initial_tab="chat")
    copied = []
    monkeypatch.setattr(app, "copy_to_clipboard", copied.append)
    async with app.run_test() as pilot:
        box = app.chat_tab().query_one(Composer)
        box.text = "keep this"
        box.select_all()
        await pilot.press("ctrl+c")
        assert copied == ["keep this"] and box.text == "keep this" and app.is_running


def test_ctrl_c_stays_a_priority_binding():
    keys = {binding.key: binding for binding in ConsoleApp.BINDINGS}
    assert keys["ctrl+c"].priority is True and keys["ctrl+c"].action == "copy_or_quit"


@pytest.mark.asyncio
async def test_the_palette_offers_console_commands():
    from sigbot.tui.palette import ACTIONS, ConsoleCommands

    assert ConsoleCommands in ConsoleApp.COMMANDS
    names = [name for name, _, _ in ACTIONS]
    assert {"Go to Chat", "Cycle traces", "Expand latest trace", "Copy last reply"} <= set(names)
    app, _ = console_app()
    async with app.run_test():
        for _, action, _ in ACTIONS:  # every entry names an action the app really has
            name = action.split("(")[0]
            assert callable(getattr(app, f"action_{name}", None)), name


@pytest.mark.asyncio
@pytest.mark.parametrize("size", [(116, 28), (80, 24)])
async def test_settings_names_each_group_once_without_emoji_and_fits_its_width(size):
    from textual.widgets import DataTable

    app, _ = console_app()
    async with app.run_test(size=size) as pilot:
        await pilot.pause()
        table = app.settings_tab().query_one("#settings-table", DataTable)
        keys = [str(table.get_row_at(i)[0]) for i in range(table.row_count)]
        # A group's name sits on the line above its first setting, so the list reads as sections.
        headings = [cell.split("\n")[0] for cell in keys if "\n" in cell]
        assert len(headings) > 1 and headings == list(dict.fromkeys(headings))
        assert all(h[0].isalpha() for h in headings)        # no leading emoji
        # Every column, values included, fits: nothing is cut off at the edge or needs a sideways scroll.
        assert table.virtual_size.width <= table.scrollable_content_region.width
        assert not table.show_horizontal_scrollbar


@pytest.mark.asyncio
async def test_settings_values_refit_when_the_terminal_narrows():
    from textual.widgets import DataTable

    app, _ = console_app()
    async with app.run_test(size=(116, 28)) as pilot:
        await pilot.pause()
        tab = app.settings_tab()
        tab.query_one("#settings-table", DataTable).move_cursor(row=tab.rows.index("daily_cap"))
        await pilot.resize_terminal(80, 24)
        await pilot.pause()
        await pilot.pause()
        table = tab.query_one("#settings-table", DataTable)
        assert table.virtual_size.width <= table.scrollable_content_region.width
        assert tab.selected_key() == "daily_cap"


@pytest.mark.asyncio
async def test_settings_detail_says_changed_or_default_in_words():
    app, settings = console_app()
    settings.set("daily_cap", 7)
    async with app.run_test():
        tab = app.settings_tab()
        tab.show_detail("daily_cap")
        detail = str(tab.query_one("#detail", Static).content)
        assert "changed from the default" in detail and "Default: no" not in detail
        tab.show_detail("think_hard")
        assert "\ndefault\n" in str(tab.query_one("#detail", Static).content)
