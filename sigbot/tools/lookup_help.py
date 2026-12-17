"""lookup_help: read-only operational help about this Sigbot build — how commands, settings,
permissions and model choice work. Everything here is static documentation plus derived on/off
states; the tool never reports raw stored data, never writes, never runs anything."""
from __future__ import annotations

import unicodedata

from sigbot.bot import FREE_MODELS_PER_PAGE
from sigbot.model_catalogue import MAX_AGE, REFRESH_INTERVAL, enabled
from sigbot.model_choice import chat_models
from sigbot.setting_cmds import RESTART_KEYS
from sigbot.settings import DEFINITIONS
from sigbot.tools import Tool, ToolContext
from sigbot.tui.commands import COMMANDS
from sigbot.version import VERSION

COMMAND_TOPICS = {"/help": "commands", "/model": "models", "/version": "version", "/settings": "settings",
                  "/persona": "persona", "/admin": "admin", "/privacy": "privacy", "/usage": "usage",
                  "/link": "links", "/unlink": "links", "/tasks": "reminders", "/cancel": "reminders"}

# Alias phrases -> topic. Matching is token-exact and contiguous, longest phrase first, so specific
# phrases ("fallback models") always win over generic ones ("models"). Both sides go through
# _normalize, so underscores, hyphens, case and punctuation never decide a match.
ALIASES: tuple[tuple[str, str], ...] = (
    # models — specific first
    ("model discovery", "models"), ("free models", "models"), ("fallback models", "fallback"),
    ("model settings", "models"), ("next page", "models"), ("switch model", "models"),
    ("which models", "models"), ("missing model", "models"), ("model missing", "models"),
    ("change my model", "models"), ("change the default model", "models"), ("default model", "models"),
    ("pick a model", "models"), ("choose a model", "models"), ("model choice", "models"),
    ("model picker", "models"), ("openrouter", "models"), ("vision model", "models"),
    # settings
    ("change a setting", "settings"), ("how do i change settings", "settings"),
    ("change settings", "settings"), ("setting", "settings"), ("config", "settings"),
    # permissions
    ("permissions", "permissions"), ("permission", "permissions"), ("who can", "permissions"),
    ("allowed", "permissions"), ("access", "permissions"),
    # fallback / reliability
    ("fallback", "fallback"), ("retry", "fallback"), ("model error", "fallback"),
    ("model failed", "fallback"), ("not responding", "fallback"),
    # memory
    ("memory consolidation", "memory"), ("memory", "memory"), ("remember", "memory"),
    ("journal", "memory"), ("forget", "memory"),
    # reply gate
    ("reply gate", "reply gate"), ("when do you answer", "reply gate"), ("when do you reply", "reply gate"),
    ("why didn't you answer", "reply gate"), ("why did you not answer", "reply gate"),
    ("ignore", "reply gate"), ("mention", "reply gate"),
    # photos
    ("photo", "photos"), ("photos", "photos"), ("picture", "photos"), ("image", "photos"),
    ("inspect image", "photos"), ("receipt photo", "photos"), ("screenshot", "photos"),
    # bills
    ("split bill", "bills"), ("split the bill", "bills"), ("bill", "bills"), ("bills", "bills"),
    ("receipt split", "bills"), ("split receipt", "bills"), ("who owes", "bills"),
    # voice
    ("voice note", "voice"), ("voice notes", "voice"), ("voice reply", "voice"), ("voice", "voice"),
    ("transcribe", "voice"), ("audio", "voice"), ("speech", "voice"),
    # files
    ("file", "files"), ("files", "files"), ("pdf", "files"), ("document", "files"),
    # reminders
    ("reminder", "reminders"), ("reminders", "reminders"), ("remind", "reminders"),
    ("scheduled", "reminders"), ("schedule", "reminders"), ("task", "reminders"),
    # web search
    ("web search", "web search"), ("web searches", "web search"),
    ("search the web", "web search"), ("search limit", "web search"),
    ("searches per reply", "web search"), ("redo", "web search"), ("redo offer", "web search"),
    ("reprocess", "web search"),
    # misc topics
    ("commands", "commands"), ("command list", "commands"), ("slash", "commands"),
    ("version", "version"), ("settings", "settings"), ("persona", "persona"), ("personality", "persona"),
    ("admin", "admin"), ("operator", "admin"), ("privacy", "privacy"), ("data", "privacy"),
    ("usage", "usage"), ("tokens", "usage"), ("cost", "usage"), ("link", "links"), ("links", "links"), ("unlink", "links"),
    ("linked", "links"), ("terminal", "terminal"), ("console", "terminal"), ("setup", "terminal"),
    ("inspect source", "source"), ("source code", "source"), ("source introspection", "source"),
    ("implementation", "source"), ("source", "source"),
    ("model", "models"), ("models", "models"), ("help", "commands"),
    ("gate", "reply gate"),
)


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold()
    text = text.replace("_", " ").replace("-", " ")
    text = "".join(ch if ch.isalnum() or ch in " /." else " " for ch in text)
    return " ".join(text.split())


