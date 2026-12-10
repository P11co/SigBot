"""The linked operator-DM chat tab."""
from __future__ import annotations

import sqlite3
from zoneinfo import ZoneInfo

from textual import on
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.content import Content
from textual.widgets import Static

from sigbot.console import ConsoleError, database_busy, pump_alive, resolve_identity, resolve_sender
from sigbot.model_choice import chat_models
from sigbot.tui.composer import CommandMenu, Composer
from sigbot.tui.messages import ItemView, Transcript
from sigbot.tui.transcript import build_items

BANNER = (
    "Your real DM with the bot. Messages and memory here are permanent, and replies also go to "
    "your phone. Text only — no photos, voice notes or attachments."
)
PHONE_HINT = (
    "phone-first hint: send the bot one ordinary DM from your phone; after that pairing is learned, "
    "console messages join the same UUID-keyed thread."
)
# The running bot never wrote the console pump's heartbeat, or stopped writing it.
NO_BOT = ("no running bot is reading console messages: the bot is stopped, still starting, or a version "
          "without the console inbox (update it). Messages from your phone are not affected.")
NOT_SENT = "not sent — " + NO_BOT + " Your text is kept; press Enter to retry."
BUSY_NOT_SENT = "database busy — message not sent; press Enter to retry"


def status_line(*, alive: bool, slow: bool, model: str, mode: str, new_below: bool) -> Content:
    """The composer's bottom-border line: is a bot reading, which model answers, how traces show."""
    if not alive:
        return Content.assemble(("○ ", "$warning"), ("no bot is reading console messages · sending is paused", "$warning"))
    head = ("● ", "$warning") if slow else ("● ", "$success")
    state = "bot is slow to pick up" if slow else "bot reading"
    tail = f" · {model.split('/')[-1]} · traces {mode}" + (" · ↓ new below" if new_below else "")
    # Only the dot carries colour; the words stay quiet instead of taking the focused border's colour.
    return Content.assemble(head, (state + tail, "$foreground-muted"))


