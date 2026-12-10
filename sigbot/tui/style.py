"""The console's look in one place: the shell CSS and the palette rules from
docs/plans/2026-12-10-console-harness-ui.md §2. Widgets keep their own DEFAULT_CSS for layout.

Palette roles (the ANSI themes map each to the terminal's own colour):
  $text           message bodies, tool names
  $text-muted     times, work rows, accounting, placeholders, hints
  $secondary      you (›), focused borders, footer keys, inline monospace
  $primary        the bot (●)
  $success        a bot is reading
  $warning        attention: waiting, stale, caps, no bot
  $error          failures only
Borders and scrollbars use $foreground-muted: $text-muted is "auto 60%" outside the ANSI themes, which
a border can't take.
"""
from __future__ import annotations

THEMES = ("ansi-dark", "ansi-light")

# Rich Text in DataTable cells can't use theme variables; under the ANSI themes these names are the
# terminal's own palette, the same colours the variables resolve to.
CELL = {"done": "green", "todo": "yellow", "waiting": "bright_black", "group": "bold"}

APP_CSS = """
Screen { background: ansi_default; }
* { scrollbar-size-vertical: 1; scrollbar-background: ansi_default; scrollbar-color: $foreground-muted; }
Tabs { background: ansi_default; }
Tab { color: $text-muted; }
Tab.-active { color: $text; text-style: bold; }
Underline > .underline--bar { background: ansi_default; color: $secondary; }
Footer, FooterKey { background: ansi_default; color: $text-muted; }
FooterKey .footer-key--key { background: ansi_default; color: $secondary; text-style: bold; }
Input { border: round $foreground-muted; background: ansi_default; }
Input:focus { border: round $secondary; }
DataTable { background: ansi_default; }
DataTable > .datatable--header { background: ansi_default; color: $text-muted; text-style: bold; }
TabbedContent, ContentSwitcher, TabPane { height: 1fr; }
#settings-main, #conversation-scroll, #setup-main { height: 1fr; min-height: 3; }
#settings-table, #setup-table { width: 55%; overflow-x: hidden; }
#filter { border: none; height: 1; padding: 0 1; margin-bottom: 1; }
#detail-scroll, #setup-detail-scroll { width: 45%; padding-left: 1; }
#setup-summary { color: $text-muted; margin-bottom: 1; }
#editor { height: 7; }
#log-panel { height: 8; border-top: solid $foreground-muted; display: none; background: ansi_default; }
#chat-empty { color: $text-muted; padding: 1 2; }
"""