# longest phrases first so specifics win regardless of table order; aliases normalize like the input
ALIASES = tuple(sorted(((_normalize(phrase), topic) for phrase, topic in ALIASES),
                       key=lambda pair: -len(pair[0].split())))

MODEL_COMMAND_KEYS = {"model.chat", "model.think", "model.voice"}
AMBIGUOUS_BARE = {"model", "models", "persona"}  # everyday words AND setting keys — bare form means the guide


def _commands_topic(is_group: bool) -> str:
    lines = []
    for verb, about in COMMANDS:
        if verb == "/admin":
            if is_group:
                continue  # groups never see the operator surface
            about += " — operator-only"
        if verb in ("/link", "/unlink"):
            about += " — private chat only"
        lines.append(f"{verb} — {about}")
    return ("Command reference — anyone can type these (in a group, mention or reply to me first):\n" +
            "\n".join(lines))


def _models_topic(cfg, private: bool) -> str:
    discovery = 'on' if enabled(cfg) else 'off'
    text = (
        '/model lists the current choices. Send /model <number> or /model <exact id> to change replies in '
        'this chat only. If a number changed, list again. /model reset clears ALL picks here. '
        'When offered, use /model voice <number> or /model think <number>; /model voice reset or '
        '/model think reset clears just that pick.\n'
        f'Configured choices come first. OpenRouter discovery is {discovery}. When on, /model page 2 '
        f'shows more free choices ({FREE_MODELS_PER_PAGE} per page). '
        'Automatic additions require tool calling and explicitly free text (zero input and output prices, '
        'or :free when prices are absent). Image-capable models come first. IDs routed to another '
        'configured provider are excluded. Free text does not guarantee availability or free images. '
        f'The catalogue refreshes every {REFRESH_INTERVAL // 60} minutes and expires after '
        f'{MAX_AGE // 60} minutes. After expiry only configured choices remain. An invalid pick falls '
        'back to the default.\n'
    )
    if private:
        return text + ('Use /model <group name> ... for a served group you belong to; no /link needed. '
                       'An authorized operator can change the default with /admin settings set model <id> '
                       'in private; models controls the configured choices.')
    return text + 'Ask an authorized operator privately to change the deployment default or configured choices.'