class ChatTab(Vertical):
    """Read the shared operator-DM history and queue typed lines in console_inbox."""

    def __init__(self, app):
        super().__init__(id="chat-root")
        self.app_ref = app
        self.trace_mode = "compact"  # compact → full → hidden; Ctrl+T cycles
        self.chat_key = ""
        self.uuid = None
        self.number = None
        self._ticking = False
        self._tick_again = False
        self._clear_transcript = False

    def compose(self) -> ComposeResult:
        yield Static("", id="chat-empty", markup=False)
        yield Transcript(id="conversation-scroll")
        yield CommandMenu(id="command-menu")
        yield Composer(id="chat-input")

    async def on_mount(self) -> None:
        # Read through the app each time: tests and snapshots move the app's clock after mount.
        self.query_one(Transcript).clock = lambda: self.app_ref.clock()
        name = self.settings.bot_name if self.settings else "the bot"
        self.query_one(Composer).menu = self.query_one(CommandMenu)
        self.query_one(Composer).placeholder = f"Message {name} · your real DM, replies also reach your phone · / for commands"
        self.refresh_state(refresh=False)
        await self.tick()  # identity and history are there by the time the tab is first drawn
        self.set_interval(1.0, self.tick)

    @property
    def settings(self):
        return self.app_ref.settings_obj

    @property
    def store(self):
        return self.app_ref.store_obj

    def refresh_state(self, refresh: bool = True) -> None:
        missing = not self.app_ref.db_ready
        self.query_one(Composer).display = not missing
        self.query_one(Transcript).display = not missing
        if missing:
            self._set_identity(None, None, "")
            self.query_one("#chat-empty", Static).update(
                "No database exists yet. Create one in Settings, or copy the bot's database into place."
            )
            return
        self.query_one("#chat-empty", Static).update("")
        if refresh:
            self.call_later(self.tick)

    def _set_identity(self, uuid: str | None, number: str | None, chat_key: str) -> None:
        """Switch identity atomically; a switch never carries either the transcript or a typed draft."""
        changed = (uuid, number, chat_key) != (self.uuid, self.number, self.chat_key)
        self.uuid, self.number, self.chat_key = uuid, number, chat_key
        box = self.query_one(Composer)
        was_disabled = box.disabled
        box.disabled = not bool(chat_key)
        if was_disabled and chat_key and self.app_ref.focused is None:
            # The message box has just become usable and nothing else holds the keyboard.
            self.app_ref.call_after_refresh(self.app_ref.focus_active)
        if changed:
            box.reset()
            self._clear_transcript = True  # the next refresh empties the transcript before it syncs

    def focus_default(self) -> None:
        """Focus the message box when it can take text; otherwise leave nothing focused."""
        box = self.query_one(Composer)
        if box.display and not box.disabled:
            box.focus()
        else:
            self.app_ref.set_focus(None)

    def show_status(self, status: Content | str) -> None:
        """The composer's bottom border. Plain text is shown as a warning, and never read as markup."""
        if isinstance(status, str):
            status = Content.styled(status, "$warning")
        self.query_one(Composer).border_subtitle = status

    def link(self) -> bool:
        """Resolve the operator identity fresh; settings and phone pairings can change while open."""
        try:
            uuid, number, chat_key = resolve_identity(self.store, self.settings)
        except ConsoleError as e:
            self._set_identity(None, None, "")
            self.show_status(str(e))
            return False
        self._set_identity(uuid, number, chat_key)
        return True

    def expand_last(self) -> None:
        """Open or close the newest turn's work; the other turns stay as the trace mode shows them."""
        works = [view for view in self.query_one(Transcript).query_children(ItemView) if view.item.kind == "work"]
        if works:
            works[-1].toggle()
        else:
            self.app_ref.notify("no trace to expand yet", timeout=3)

    def pending_for_chat(self, pending: list[dict]) -> list[dict]:
        rows = []
        for row in pending:
            try:
                uuid, number = resolve_sender(self.store, row["sender_uuid"], row["sender_number"])
            except ConsoleError:
                continue
            if (uuid or number) == self.chat_key:
                rows.append(row)
        return rows

    async def tick(self) -> None:
        """Refresh from the store. A tick asked for while one runs makes that one go again, so a sent
        line shows at once and never waits for the next interval."""
        if self._ticking:
            self._tick_again = True
            return
        self._ticking = True
        try:
            again = True
            while again:
                self._tick_again = False
                try:
                    await self._refresh_chat()
                except sqlite3.OperationalError as exc:
                    if not database_busy(exc):
                        raise
                    self.show_status("database busy — retrying chat refresh")
                again = self._tick_again
        finally:
            self._ticking = False

    async def _refresh_chat(self) -> None:
        if not self.app_ref.db_ready or self.store is None:
            return
        linked = self.link()
        transcript = self.query_one(Transcript)
        if self._clear_transcript:  # an identity switch: never show one thread's lines under another
            self._clear_transcript = False
            await transcript.remove_children()
        if not linked:
            return
        now = self.app_ref.clock()
        pending = self.store.console_pending()
        alive = pump_alive(self.store, now)
        rows = self.store.recent(self.chat_key, 50)
        composer = self.query_one(Composer)
        if not composer.walking:  # Up recalls what you sent, from the DM itself, so it survives restarts
            composer.sent = [row["text"] for row in rows if not row["is_bot"]]
        items = build_items(rows, self.store.traces(self.chat_key),
                            self.pending_for_chat(pending), tz=ZoneInfo(self.settings.timezone or "UTC"),
                            now_ms=now, bot_name=self.settings.bot_name, bot_alive=alive)
        empty = self.query_one("#chat-empty", Static)
        empty.display = not items
        hint = [PHONE_HINT] if not self.uuid and self.number else []
        empty.update("\n\n".join(["(no messages yet)", BANNER, *hint]))
        await transcript.sync(items, self.trace_mode)
        oldest = pending[0]["ts"] if pending else None
        model = chat_models(self.settings, self.store, self.chat_key)[0]
        self.show_status(status_line(alive=alive, slow=bool(oldest and now - oldest > 3000), model=model,
                                     mode=self.trace_mode, new_below=transcript.has_new_below()))

    @on(Composer.Submitted, "#chat-input")
    def submitted(self, event: Composer.Submitted) -> None:
        try:
            text = event.text.strip()
            previous = (self.uuid, self.number, self.chat_key)
            if not text or self.store is None or not self.link() or not self.chat_key:
                return
            if previous != (self.uuid, self.number, self.chat_key):
                self.call_later(self.tick)
                return
            if not pump_alive(self.store, self.app_ref.clock()):
                # Queuing now would leave the text waiting for a reader that may never come.
                self.app_ref.notify(NOT_SENT, severity="warning", timeout=8)
                return
            name = self.settings.name_of(self.uuid, self.number) or ""
            self.store.console_add(self.uuid, self.number, name, text)
        except sqlite3.OperationalError as exc:
            if not database_busy(exc):
                raise
            self.app_ref.notify(BUSY_NOT_SENT, severity="warning")
            return
        event.composer.remember(text)
        event.composer.clear()
        self.call_later(self.tick)
