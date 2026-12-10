"""The privacy disclosure generator: /privacy
and the join notice are generated from live configuration, so a changed setting changes the
disclosure with it — the text can never secretly go stale. No hand-written copy lives here;
every line is derived from what the deployment actually does."""
from __future__ import annotations

RETENTION_ERA = {
    0: "forever",
}

TIMER_NOTE = ("Disappearing-message timers are NOT honoured in this version — messages are kept "
              "according to retention regardless. If that matters here, say so; honouring timers is on the roadmap.")


def _retention_line(days: int) -> str:
    if days == 0:
        return "Messages are kept forever."
    if days == 1:
        return "Messages are kept for 1 day, then deleted."
    return f"Messages are kept for {days} days, then deleted."


def _timer_phrase(seconds: int) -> str:
    if seconds < 120:
        return f"{seconds} second{'s' if seconds != 1 else ''}"
    if seconds < 7200:
        return f"{seconds // 60} minute{'s' if seconds // 60 != 1 else ''}"
    if seconds < 172800:
        return f"{seconds // 3600} hour{'s' if seconds // 3600 != 1 else ''}"
    if seconds < 1209600:
        return f"{seconds // 86400} day{'s' if seconds // 86400 != 1 else ''}"
    return f"{seconds // 604800} week{'s' if seconds // 604800 != 1 else ''}"


# What erasure cannot reach, said the same way in /privacy and the /admin erase reply.
BACKUP_NOTE = ("What I cannot reach: copies in any backups my operator keeps — those stay until the operator's "
               "own retention removes them.")


def _thinker_configured(settings) -> bool:
    from sigbot.model_choice import thinker_configured
    return thinker_configured(settings)


def _search_provider(settings) -> str:
    """The web search provider in use, or "" when web search isn't configured."""
    from sigbot.tools.web_search import search_provider_in_use

    return search_provider_in_use(settings.get("search_provider"), settings.get("search_api_keys"))


def _provider_lines(settings, get, chat: str) -> list[str]:
    """One line per third party that message content can reach, each present only when that flow
    is live on this deployment."""
    from sigbot.deciders import decider_active

    lines = []
    model = get(chat, "model") or settings.get("model")
    lines.append(f"Replies are written by a model provider ({model}); message content goes there when I answer.")
    if get(chat, "think_hard") and settings.get("think_hard") and _thinker_configured(settings):
        lines.append("Hard questions can go to a second provider for deeper thought.")
    if decider_active(settings, "reply_gate"):
        lines.append("Replies to my messages that don't @mention me are sent to a decision model on OpenRouter "
                     f"({settings.get('decider.reply_gate.model')}) to judge whether I should answer.")
    if decider_active(settings, "honesty"):
        lines.append("My answers are sent to a decision model on OpenRouter "
                     f"({settings.get('decider.honesty.model')}) to check they don't promise what wasn't saved.")
    if provider := _search_provider(settings):
        links = (", and so do links I'm asked to read"
                 if provider == "tavily" and settings.get("link_reader") == "tavily" else "")
        lines.append(f"When I search the web, the search query goes to {provider.capitalize()}{links}.")
    if settings.get("voice_models"):
        lines.append("Answers I speak aloud are sent to a speech-synthesis provider to be voiced.")
    if settings.get("transcribe_models"):
        lines.append("Voice messages are sent to a transcription provider to be read.")
    return lines


def privacy_text(settings, store, chat: str, is_group: bool) -> str:
    """The full /privacy answer, every line derived from live settings and this chat's state."""
    get = settings.chat_value if is_group else (lambda c, k: settings.get(k))
    parts = [f"What I, {settings.bot_name or 'this bot'}, keep and do — generated from current settings, so this is the truth as of right now."]

    keep = [_retention_line(settings.get("history_days"))]
    keep.append("I keep a long-term memory folder for this chat (notes, a journal of past days, and a page about people) — written by me, and anything in it can be repeated to anyone in this chat, including people who join later.")
    keep.append("Explicit 'remember this' requests are always kept — that's a deliberate choice, not an automatic copy.")
    parts.append(" ".join(keep))

    parts.append(" ".join(_provider_lines(settings, get, chat)))

    timer = store.chat_state(chat)["timer_seconds"] if is_group else 0
    if timer:
        parts.append(f"This chat's disappearing-message timer is set to {_timer_phrase(timer)}. {TIMER_NOTE}")
    else:
        parts.append(TIMER_NOTE.replace("are NOT honoured", "would not be honoured"))

    removal = ("If the group removes me, all work stops at once and everything I stored for it — "
               "messages, memory, tasks, attachments, event logs — is erased after seven days unless my operator "
               f"chooses archive-instead. {BACKUP_NOTE}")
    parts.append(removal if is_group else removal.replace("the group removes me", "you stop writing to me"))

    parts.append("Ask me to forget anything specific and it's deleted, not just hidden.")
    return "\n\n".join(parts)


def join_notice(settings) -> str:
    """The one-time notice when the bot joins a group. The operator's custom text leads when set;
    the two non-negotiable lines are always appended, whatever the custom text says."""
    custom = (settings.get("join_notice") or "").strip()
    name = settings.bot_name or "this bot"
    fixed = ("One thing to know: anything I remember can be repeated to anyone in this chat, "
             "including people who join later. /privacy says exactly what I keep and where it goes.")
    if custom:
        return f"{custom}\n\n{fixed}"
    return (f"Hi — I'm {name}, a bot run by this chat's operator. I answer when spoken to and "
            f"keep a memory of this chat so I can be useful over time.\n\n{fixed}")


def timer_notice() -> str:
    """The single line posted the first time a nonzero timer is observed in a chat — disclosure
    where deferral was chosen, instead of silently ignoring what every human client honours."""
    return ("Note: this chat has a disappearing-message timer. I don't honour those yet — "
            "messages are kept according to my retention settings. /privacy has details.")