def _setting_help(key: str, is_group: bool) -> str:
    d = DEFINITIONS[key]
    if key in MODEL_COMMAND_KEYS:
        verb = {"model.chat": "/model", "model.think": "/model think", "model.voice": "/model voice"}[key]
        return (f"{key} — {d.description}. This per-chat pick is made with /model, not /settings: "
                f"{verb} <number> or the exact id, {verb} reset to undo "
                "(/model reset clears all of this chat's picks). Use /model in the chat to see the valid choices.")
    parts = [f"{key} — {d.description}. Type: {d.kind.__name__}."]
    if d.secret:
        # secrets never get write syntax for a chat surface — console guidance only, in both scopes
        parts.append("Operator-owned and secret: this guide never displays its value. "
                     "An operator sets it in the operator console or config where the bot runs — "
                     "never post it in a chat.")
        if key in RESTART_KEYS:
            parts.append("A change applies after the bot restarts.")
        return " ".join(parts)
    if key == "model.persona" or not (d.chat_writable and d.scope in ("chat", "layered")):
        scope = "operator-owned" if key == "model.persona" else {
            "deployment": "deployment-wide and operator-owned",
            "chat": "per-chat",
            "layered": "a deployment default with operator-owned per-chat overrides"}[d.scope]
        parts.append(f"Scope: {scope}.")
        if is_group:
            parts.append("Only an authorized operator can change it, from their private chat — ask one of them.")
        else:
            parts.append(f"Only an authorized operator can change it, in their private chat: "
                         f"/admin settings set {key} <value> (get/reset too).")
    else:
        scope = {"chat": "per-chat", "layered": "a deployment default chats can override"}[d.scope]
        parts.append(f"Scope: {scope}.")
        parts.append(f"Members can tune it for their own chat: /settings set {key} <value>, "
                     f"/settings get {key} or /settings reset {key}.")
    if key in RESTART_KEYS and d.scope in ("deployment", "layered"):
        parts.append("A change applies after the bot restarts.")
    return " ".join(parts)


def _photos_topic(cfg, store, chat: str) -> str:
    reply, vision = chat_models(cfg, store, chat)
    if vision == "none":
        return ("Photos are not available in this chat right now: the model in use does not receive them. "
                "/model shows what this chat uses and which choices see images.")
    if vision and vision != reply:
        state = "In this chat photos currently go to a separate vision model."
    else:
        state = "In this chat the reply model sees photos directly."
    return (state + "\nA photo sent with a message to me, or in the message being replied to, is attached "
            "for me to look at. Earlier photos only reach me as short captions in the history; when a caption "
            "lacks detail — like reading a receipt or screenshot — the inspect_image tool re-examines the "
            "actual image. I cannot open images from links or anywhere outside this chat's attachments. "
            "/model shows which choices see images.")


def _voice_topic(cfg) -> str:
    hearing = ("Voice notes reach me as transcripts when transcription is configured." if cfg.transcribe_models
               else "I cannot hear voice notes on this deployment — I only notice that one was sent.")
    if cfg.voice_models and cfg.voice_words:
        replies = ("Voice replies are configured: starting a message to me with one of the configured trigger "
                   "words makes my answer arrive as audio too. /model voice <number> picks which model speaks.")
    else:
        replies = "Voice replies are not configured on this deployment."
    return hearing + " " + replies


