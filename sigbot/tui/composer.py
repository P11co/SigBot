"""The message box: a TextArea that sends on Enter, like a coding harness's prompt."""
from __future__ import annotations

from dataclasses import dataclass

from textual import events
from textual.content import Content
from textual.message import Message
from textual.widgets import OptionList, TextArea
from textual.widgets.option_list import Option

from sigbot.tui.commands import complete


class CommandMenu(OptionList):
    """The bot's slash commands matching what is typed. The composer drives it; it never takes focus."""

    DEFAULT_CSS = """
    CommandMenu { display: none; height: auto; max-height: 8; margin: 0 1; border: round $foreground-muted;
                  background: ansi_default; }
    /* The menu never has focus, so the blurred highlight applies; under ANSI it would be invisible. */
    CommandMenu > .option-list--option-highlighted { color: $secondary; background: ansi_default;
                                                     text-style: reverse; }
    """
    can_focus = False

    def show_for(self, text: str) -> None:
        matches = complete(text)
        self.clear_options()
        self.add_options([Option(Content.assemble((verb, "bold"), "  ", (about, "$foreground-muted")), id=verb)
                          for verb, about in matches])
        self.display = bool(matches)
        if matches:
            self.highlighted = 0

    def chosen(self) -> str | None:
        if not self.display or self.highlighted is None:
            return None
        return self.get_option_at_index(self.highlighted).id


class Composer(TextArea):
    """Enter sends; Ctrl+J (or Shift+Enter where the terminal reports it) starts a new line; Up on
    the first line and Down on the last walk through what was sent before; Esc clears. While the
    command menu is open, Up/Down choose in it, Tab or Enter completes, and Esc closes it."""

    DEFAULT_CSS = """
    Composer { height: auto; min-height: 3; max-height: 10; margin: 0 1; padding: 0 1;
               border: round $foreground-muted; background: ansi_default; }
    Composer:focus { border: round $secondary; }
    Composer > .text-area--placeholder { color: $text-muted; }
    Composer > .text-area--cursor-line { background: ansi_default; }
    """

    @dataclass
    class Submitted(Message):
        composer: "Composer"
        text: str

        @property
        def control(self) -> "Composer":
            """Lets @on(Composer.Submitted, "#id") pick one composer."""
            return self.composer

    def __init__(self, **kwargs):
        kwargs.setdefault("soft_wrap", True)
        kwargs.setdefault("highlight_cursor_line", False)
        kwargs.setdefault("show_line_numbers", False)
        super().__init__(**kwargs)
        # What was sent before, oldest first. Not `history`: TextArea keeps its undo history there.
        self.sent: list[str] = []
        self._walk: int | None = None  # index into `sent` while walking it
        self._draft = ""
        self.menu: CommandMenu | None = None

    def on_text_area_changed(self, event: TextArea.Changed) -> None:
        if self.menu is not None:  # not while Up/Down shows an earlier message: they walk history there
            self.menu.show_for("" if self.walking else self.text)

    def reset(self) -> None:
        """Empty the box and forget any walk through `sent`: a fresh start for another thread."""
        self.clear()
        self._walk, self._draft = None, ""

    @property
    def walking(self) -> bool:
        """Up/Down is showing an earlier message; `sent` must not change under it."""
        return self._walk is not None

    def remember(self, text: str) -> None:
        if text and (not self.sent or self.sent[-1] != text):
            self.sent.append(text)
        self._walk = None

    async def _on_key(self, event: events.Key) -> None:
        verb = self.menu.chosen() if self.menu is not None else None
        # Tab or Enter completes the highlighted command; Enter on a command typed in full sends it.
        if verb and (event.key == "tab" or (event.key == "enter" and verb != self.text.strip().lower())):
            event.stop()
            event.prevent_default()
            self.text = verb + " "
            self.move_cursor(self.document.end)
            self.menu.display = False
            return
        if event.key == "escape" and self.menu is not None and self.menu.display:
            event.stop()
            event.prevent_default()
            self.menu.display = False
            return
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
        if self.menu is not None and self.menu.display:
            return self.menu.action_cursor_up()
        if select or self.cursor_location[0] > 0 or not self.sent:
            return super().action_cursor_up(select)
        if self._walk is None:
            self._draft, self._walk = self.text, len(self.sent)
        if self._walk > 0:
            self._walk -= 1
            self._show(self.sent[self._walk])

    def action_cursor_down(self, select: bool = False) -> None:
        if self.menu is not None and self.menu.display:
            return self.menu.action_cursor_down()
        last_line = self.cursor_location[0] >= self.document.line_count - 1
        if select or self._walk is None or not last_line:
            return super().action_cursor_down(select)
        self._walk += 1
        if self._walk >= len(self.sent):
            self._walk = None
            self._show(self._draft)
        else:
            self._show(self.sent[self._walk])

    def _show(self, text: str) -> None:
        self.text = text
        self.move_cursor(self.document.end)
