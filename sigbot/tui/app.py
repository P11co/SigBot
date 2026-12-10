"""The terminal operator console application."""
from __future__ import annotations

import os
import time
from collections.abc import Callable

import httpx
from textual import on
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.css.query import NoMatches
from textual.widgets import Footer, Input, RichLog, TabbedContent, TabPane, TextArea

from sigbot.console import database_exists
from sigbot.onboarding import adopt_saved, needs_setup
from sigbot.settings import DEFINITIONS, Settings
from sigbot.signal_account import Bridge
from sigbot.store import Store
from sigbot.tui.chat import ChatTab
from sigbot.tui.help import HelpScreen
from sigbot.tui.setup import SetupTab
from sigbot.tui.logging_panel import install_console_logging
from sigbot.tui.palette import ConsoleCommands
from sigbot.tui.settings import SettingsTab
from sigbot.tui.style import APP_CSS, THEMES


class ConsoleApp(App):
    """First-run setup, settings, and the real operator DM. Constructing it never creates a database."""

    TITLE = "sigbot console"
    # Focus is placed by focus_active, on the widget the open tab is used through.
    AUTO_FOCUS = None
    CSS = APP_CSS
    COMMANDS = App.COMMANDS | {ConsoleCommands}
    # Footer order. Letter keys reach the app only while no text field has focus, so every action
    # that must work during typing also has a function or control key.
    BINDINGS = [
        Binding("f2,1", "show_tab('setup')", "setup", key_display="f2"),
        Binding("f3,2", "show_tab('settings')", "settings", key_display="f3"),
        Binding("f4,3", "show_tab('chat')", "chat", key_display="f4"),
        Binding("slash", "focus_filter", "filter"),
        Binding("e", "edit", "edit"),
        Binding("r", "reset", "reset"),
        Binding("x", "remove_secret", "remove secret"),
        Binding("c", "clear_secret", "clear secrets"),
        Binding("ctrl+s", "save", "save"),
        Binding("escape", "cancel", "cancel"),
        Binding("ctrl+t,t", "toggle_traces", "traces"),
        Binding("ctrl+o", "expand_last", "expand"),
        Binding("ctrl+l,l", "toggle_logs", "logs"),
        Binding("question_mark,f1", "help", "keys", key_display="?"),
        Binding("ctrl+c", "copy_or_quit", "quit", priority=True),
        Binding("q", "quit", "quit", show=False),
    ]
    # The actions check_action decides; anything else (Textual's own) is left alone.
    CONTEXT_ACTIONS = frozenset({
        "show_tab", "focus_filter", "edit", "reset", "remove_secret", "clear_secret", "save", "cancel",
        "toggle_traces", "expand_last", "toggle_logs", "help",
    })

    # A second Ctrl+C within this many milliseconds quits.
    QUIT_WINDOW_MS = 2000

    def __init__(self, cfg, initial_tab: str = "settings", store: Store | None = None, bridge=None,
                 model_catalogue_loader=None, clock: Callable[[], float] | None = None):
        super().__init__(ansi_color=True)  # the terminal's own palette, on a 16-colour SSH or a truecolor desktop
        wanted = os.environ.get("SIGBOT_CONSOLE_THEME", THEMES[0])
        self.theme = wanted if wanted in THEMES else THEMES[0]
        self.clock = clock or (lambda: time.time() * 1000)  # ms; tests and snapshots pin it
        self._quit_armed_at: float | None = None
        self.cfg = cfg
        self.initial_tab = initial_tab
        self._bridge = bridge
        self.model_catalogue_loader = model_catalogue_loader
        self.store_obj: Store | None = None
        self.settings_obj: Settings | None = None
        self.db_ready = database_exists(cfg)
        self.logs_visible = False
        self.log_lines: list[str] = []
        self._restore_logging = None
        if store is not None:
            self.store_obj = store
            self.settings_obj = Settings(store, self.cfg)
        elif self.db_ready:
            self.open_database()

    def open_database(self) -> None:
        self.store_obj = Store(self.cfg.db_path)
        adopt_saved(self.cfg, self.store_obj)
        self.settings_obj = Settings(self.store_obj, self.cfg)
        self.db_ready = True

    def create_database(self) -> None:
        """Create and seed the database, and let every mounted tab see it."""
        self.open_database()
        for tab in (SettingsTab, ChatTab):
            try:
                self.base.query_one(tab).refresh_state()
            except (IndexError, NoMatches):  # not running yet, or the tab is not mounted
                pass

    def refresh_chat(self) -> None:
        self.chat_tab().refresh_state()

    @property
    def bridge(self) -> Bridge | None:
        """The Signal bridge for setup's account steps; None when no bridge address is configured."""
        if self._bridge is None and "signal_api_url" not in self.cfg.missing:
            self._bridge = Bridge(httpx.AsyncClient(base_url=self.cfg.signal_api_url, timeout=15))
        return self._bridge

    def compose(self) -> ComposeResult:
        with TabbedContent(initial=self.initial_tab):
            with TabPane("Setup", id="setup"):
                yield SetupTab(self)
            with TabPane("Settings", id="settings"):
                yield SettingsTab(self)
            with TabPane("Chat", id="chat"):
                yield ChatTab(self)
        yield RichLog(id="log-panel", wrap=True)
        yield Footer(show_command_palette=False)

    def on_mount(self) -> None:
        self._restore_logging = install_console_logging(self.write_log)
        self.call_after_refresh(self.focus_active)

    async def on_unmount(self) -> None:
        if self._restore_logging is not None:
            self._restore_logging()
            self._restore_logging = None
        if isinstance(self._bridge, Bridge):
            await self._bridge.http.aclose()

    def write_log(self, line: str) -> None:
        self.log_lines.append(line)
        del self.log_lines[:-200]
        if self.logs_visible:
            self.base.query_one("#log-panel", RichLog).write(line)

    @property
    def base(self):
        """The screen holding the tabs, whatever is shown over it."""
        return self.screen_stack[0]

    def settings_tab(self) -> SettingsTab:
        return self.base.query_one(SettingsTab)

    def chat_tab(self) -> ChatTab:
        return self.base.query_one(ChatTab)

    def setup_tab(self) -> SetupTab:
        return self.base.query_one(SetupTab)

    def active_tab(self) -> str:
        return self.base.query_one(TabbedContent).active

    def settings_active(self) -> bool:
        return self.active_tab() == "settings"

    def focus_active(self) -> None:
        """Put the keyboard where the open tab is used: the settings list, or the message box."""
        if len(self.screen_stack) > 1:
            return
        try:
            tab = {"setup": self.setup_tab, "settings": self.settings_tab, "chat": self.chat_tab}[self.active_tab()]
            tab().focus_default()
        except NoMatches:  # the tabs are not mounted yet; on_mount calls again once they are
            return
        self.refresh_bindings()

    @on(TabbedContent.TabActivated)
    def tab_activated(self) -> None:
        if self.active_tab() == "setup":
            self.setup_tab().refresh_steps()  # settings may have changed in another tab
        self.focus_active()

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        """Offer each key only where it does something, so the footer lists what works right now."""
        if action not in self.CONTEXT_ACTIONS:
            return True
        try:
            return self.action_applies(action, parameters)
        except NoMatches:
            return True

    def action_applies(self, action: str, parameters: tuple[object, ...]) -> bool:
        if action in ("toggle_logs", "help"):
            return True
        active = self.active_tab()
        if action == "show_tab":
            return parameters[0] != active
        if action in ("toggle_traces", "expand_last"):
            return active == "chat"
        if active != "settings":
            return False
        tab = self.settings_tab()
        if action == "save":
            return bool(tab.editing) and not tab.secret_mode
        if action == "cancel":
            return tab.can_cancel()
        if not self.db_ready or isinstance(self.focused, (Input, TextArea)):
            return False
        if action == "focus_filter":
            return True
        key = tab.selected_key()
        if action in ("remove_secret", "clear_secret"):
            return bool(key) and DEFINITIONS[key].secret
        return bool(key)

    def action_show_tab(self, tab: str) -> None:
        self.base.query_one(TabbedContent).active = tab

    def action_help(self) -> None:
        self.push_screen(HelpScreen())

    def action_focus_filter(self) -> None:
        if self.settings_active() and self.db_ready:
            self.base.query_one("#filter").focus()

    def action_edit(self) -> None:
        if self.settings_active():
            self.settings_tab().open_editor()

    def action_save(self) -> None:
        if self.settings_active():
            self.settings_tab().save_editor()

    def action_cancel(self) -> None:
        if self.settings_active():
            self.settings_tab().cancel()

    def action_reset(self) -> None:
        if self.settings_active():
            self.settings_tab().reset_selected()

    def action_remove_secret(self) -> None:
        if self.settings_active():
            self.settings_tab().open_secret_position()

    def action_clear_secret(self) -> None:
        if self.settings_active():
            self.settings_tab().clear_secret()

    def action_toggle_traces(self) -> None:
        chat = self.chat_tab()
        modes = ("compact", "full", "hidden")
        chat.trace_mode = modes[(modes.index(chat.trace_mode) + 1) % len(modes)]
        chat.call_later(chat.tick)

    def action_copy_or_quit(self) -> None:
        """Copy a selection; else clear a typed message; else quit on a second press within 2s.
        Copying uses OSC 52, which iTerm2, Ghostty, kitty and WezTerm honour and Terminal.app ignores."""
        focused = self.focused
        selected = self.screen.get_selected_text() or (
            focused.selected_text if isinstance(focused, TextArea) else "")
        if selected:
            self.copy_to_clipboard(selected)
            self.screen.clear_selection()
            self.notify("copied", timeout=2)
            return
        if isinstance(focused, TextArea) and focused.text and not focused.read_only:
            focused.clear()
            return
        now = self.clock()
        if self._quit_armed_at is not None and now - self._quit_armed_at <= self.QUIT_WINDOW_MS:
            self.exit()
            return
        self._quit_armed_at = now
        self.notify("press Ctrl+C again to quit", timeout=2)

    def action_copy_last_reply(self) -> None:
        """The bot's newest message in the operator DM, to the clipboard."""
        chat = self.chat_tab()
        rows = self.store_obj.recent(chat.chat_key, 50) if self.store_obj and chat.chat_key else []
        reply = next((row["text"] for row in reversed(rows) if row["is_bot"]), "")
        if reply:
            self.copy_to_clipboard(reply)
            self.notify("copied the last reply", timeout=2)
        else:
            self.notify("no reply to copy yet", timeout=2)

    def action_expand_last(self) -> None:
        self.chat_tab().expand_last()

    def action_toggle_logs(self) -> None:
        self.logs_visible = not self.logs_visible
        panel = self.base.query_one("#log-panel", RichLog)
        panel.display = self.logs_visible
        if self.logs_visible:
            panel.clear()
            for line in self.log_lines:
                panel.write(line)


def run_console(cfg, initial_tab: str = "settings") -> None:
    """Run the terminal console without touching the bot's file/stream logging setup. An install
    that is not set up yet opens on the Setup tab, whichever tab was asked for."""
    app = ConsoleApp(cfg, initial_tab=initial_tab)
    if needs_setup(cfg, app.settings_obj):
        app.initial_tab = "setup"
    app.run()
