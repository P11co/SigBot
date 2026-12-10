"""The bot's slash commands, for the composer's menu. A test keeps this equal to bot.COMMAND_VERBS
plus /help and /version; the descriptions follow the bot's own /help text."""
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
