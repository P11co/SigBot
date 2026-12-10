# Signal formatting & expression reference

What a message from sigbot can look like and do on Signal — and what it can't. Signal is **not**
Markdown: Telegram/Discord/WhatsApp-style syntax typed into a chat stays literal. The bot only gets
formatting through signal-cli-rest-api's `text_mode: "styled"`, which turns the syntax below into
Signal's native text styles before sending.

Sources: Signal Support — [Text Formatting](https://support.signal.org/hc/en-us/articles/6325622209178-Text-Formatting),
[Edit Message](https://support.signal.org/hc/en-us/articles/6255134251546-Edit-Message);
Signal blog — [New Features Roll Call: Fall 2023](https://signal.org/blog/new-features-fall-2023/);
signal-cli-rest-api v0.101 API docs (`/swagger/doc.json` on the local container, `/v2/send` description).

## 1. Text styles (the only five Signal has)

| Style | Syntax (`text_mode: "styled"`) | Notes |
|---|---|---|
| **Bold** | `**text**` | double asterisks — `*text*` is *italic*, not bold |
| *Italic* | `*text*` | |
| ~~Strikethrough~~ | `~text~` | single tilde |
| Spoiler | `\|\|text\|\|` | hidden until the reader taps it — punchlines, answers, plot twists |
| `Monospace` | `` `text` `` | single backticks; use for codes, numbers to copy, short commands |

- **Combining works:** `***bold italic***`, `||**bold spoiler**||`, `**bold with *italic* inside**`.
- ```` ```text``` ```` renders as monospace too (the backticks are consumed) — there are no code blocks.
- **Escaping:** put **one** backslash in the actual message text before the character: `\*`, `\~`,
  `\|`, `` \` `` show literally. (The API docs say "two backslashes" — that is the JSON-escaped form.
  Two real backslashes leave one visible.) A backslash before any other character is shown as-is,
  so `C:\Users` needs no escaping.
- **⚠ Stray markers are dangerous.** An unescaped `*` or `~` pairs with the *next* one anywhere in the
  message, even lines later, and formats everything between (for example, `~10 min` strikes through every line up to the next
  `~`; `2 * 3 * 4` becomes `2  3  4` with the 3 in italics). A single unpaired marker is swallowed
  (`a~b` → `ab`). So every `*`, `~`, `|`, `` ` `` that isn't intended formatting must be escaped.
- Underscores are not special (`snake_case` is safe).
- There is no colour, size, underline or font choice.

## 2. Markdown that Signal does NOT have

| Don't use | Instead |
|---|---|
| `# Headings` (shown literally as `# …`) | a short **bold** line |
| `1.` lists | plain lines (`- `, `•`, `1)` are all shown literally — fine as text) |
| `[text](url)` links (shown literally) | paste the bare URL; Signal makes it tappable |
| ``` ``` ``` code blocks, tables | monospace per line, or plain lines; keep it short |
| `> quote` | reply to (quote) the actual message instead (§4) |
| `_underscore italics_`, `__bold__` | `*italic*`, `**bold**` |

## 3. Length and layout

- Line breaks (`\n`) render as-is; blank lines are fine.
- Signal shows long texts (~2000+ characters) as a collapsed "read more" message; sigbot splits replies
  at 1,800 characters on line/word boundaries, and only the first part quotes the trigger.
- Emoji render natively (Signal uses its own emoji set on Android).

## 4. Beyond text — what the bot can do on Signal (via signal-cli-rest-api)

| Feature | Endpoint | Used by sigbot today |
|---|---|---|
| Reply / quote a message | `/v2/send` `quote_timestamp`, `quote_author`, `quote_message` | ✅ every reply quotes its trigger |
| @mentions (real, notifying) | `/v2/send` `mentions: [{author, start, length}]` (UTF-16 offsets) | ✅ reminders |
| React with an emoji | `POST /v1/reactions/{number}` (remove: `DELETE`) | ✅ `react` tool |
| Polls | `POST /v1/polls/{number}` (`question`, `answers`, `allow_multiple_selections`); vote / close endpoints | ✅ `create_poll` / `close_poll` |
| Pin a message in a group | `POST /v1/groups/{number}/{groupid}/pin-message` (`duration` optional — omitted works) | ✅ `pin_message` |
| Edit its own sent message | `/v2/send` with `edit_timestamp` | ❌ |
| Delete its own sent message | `DELETE /v1/remote-delete/{number}` | ❌ |
| Stickers | `/v2/send` `sticker` (installed packs: `/v1/sticker-packs`) | ❌ |
| Link preview card | `/v2/send` `link_preview: {url, title, description, base64_thumbnail}` | ❌ |
| Images / files | `/v2/send` `base64_attachments` (data URI with `filename=`) | ✅ audio for voice replies |
| Voice note (inline waveform) | signal-cli `--voice-note`; not exposed by REST API 0.101 | ❌ sent as an audio file instead |
| View-once media | `/v2/send` `view_once` | ❌ |
| Typing indicator | `PUT/DELETE /v1/typing-indicator/{number}` | ✅ |

## 5. Rules for the model (prompt text)

```
Formatting on Signal (not Markdown):
- **bold** for emphasis or a heading line; *italic* (single asterisks = italic, never bold)
- ~strikethrough~ for corrections or jokes; ||spoiler|| for punchlines, answers, surprises
- `monospace` for codes, numbers or commands someone may copy
- No #headings, no [text](url) links (paste the bare URL), no tables or ``` blocks
- Lists: plain lines starting with • or 1)
- Formatting markers only around a word or phrase on ONE line, e.g. **this**, never across lines
- A literal * ~ | or ` that isn't formatting (math 2*3, "~10 min") is escaped automatically by the bot
- Use formatting sparingly — this is a chat, not a document
```
