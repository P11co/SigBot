<div align="center">

<img src="docs/assets/banner.png" alt="sigbot — a smiling chat bubble" width="780">

**An AI member of your Signal group chats.**<br>
Self-hosted, with your own model keys.

[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

[What it's like](#what-its-like) ·
[What it can do](#what-it-can-do) ·
[Quick start](#quick-start) ·
[Privacy](#privacy-honestly) ·
[How it's built](#how-its-built) ·
[Docs](#docs)

</div>

Mention it with `@sigbot` (or reply to one of its messages) and it answers like a friend in the
chat: it sees photos, reads files, searches the web, remembers things, sets reminders, splits
bills and, if you set it up, answers out loud.

## What it's like

```text
sara     @sigbot is saturday's hike still on?
sigbot   yep — 8:00 at the trailhead! mina said she'd drive,
         and jisoo keeps reminding everyone to bring water 😄

sara     nice — remind me friday night to pack. also remember
         jisoo is vegetarian, for the bbq after
sigbot   ⏰ friday 8pm it is — and noted about jisoo 🌱

mina     [sends a photo of the receipt] @sigbot split this 3 ways
sigbot   got it — I make it 84.60 total. even split, or who had what?
```

## What it can do

| | How |
|---|---|
| 💬 **Ask anything** | `@sigbot …` in a served group (listed by id in `group_ids`), or reply to one of its messages (every reply is answered; an optional reply gate can skip ones that are only "lol"/"thanks"/emoji). In a private chat every message reaches it (only people on `dm_allowlist`). |
| 📸 **Photos** | send or reply to a photo: `@sigbot what's this?`; earlier photos are remembered as one-line descriptions, and when one lacks detail the bot can re-open the original with a task-specific question (`inspect_image`) |
| 📄 **Files** | PDFs (text layer, or scanned pages OCRed), Word/PowerPoint/Excel and common text/code files: `@sigbot summarize this` (≤ 10 MB); `read_file` reopens earlier ones |
| 🎙️ **Voice and audio** | once you list `transcribe_models` (off by default): private voice notes are transcribed and answered; in groups voice notes are heard when sent to/replied to/quoted for the bot or needed in context. Audio files can be transcribed on request. Videos and unsupported files still get honest `[video]` / `[file: …]` notes |
| 🔍 **Web search** | weather, news, opening hours, facts (Tavily or Brave, your pick; off unless both `SEARCH_PROVIDER` and a key are set; extra keys as fallbacks). Each chat chooses its own limit of 0–20 searches per reply with `/settings`; if a reply runs out, sigbot may offer one redo at up to 20, which the original asker accepts by replying "yes" within 10 minutes |
| 🔗 **Links** | post a link and ask about it: `@sigbot summarize this`; it can open only links people posted in that chat, at most 3 per reply (Tavily Extract only, so it needs Tavily as the search provider; off by default) |
| 🕰️ **Chat history** | "summarize what we said about Saturday", "what did I miss?", "find the café photo Sara sent" (quotes it) |
| 👥 **Group roster** | "who's in this group?", "pick someone at random for the lucky draw" — names only, never phone numbers or internal ids; code makes random picks fairly |
| 🧠 **Memory** | "remember Sara is vegetarian" → per-chat files (`MEMORY.md`, `people/`, `events/`), nightly journal (04:00 local time by default), every change kept in `.history/` |
| ⏰ **Reminders** | one-off or repeating ("every weekday 8:30 …"); birthdays get a yearly 🎂 reminder. A reminder only posts its text |
| 🗓️ **Scheduled jobs** | "every morning at 8, post the top headlines", "in 2 hours, check the weather at the trailhead": at that time the bot does the job and posts the result (`⏰ …`). A job can only search the web, read that chat's history, memory and poll results, and — in a group — see who's in it (names only), so sigbot says up front when something can't be scheduled; ≤ 5 per chat, nothing more often than daily; 3 failed runs → one "couldn't do this scheduled task" line. `/tasks` lists them, `/cancel <id>` stops one (or just ask); one cancelled while it's running posts nothing |
| 📊 **Polls, reactions, pins** | "make a poll: hike or movie?", asks for poll results, reacts instead of "ok", "pin this"; reactions, edits, deletions, votes and link previews in the chat are reflected in history |
| 🧾 **Split the bill** | receipt photo + "split this 3 ways": it reads the receipt back, asks who had what, then `split_bill` does exact maths; a final total can also be divided equally without itemizing, with leftover cents distributed by code |
| 🔊 **Voice replies** | `@sigbot voice …` (or "speak"; the trigger words are the `voice_words` setting): the answer as text + audio. Off until you list `voice_models`; speech comes from `LLM_BASE_URL`'s OpenAI-compatible `/audio/speech`, so that endpoint must offer it |
| 🤔 **Hard questions** | once you list `think_models` or run the thinker container (off by default): the bot decides when tricky maths, logic or planning go to a stronger model (`think_hard`), whose answer arrives later as a reply |
| 🎛️ **Models** | `/model` lists the models this chat can use, with the current one marked; anyone can switch them for that chat only: `/model <number>` (replies and photos), `/model think <number>` (think_hard), `/model voice <number>`, `/model reset`. From a private chat, a group's name after `/model` does the same to a group you're in (`/model pals`, `/model pals 2`, `/model pals reset`), and nothing is posted in the group. You add or remove choices live with `/admin settings` (`models`, `think_models`, `voice_models`); a chat whose pick was removed goes back to the default. Text-only models are marked "(text only)"; in a chat using one, photos are ignored and every reply to a photo says so |
| ⌨️ **Commands** | `/help`, `/version`, `/privacy` (what the bot keeps and where it goes), `/usage` (this month's tokens and searches), `/model`, `/tasks` (what's scheduled in the chat, reminders and jobs, with their ids), `/cancel <id>` (cancels one; a repeating one stops for good), `/settings` and `/persona` (this chat's flavor); private chat only: `/link`, `/link <group>`, `/unlink <group>` (read-only access to a group's memory), `/model <group>` (a group's models). The bot handles commands itself, without the model |

On OpenRouter, `/model` can also offer free text models with tool calling discovered from the endpoint's live `/models` catalogue: a numbered free section after the configured ones, ten per page (`/model page 2` for more). Picking one by number requires a fresh listing, so a changed list never silently remaps a choice onto a different model. The catalogue snapshot is stored in the bot's database, refreshed on demand and then every 50 minutes, and expires after an hour. If refresh fails or the snapshot expires, chats fall back to the configured models. Only models the catalogue explicitly marks as free are added automatically: "free text" means OpenRouter charges nothing for ordinary text use, not a quality or privacy guarantee. Operators can restrict chats to the configured `models` with `/admin settings set offer_free_models false`.

When someone asks the bot how it works — which commands or settings exist, how reminders, memory, photos or search behave — it can look the answer up in its own operational guide (`lookup_help`) instead of guessing. For implementation questions it can quote a small set of reviewed excerpts of its own source (`inspect_source`) and cite the function and lines used. Those excerpts are treated as public, cover only reviewed topics such as bill rounding, photo routing and catalogue refresh, and never include settings values, logs, chat data, secrets or arbitrary files.

While it works it shows "typing…", and after 12 s sends a short "on it" (e.g. "looking it up 🔎"). If something
fails it says `request failed: <reason>`; if Signal rejects a reply, the bot retries once without the quote/attachment before giving up.

## Quick start

You need a Linux host with Docker, a Signal account for the bot, and a key for any OpenAI-compatible
model endpoint (OpenAI, OpenRouter, NVIDIA NIM, a local server, …; OpenRouter and NIM have free tiers). The bot's account is either a spare phone number
that can receive one SMS or call, or an existing Signal account you link the bot to.

1. **Clone and configure:**

   ```bash
   git clone https://github.com/P11co/sigbot.git && cd sigbot
   cp config.example.yaml config.yaml
   cp .env.example .env
   mkdir -p data memory signal-data/stickers   # before the first start, so Docker doesn't make them root-owned
   ```

   Neither file needs editing to get started: setup asks for everything the bot cannot run without.
   The one exception: the bot container runs as uid:gid 1000:1000, so if `id -u` / `id -g` say
   otherwise, set `PUID` and `PGID` in `.env` to your values.

2. **Run setup.** It starts the Signal bridge and opens a checklist in your terminal:

   ```bash
   docker compose --profile bot build
   docker compose --profile bot run --rm -e TERM -e COLORTERM bot sigbot setup
   ```

   The checklist lists the few things a new install needs, shows which are done, and settles the
   rest in place. Press Enter on a step to do it:

   - **Database** creates the bot's database from `config.yaml`.
   - **Model key** asks for the model endpoint and its key. OpenRouter is filled in; replace it with
     any OpenAI-compatible URL, for example `https://api.openai.com/v1` for OpenAI (an API key from
     platform.openai.com; a ChatGPT subscription is not an API key).
   - **Timezone** opens a searchable list of countries and cities.
   - **Reply model** reads the endpoint's live model list and opens a searchable picker. It shows
     tool, image and free/paid facts when the endpoint publishes them; a manual id remains possible
     for endpoints with incomplete lists.
   - **Bot's Signal account** registers a number (you type the number, solve a captcha in a browser,
     and type the code Signal sends) or links to an existing account by QR code.
   - **You (the operator)**: send the bot a private message from your phone, then pick yourself from
     the list. That puts you on the private-chat allowlist and makes you the one the bot notifies.
   - **Groups** (optional): add the bot's number to a group from your phone, then tick the group.

   What you enter is saved in the bot's database. To keep the endpoint, key or timezone in a file
   instead, set them in `.env` (`LLM_BASE_URL` with `OPENROUTER_API_KEY`, `OPENAI_API_KEY` or `LLM_API_KEY`) and
   `config.yaml` (`timezone`) before running setup; a value in a file wins. For NVIDIA NIM alone,
   the endpoint is `https://integrate.api.nvidia.com/v1`; choose one of its models in the Reply
   model step. NIM doesn't publish which models see images, so if your reply model is text-only,
   set `vision_model` to a NIM vision model (or `"none"` to ignore photos). Or keep OpenRouter and
   add NIM next to it: uncomment the two-line `providers` example in `config.yaml` and put the key
   in `NVIDIA_API_KEY` in `.env`.

3. **Start the bot:**

   ```bash
   docker compose --profile bot up -d
   ```

Mention `@sigbot` in the group, or send it a private message, and it answers. Running it in
production — backups, watchdog, updates — is covered in [docs/setup.md](docs/setup.md), which also
shows every setup step done by hand.

## Privacy, honestly

`/privacy` in any chat answers with a disclosure generated from the live configuration: what the
bot keeps, for how long, which providers see what, and the chat's disappearing-message timer
state. Change a setting and the disclosure changes with it, so the text can't quietly fall
behind the behavior.

- Messages, memory and journals live in one SQLite file and plain markdown folders on the host.
  Message content goes only to the services you configure (model endpoints, and the optional search,
  speech, transcription and decision providers); `/privacy` names the ones that are live.
- If the bot is kicked from a group it notices within minutes, stops serving the chat (nothing
  more flows to any model) and DMs the operator. Seven days to decide: `/admin archive <handle>` for
  a verified cold copy, or `/admin erase <handle>`. No decision means erase. `/admin removed` lists
  the groups the bot knows with their handles and state; `/admin notice <handle>` re-posts a group's
  join notice.
- Erasure covers the chat's database rows, memory files, reachable attachments and event dumps.
  What it can't reach: copies in your backups until your own retention removes them (the `/privacy`
  output says so too), and whatever the providers you configured keep on their side. Disappearing-message
  timers are read and disclosed but not enforced.

## Runtime settings

Most configuration is editable while the bot runs — no SSH, and no restarts except for the few
settings that add or remove a tool (`link_reader`, `search_provider`, `search_api_keys`, `think_models`;
the reply says so). In a private chat with the bot: `/admin settings` lists every deployment setting with its
current value, `/admin settings get <key>` says what one means, `/admin settings set <key> <value>`
changes one, `/admin persona` edits the baseline personality, `/admin deciders`
shows the decision-model setup. Where the bot runs, `sigbot config list|get|set|reset` does the same
against the same database — the two surfaces can never disagree. In the Docker install that is
`docker compose exec bot sigbot config list` (and so on). In any chat, members tune the
chat's own flavor: `/settings` (e.g. overnight memory receipts) and `/persona` (per-chat
personality). `config.yaml` keeps only deploy-time values — names, paths, the timezone; the runtime
keys it also accepts seed the database on the first start and are ignored (with a warning) afterwards.

Enter search keys in Settings, not in either chat: chat messages can be retained in history.

### Terminal operator console

`sigbot chat` opens a local terminal console with three tabs. **Setup** is the first-run checklist
(`sigbot setup` opens straight onto it, and the console opens there by itself until setup is
finished); afterwards it shows at a glance whether the Signal bridge and the bot's account are in
place. **Settings** shows every runtime setting
with its description and validation, and can edit or reset it; secret values such as search keys are
never displayed, and new secret entries are typed into a masked field. **Chat** is linked to your real
private Signal DM with the bot: what you type enters the same routing path as a phone message, the
bot's answers appear both in the console and on your phone, and everything uses the real history,
memory, journal, usage accounting and daily cap. It is not a sandbox or a second bot. Chat commands
mean exactly what they mean in Signal.

The console reads and writes the same SQLite database as the running bot. If the database does not
exist yet, opening it does not create one silently; the Setup and Settings tabs explain the choice and
offer an explicit create-from-`config.yaml` action. Console chat needs a running bot of the same version
or newer: the bot records a heartbeat while it reads console messages, and without a fresh one (the bot is
stopped, still starting, or an older version without the console inbox) the console sends nothing, keeps
what you typed, and says why. A sent line shows in grey with `· queued` until the bot takes it; a line left
waiting more than 10 minutes is dropped unanswered rather than answered late. The console is
text-only (no attachments, voice, stickers or polls), and messages typed there don't appear as sent
messages in your phone's Signal app, though the bot's replies do. Model-backed replies carry an inline
execution trace by default, in the style of a coding-agent terminal timeline: cyan prompt blocks, muted
model/tool/reasoning rows along a vertical guide, and green final answers. Work and reasoning appear before
the answer they produced; outcome and token accounting close the block underneath it. Queued lines keep the
same prompt block, dimmed until the bot takes them. Tall result and reasoning blocks are collapsed in the
default compact view. Press Ctrl+T (or `t`) to cycle compact → full → hidden; traces live in the same
backed-up SQLite database as the history. Press Ctrl+L (or `l`) for the console log panel, and `q` or
Ctrl+C to quit. F2, F3 and F4 switch between the tabs, the bottom line lists the keys that apply where you
are, and `?` (or F1) shows them all.

In the Docker install run `docker compose exec -e TERM -e COLORTERM bot sigbot chat` in a terminal while the bot is
running. With the bot stopped — including before its first start — use
`docker compose --profile bot run --rm -e TERM -e COLORTERM bot sigbot setup`, which starts signal-api so the Setup tab can
reach it; for the settings screen alone,
`docker compose --profile bot run --rm --no-deps -e TERM -e COLORTERM bot sigbot config` leaves signal-api stopped. The
console opens whatever is still missing, and the Setup tab names it; chatting itself needs the
operator set and a running bot. If the operator was entered as a phone number, send the bot one
ordinary DM from the phone first so the number is paired with its Signal UUID. `-e TERM -e COLORTERM` lets the console
use as many colours as your terminal has; without them Docker gives it 16.

The same `sigbot` command has three more tools, run the same way (`docker compose exec bot sigbot …`).
Each one makes real model calls:

- `sigbot models test` — one request per configured model and capability (text, image, audio, tool
  calls); prints `ok` or what went wrong.
- `sigbot evals [--model <id>] [--limit N]` — whether a model's reminders and scheduled jobs match what
  was asked, including refusing jobs a task can't do (cases in `evals/promise_cases.jsonl`, or
  `--cases <file>`); worth running before trusting a new model or fallback.
- `sigbot journal run [--force]` — the nightly memory pass, now; `--force` also consolidates every
  chat's memory folder, even when nothing triggered it.

## How it's built

```
Signal ⇄ signal-cli-rest-api (Docker, json-rpc) ⇄ sigbot (Python, asyncio) ⇄ any OpenAI-compatible endpoint
                                                    ├ SQLite (chat log, reminders) + memory/ files
                                                    └ thinker (optional; Docker: Antigravity CLI, only its login)
```

- `sigbot/router.py` decides what gets answered (mentions, replies (through the reply gate when one is set), private chats,
  daily cap) → `bot.py` (liveness, commands, voice, sending) → `brain.py` (prompt, tool loop) → `tools/`.
- `sigbot/scheduler.py` checks every 30 s for due reminders and posts them. One marked as a task is handed to
  `tasks.py` first: the model carries out the stored instruction with lookup tools only, and the answer is posted.
- Models: any OpenAI-compatible endpoint works — set `LLM_BASE_URL` (setup suggests OpenRouter; OpenAI,
  NVIDIA NIM or a local server work the same), and add extra providers via `providers` in config.yaml.
  You pick every model yourself from the endpoint's live list; none is hardcoded. Requests are adjusted
  to what each endpoint accepts (`sigbot/providers.py`): OpenRouter-only fields stay on OpenRouter, and
  OpenAI gets `max_completion_tokens`. A chat can override its own with `/model`. `fallback_models` take over a reply whose
  model call dies; one on different infrastructure also covers a provider outage.
- Deciders: two optional small decision models — the reply gate (should a reply to the bot without an
  @mention get an answer?) and the honesty check (does an answer promise something that wasn't saved?).
  They use OpenRouter's Decisions API, so they work only when `LLM_BASE_URL` is OpenRouter. The reply
  gate turns on once `decider.reply_gate.model` is set (its mode defaults to live); the honesty check
  also needs `decider.honesty.mode` set to `shadow` or `live`. One that can't be asked fails open. `/admin deciders` shows the setup.
- Hard questions: `think_hard` runs on your own models when `think_models` lists ids with a slash, or
  on the optional `thinker` container (Google's Antigravity CLI, needs your Google login; prompts go to
  Google) when you start it and set `THINK_URL`. With neither, the tool isn't offered.
- Settings: `config.yaml` (see `config.example.yaml`), keys in `.env` (see `.env.example`). Tests:
  `uv run pytest` (≈ 1,660, no network).

## Docs

| File | What's in it |
|---|---|
| [docs/setup.md](docs/setup.md) | registering the bot's Signal account, finding your UUID, running in production, backups, watchdog |
| [docs/signal-formatting.md](docs/signal-formatting.md) | what Signal can show (text styles, quotes, polls, attachments) and the formatting rules given to the model |
| [CHANGELOG.md](CHANGELOG.md) | release notes and upgrade-relevant behavior changes |
| [persona.md](persona.md) | the bot's personality (edit freely) |

## License

[MIT](LICENSE) — do whatever you want, just keep the copyright. Issues and pull requests welcome.