TEXTS = {
    "version": lambda cfg, store, ctx: (
        f"This is sigbot build {VERSION}. /version shows the running version and the time this build "
        "started; development builds also show the latest stable public release they incorporate."),
    "settings": lambda cfg, store, ctx: (
        "/settings lists what this chat can tune, with current values. Members change chat-owned settings with "
        "/settings set <key> <value> (/settings get <key> and /settings reset <key> too) — for example "
        "max_searches_per_reply, this chat's web-search limit. Everything deployment-wide is operator-only "
        "and changed from the operator's private chat — never post secrets in a chat. Ask about a setting "
        "by its exact key for details, e.g. 'setting recent_context'."),
    "persona": lambda cfg, store, ctx: (
        "/persona shows this chat's flavor of my personality. /persona set <text> shapes it for this chat "
        "only, /persona reset returns to the baseline. The deployment-wide baseline persona is operator-owned."),
    "admin": lambda cfg, store, ctx: (
        "Operator actions live in the operator's private chat — ask an authorized operator; they are never "
        "group commands." if ctx.is_group else
        "The operator surface is /admin in the operator's private chat: /admin settings get|set|reset <key> "
        "for deployment settings, /admin persona, /admin deciders, /admin removed for group lifecycle. These "
        "are instructions for an authorized operator, not a permission granted by asking. `sigbot config` in "
        "the terminal console edits the same settings where the bot runs."),
    "privacy": lambda cfg, store, ctx: (
        "/privacy shows what is kept about you and where: the chat history on the machine where the bot runs, "
        "per-chat memory notes, and what leaves for model providers when you talk to me. It is generated "
        "from the live configuration."),
    "usage": lambda cfg, store, ctx: (
        "/usage shows this month's token and search counts, metered deployment-wide. The estimate of how "
        "much context the last metered reply used is specific to this chat. It is a report, not a bill — "
        "model pricing is an operator concern."),
    "web search": lambda cfg, store, ctx: (
        "Web search needs an operator-configured provider. max_searches_per_reply is the per-chat limit, "
        "0-20, and applies to everyone in the chat: members use /settings set max_searches_per_reply <n>, "
        "with get/reset too; 0 turns web search off in that chat. The operator owns the deployment default "
        "and the provider. If an answer runs out of searches, I may offer a one-shot redo with up to 20 "
        "searches; only the original asker can accept by replying 'yes' to that offer within 10 minutes. "
        "No offer follows an answer that already acted or stored something, and /usage shows the search count."),
    "links": lambda cfg, store, ctx: (
        "/link and /unlink are private-chat-only commands about memory access, not group management: "
        "/link <group> grants your private chat read-only access to that group's memory while you are a "
        "member, and /unlink <group> revokes it again. /link lists what can be linked."),
    "reminders": lambda cfg, store, ctx: (
        "Ask in plain language: 'remind us Friday 6pm to …' or 'every morning at 8, post the headlines'. "
        "In a group, a scheduled job can also read that group's current member list (names only) and have "
        "a member picked fairly at random, e.g. a weekly lucky draw. /tasks lists what is scheduled in "
        "this chat, /cancel <id> cancels one. The ⏰ line under an answer "
        "is the receipt — no ⏰ line means nothing was actually scheduled."),
    "fallback": lambda cfg, store, ctx: (
        "If a model call cannot complete, the current model is retried once and then the configured fallback "
        "models are tried in order — a reply may finish on a different model than the one that started it. "
        "Which models serve as fallbacks is operator-owned."),
    "memory": lambda cfg, store, ctx: (
        "I keep memory notes per chat — 'remember …' adds a note, 'forget …' removes a note (it does not "
        "erase chat history); the 💾 line is the receipt. Each chat's memory is separate. Overnight, the "
        "day's messages are written to a journal and older memories are consolidated so the notes stay "
        "small. Nothing of one chat's memory is visible in another — except group memory a member "
        "explicitly linked to their private chat for read-only access."),
    "reply gate": lambda cfg, store, ctx: (
        "In a group use a real Signal @mention or reply to one of my messages. Typing my name as plain text "
        "is not a mention. Mentions bypass the reply gate. For unmentioned replies to me, a live gate can "
        "skip reactions or replies meant for others. Off or shadow mode, a failed decision or an exhausted "
        "decision budget lets the reply through. Other limits can still apply."),
    "photos": lambda cfg, store, ctx: _photos_topic(cfg, store, ctx.chat),
    "bills": lambda cfg, store, ctx: (
        "Send a receipt photo with 'split this' and I ask who had what, then split_bill does the exact maths — "
        "equal split or itemized. The 🧾 line is the receipt: no 🧾 line means the numbers were not computed "
        "by code. Typed amounts work too, no photo needed."),
    "voice": lambda cfg, store, ctx: _voice_topic(cfg),
    "files": lambda cfg, store, ctx: (
        "Send a PDF, Office document or text file with a message to me and I read it. Earlier files can be "
        "reopened by name. Scanned pages can be read when this chat's models see images. I cannot open files "
        "that were never shared in this chat."),
    "terminal": lambda cfg, store, ctx: (
        "The terminal console is the operator's interface on the machine where the bot runs: `sigbot setup` "
        "for first-time configuration, `sigbot config` for settings, `sigbot chat` to follow operator chats. "
        "It is not something chat members use."),
    "permissions": lambda cfg, store, ctx: (
        "Members can talk to me, use the commands, and tune chat-owned settings for their own chat with "
        "/settings. Everything deployment-wide — which models are on offer, keys, operator actions — is "
        "operator-only and happens in the operator's private chat or the terminal console. Asking in a "
        "group never grants operator access, and I cannot grant it either."),
    "source": lambda cfg, store, ctx: (
        "For questions about how something is implemented, I can look at a few reviewed excerpts of my "
        "own source with the inspect_source tool: bill rounding, weights and charges, free-model pricing "
        "and ordering, model_choice (photo routing, per-chat picks, the think model), formatting "
        "(Markdown and markers), quoted receipt photos, image processing and catalogue refresh. It is "
        "evidence, not proof of what happened in any particular chat, and it is not a repository browser — "
        "everything else about operating me is in the ordinary topics."),
    "commands": lambda cfg, store, ctx: _commands_topic(ctx.is_group),
    "models": lambda cfg, store, ctx: _models_topic(cfg, private=not ctx.is_group),
}


