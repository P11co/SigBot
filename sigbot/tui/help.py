"""The console's key reference, shown over whichever tab is open."""
from __future__ import annotations

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Static

HELP_TEXT = """\
Anywhere
  F2 / F3 / F4  Setup / Settings / Chat (or 1 / 2 / 3 when not typing)
  Ctrl+L / P    log panel / command palette
  ? or F1       this list (? when not typing)
  Ctrl+C        copy a selection, clear the box, or twice to quit

Setup
  Enter / r     do the selected step / look at the Signal bridge again

Settings
  /             filter; Down or Enter moves to the matches
  Enter or e    edit the setting (on/off settings flip straight away)
  Ctrl+S        save (Enter also saves a one-line value)
  Esc           cancel the edit, or clear the filter
  r, r          reset the setting to its default (press twice)
  x / c, c      remove one entry of a secret list / clear it (twice)

Chat
  Enter         send · Ctrl+J new line · Up/Down history · Esc clear
  /             commands: Tab or Enter completes, Up/Down choose
  Ctrl+O        open or close the newest trace (Tab, Enter: any trace)
  Ctrl+T        traces for every turn: compact → full → hidden\
"""


class HelpScreen(ModalScreen[None]):
    """Every console key in one place. While it is open the tabs' own keys do nothing, and closing
    it returns to the tab underneath unchanged."""

    DEFAULT_CSS = """
    HelpScreen { align: center middle; }
    #help-box { width: 78; max-width: 100%; height: auto; max-height: 100%;
                border: round $primary; padding: 0 2; background: $surface; }
    """
    BINDINGS = [
        Binding("escape,question_mark,f1,q,enter", "close", "close", show=False),
    ]

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="help-box") as box:
            box.border_title = "Keys"
            box.border_subtitle = "Esc closes"
            yield Static(HELP_TEXT, id="help-text", markup=False)

    def on_mount(self) -> None:
        # Focused so the arrow keys scroll the list on a terminal too short to show it whole.
        self.query_one("#help-box", VerticalScroll).focus()

    def action_close(self) -> None:
        self.dismiss(None)
