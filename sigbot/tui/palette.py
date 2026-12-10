"""Console commands for Textual's palette (Ctrl+P)."""
from __future__ import annotations

from functools import partial

from textual.command import DiscoveryHit, Hit, Hits, Provider

# (name shown, app action, what it does)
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