def _topic_index(is_group: bool) -> str:
    topics = sorted(TEXTS)
    if is_group:
        topics.remove("admin")
    return ("I don't have a help page for that. Topics: " + ", ".join(topics) +
            ". You can also ask with a slash command (like /model) or an exact setting key "
            "(like 'setting recent_context').")


def lookup_help_tool(cfg, store) -> Tool:
    async def lookup_help(ctx: ToolContext, args: dict) -> str:
        topic = args.get("topic")
        if not isinstance(topic, str) or not topic.strip():
            raise ValueError("give a help topic, command or setting name")
        text = _normalize(topic)
        if not text:
            raise ValueError("give a help topic, command or setting name")
        tokens = [t.rstrip(".") for t in text.split()]  # sentence-final periods; keys match raw below

        # 1. exact setting key, with an optional setting(s) prefix. Matched on the raw words — the
        # phrase normalization turns underscores into spaces, which would destroy keys like vision_model.
        raw_words = topic.strip().split()
        prefixed = raw_words[0].casefold() in ("setting", "settings") and len(raw_words) > 1
        body = raw_words[1:] if prefixed else raw_words
        if len(body) == 1:
            token = body[0].strip("?.,!\"'")
            key = next((k for k in DEFINITIONS if k.casefold() == token.casefold()), None)
            if key is not None and (prefixed or key not in AMBIGUOUS_BARE):
                # bare "model"/"models"/"persona" are ambiguous everyday words — they fall through to
                # the guides; the explicit 'setting model' form always means the key
                return _setting_help(key, ctx.is_group)

        # 2. subcommand forms naming a key: /settings get <key>, /admin settings get <key> — the same
        # static metadata, never a live value. The argument after the verb is the key, not the last
        # word (which is the value in a set command). Group /admin skips key parsing entirely.
        words = [w.casefold() for w in raw_words]
        start = 1 if words[0] == "/settings" else 2 if not ctx.is_group and words[:2] == ["/admin", "settings"] else 0
        if start and len(words) > start + 1 and words[start] in ("get", "set", "reset"):
            key = words[start + 1].strip("?.,!\"'")
            if key in DEFINITIONS:
                return _setting_help(key, ctx.is_group)

        # 3. slash commands, anywhere in the input ("how do I use /model?"); subcommands ride along
        for token in tokens:
            topic_key = COMMAND_TOPICS.get(token)
            if topic_key is not None:
                return TEXTS[topic_key](cfg, store, ctx)

        # 4. alias phrases, token-exact and contiguous, longest first
        for phrase, topic_key in ALIASES:
            ptokens = phrase.split()
            if len(ptokens) > len(tokens):
                continue
            if any(tokens[i:i + len(ptokens)] == ptokens for i in range(len(tokens) - len(ptokens) + 1)):
                result = TEXTS[topic_key](cfg, store, ctx)
                if tokens in (["model"], ["models"]):
                    result += "\n('model' and 'models' are also deployment settings — ask 'setting model' for details.)"
                return result

        # 5. unknown — a short index, the query itself never echoed
        return _topic_index(ctx.is_group)

    return Tool(
        "lookup_help",
        "Look up how this Sigbot build works or how to operate it. Use before explaining commands, settings, "
        "permissions, model choice or limitations. Read only; does not run commands or reveal stored values.",
        {"type": "object",
         "properties": {"topic": {"type": "string",
                                  "description": "A short topic, slash command or exact setting key, e.g. "
                                                 "model discovery, /model, vision_model, memory, reminders."}},
         "required": ["topic"]},
        lookup_help,
    )
