# Bot account setup

## Guided setup

After the README's step 1 (the two copied files, and the `data`, `memory` and
`signal-data/stickers` folders), one command covers everything on this page up to starting the bot:

```bash
docker compose --profile bot build
docker compose --profile bot run --rm -e TERM -e COLORTERM bot sigbot setup
```

It starts the Signal bridge and opens the console on its Setup tab: a numbered checklist where each
line is marked done (✓), to do (→) or waiting on an earlier line (·). The pane on the right says what
the selected step needs; Enter does it.

| Step | What it checks | How it is settled |
|---|---|---|
| 1. Database | the database file exists | Enter creates it from `config.yaml` |
| 2. Model key | a model endpoint and a key for it | Enter: type the endpoint (OpenRouter is filled in; any OpenAI-compatible URL, e.g. `https://api.openai.com/v1`), paste its key |
| 3. Timezone | the timezone is a real zone name | Enter, choose from the searchable country/city list |
| 4. Reply model | the `model` setting is present, with catalogue problems surfaced | Enter, choose from the endpoint's live searchable model list |
| 5. Signal bridge | signal-api answers | `docker compose up -d signal-api`, then `r` to look again |
| 6. Bot's Signal account | the bridge holds the bot's account | Enter: register a number, or link by QR code |
| 7. You (the operator) | `operator` is set and on `dm_allowlist` | message the bot from your phone, Enter, pick yourself |
| 8. Groups (optional) | `group_ids` is not empty | add the bot to a group, Enter, tick it |

The reply-model picker reads `/models` from the configured endpoint; it does not send a test reply or
pay for generation. Where the endpoint publishes the facts, entries show tool calling, image input,
context size and whether ordinary text use is free. If a previously configured model is no longer in
the catalogue, the step becomes open again so it can be replaced. An id typed manually because the
endpoint's list is incomplete is remembered as a deliberate choice: the checklist still warns if the
catalogue disagrees, but does not block setup.

**Registering** asks for the bot's number, then for a captcha link (it shows the page to open and what
to copy), then for the code Signal sends by SMS; there is a tick box to get a call instead. It also
gives the account the bot's name. **Linking** shows a QR code to scan from Signal on a phone
(Settings → Linked devices → Link new device); the bot then reads and writes as that account, so use
this only with an account that is meant to be the bot. If the code is too small to scan, the screen
names a page on the host that shows it full size.

The bot's number and UUID are saved in the database, so `BOT_NUMBER` and `BOT_UUID` stay empty in
`.env`. If you do set both there, they win. The model endpoint, its key and the timezone work the
same way: what you type is saved in the database, and `LLM_BASE_URL` with its key in `.env`, or
`timezone` in `config.yaml`, win over it. A step whose value comes from a file says so, and is
changed in that file. The saved key is used only with the endpoint it was typed for: if `.env` later
names an endpoint on another host, the checklist asks for that endpoint's key. A running bot reads
all of these when it starts, so restart it after changing one. When every required step is done the tab shows the
command that starts the bot (section 6 below). A registration lock PIN is not part of the checklist;
set one afterwards with the command in section 2.

The rest of this page does the same steps by hand, for scripting, for a bridge the console cannot
reach, or to see what each step is.

## By hand

Replace `+XXXXXXXXXXXX` with the bot's number everywhere. Run every command in the sigbot folder,
with the Signal bridge up (`docker compose up -d signal-api`; the README's quick start creates the
`data`, `memory` and `signal-data/stickers` folders before anything starts).
The steps use `curl` and `jq`; on Debian or Ubuntu, `sudo apt install curl jq` if they're missing.

## 1. Register

1. Open https://signalcaptchas.org/registration/generate.html, solve the captcha,
   right-click **Open Signal** → copy link. It starts with `signalcaptcha://`.
2. Request the SMS code (do this within a minute or two of getting the captcha):

   ```bash
   curl -X POST -H 'Content-Type: application/json' \
     'http://localhost:8080/v1/register/+XXXXXXXXXXXX' \
     -d '{"captcha":"signalcaptcha://PASTE"}'
   ```

   No SMS after ~1 minute? Get a fresh captcha and repeat with `"use_voice": true` added.
3. Verify with the 6-digit code:

   ```bash
   curl -X POST 'http://localhost:8080/v1/register/+XXXXXXXXXXXX/verify/123456'
   ```

## 2. Profile and PIN

Use the same name as `bot_name` in `config.yaml`:

```bash
curl -X PUT -H 'Content-Type: application/json' \
  'http://localhost:8080/v1/profiles/+XXXXXXXXXXXX' -d '{"name":"sigbot"}'

# Registration lock PIN — stops anyone who later gets this number from taking over.
# If this endpoint 404s, look up the PIN endpoint at http://localhost:8080/swagger/index.html
curl -X POST -H 'Content-Type: application/json' \
  'http://localhost:8080/v1/accounts/+XXXXXXXXXXXX/pin' -d '{"pin":"CHOOSE_A_PIN"}'
```

Store the PIN somewhere safe.

## 3. Bot UUID

```bash
jq . signal-data/data/accounts.json   # prefix with sudo if it says permission denied
```

Put the bot's number into `BOT_NUMBER` and the account's `uuid` into `BOT_UUID` in `.env` (both, or
neither: with both empty the bot uses the account `sigbot setup` saved). If the
file has no `uuid`, take it from the group listing in step 4: `members` holds every member's UUID,
the bot's included, and step 5 tells you which of the others are people.

## 4. Test group

1. From your phone, create a group "sigbot test" with you + the bot's number (+ one friend).
2. List groups as the bot:

   ```bash
   curl -s 'http://localhost:8080/v1/groups/+XXXXXXXXXXXX' | jq '.[] | {name, id, internal_id, members}'
   ```

   If the group is missing, the bot was invited rather than added — accept with
   `curl -X POST 'http://localhost:8080/v1/groups/+XXXXXXXXXXXX/<id>/join'` and list again.
3. Put `internal_id` into `group_ids` in `config.yaml` (and, optionally, name overrides into `members`).
   Set `timezone` there too.
4. Send a test message (use the `id`, which starts with `group.`):

   ```bash
   curl -X POST -H 'Content-Type: application/json' 'http://localhost:8080/v2/send' \
     -d '{"message":"hello from sigbot","number":"+XXXXXXXXXXXX","recipients":["group.PASTE"]}'
   ```

## 5. Your own UUID (operator)

The bot answers private chats only from UUIDs on `dm_allowlist`, and sends operator notices (such
as "I was removed from a group") to `operator`. Both should be your own Signal UUID, which your phone
doesn't show. Signal-api knows it once it has seen you, for example in the test group:

```bash
curl -s 'http://localhost:8080/v1/contacts/+XXXXXXXXXXXX?all_recipients=true' \
  | jq '.[] | {uuid, number, name, profile_name: .profile.given_name}'
```

Find yourself by number or profile name and put that `uuid` into `dm_allowlist` and `operator` in
`config.yaml`.

Or let the bot tell you once it runs (step 6): set `LOG_LEVEL=DEBUG` in `.env`, apply it with
`docker compose --profile bot up -d`, send the bot a private message from your phone, then

```bash
docker compose logs bot | grep 'sigbot.router: from '
```

Each incoming message logs `from <uuid>/<number> mentions=…`. Set `LOG_LEVEL` back to `INFO`
afterwards; DEBUG is noisy.

`config.yaml` only seeds these values on the bot's first start. If it has started already, set them
live instead (the private chat works once you're on the allowlist):

```bash
docker compose exec bot sigbot config set dm_allowlist <your-uuid>
docker compose exec bot sigbot config set operator <your-uuid>
```

Before Signal is fully linked you can also finish runtime setup in the terminal settings screen —
including adding search keys through its masked editor:

```bash
docker compose --profile bot run --rm --no-deps -e TERM -e COLORTERM bot sigbot config
```

(The plain `sigbot config set search_api_keys …` form remains available for scripting, but it leaves
the key in shell history; prefer the masked editor interactively.) Enter search keys in Settings, not
in either chat: chat messages can be retained in history.

## 6. Start the bot

Before the first start the bot needs a model endpoint and its key, a timezone, and its Signal
account. Set up by hand, those are `LLM_BASE_URL` with its key (`OPENROUTER_API_KEY` for OpenRouter,
`OPENAI_API_KEY` for OpenAI, or `LLM_API_KEY` for any endpoint) and `BOT_NUMBER` with `BOT_UUID` in `.env`, and `timezone` in
`config.yaml`; otherwise they are what `sigbot setup` saved. Without one of them the bot exits
naming what is missing. Set up by hand, `config.yaml`
carries your `group_ids`, `dm_allowlist` and `operator` for the first start.

```bash
docker compose --profile bot up -d --build
docker compose logs -f bot
```

The log says `sigbot 0.1.0 running as +XXXXXXXXXXXX with <model>` and `serving <group>: <members>`
for each served group. Mention `@sigbot` in the test group.

## Terminal operator console

On the host, `docker compose exec -e TERM -e COLORTERM bot sigbot chat` opens the operator console while the bot is
running. With the bot stopped or before the first boot, `docker compose --profile bot run --rm -e TERM
-e COLORTERM bot sigbot setup` opens it on the Setup tab (see the top of this page), and
`docker compose --profile bot run --rm --no-deps -e TERM -e COLORTERM bot sigbot config` opens just the settings screen
(`--no-deps` keeps that session from starting signal-api). `-e TERM -e COLORTERM` lets the console use as many colours as
your terminal has; without them Docker gives it 16. The Settings tab is a local alternative to
`/admin settings` and `sigbot config`; secret values stay masked, so search keys belong there rather
than in a shell command line. Its Chat tab is your real private DM with the bot — not a test chat —
so messages use real memory/history/usage and replies also go to your phone. If the bot container is
stopped, typed lines wait in the database and are consumed in order when it starts. The console is
text-only; use your phone for attachments, voice notes, stickers and polls.

DM the bot once from your phone before relying on console chat. Until it has seen that phone
message, the database may not know how to pair your phone number with your Signal UUID, so console
messages can land in a number-keyed thread separate from the phone's UUID-keyed DM.

## Backups

`signal-data/` holds the account keys. Back it up; copy it when moving to a server.
Keep the SIM topped up — re-registration needs it.

## Profile picture

A default avatar ships at `docs/assets/sigbot-avatar.png`; any square image works. This call sets the
profile name too, so set `BOT_NAME` to your `bot_name` from `config.yaml` (as in step 2):

```bash
BOT_NAME=sigbot   # your bot_name
BOT_NAME="$BOT_NAME" python3 -c "import base64, json, os; print(json.dumps({'name': os.environ['BOT_NAME'], 'base64_avatar': base64.b64encode(open('docs/assets/sigbot-avatar.png','rb').read()).decode()}))" \
  | curl -X PUT -H 'Content-Type: application/json' 'http://localhost:8080/v1/profiles/+XXXXXXXXXXXX' -d @-
```

## Running in production

Any always-on Linux host with Docker works. The commands below run in the sigbot folder on that host.

- **Only one place may run the account.** Never run signal-api with the same `signal-data/` on two machines at
  once; after moving it to another host, rename or delete the old copy so it can't start by accident.
- **Update the code:** `git pull`, then `docker compose --profile bot up -d --build`.
- **Logs:** `docker compose logs -f bot`, or `data/logs/sigbot.log` (rotated at 2 MB, five files kept).
- **Restart:** `docker compose --profile bot restart bot`. Both containers restart on crash, and after a
  reboot when Docker itself starts at boot.
- **Runtime settings:** `/admin settings` in a private chat with the bot,
  `docker compose exec bot sigbot config list|get|set|reset`, or the terminal console
  `docker compose exec -e TERM -e COLORTERM bot sigbot chat` (Settings tab; run it in a real terminal so the TUI gets a TTY).
  All write the same database; editing
  `config.yaml` after the first start changes nothing for those keys (the bot logs a warning per key).
- **Backups:** `scripts/backup.sh` writes `sigbot-<date>-<time>.tar.gz` with signal-data, memory,
  config.yaml, `data/archive` and a consistent copy of the database into `BACKUP_DIR` (default
  `~/sigbot-backups`), keeping the newest `BACKUP_KEEP` (default 14). It does **not** include `.env` —
  keep the API keys in a password manager. The database copy does hold whatever was typed into the
  console or `/admin settings`: web search keys, and the model key if `sigbot setup` saved it. Treat
  the archive as a secret (it already carries the Signal account keys). It needs `python3` on the host and read access to
  `signal-data/`, which the signal-api container owns, so run it as root (or that folder's owner).
  It reads the default locations (`data/sigbot.db`, `memory/`); if you changed `db_path` or
  `memory_dir`, adjust the script. Schedule it with cron at a time that suits you; the script's
  header has an example line. Copy a backup off the host now and then.
- **Restore:** `docker compose --profile bot down`, unpack a backup in the sigbot folder
  (`sudo tar -xzf <file>`; root keeps each file's recorded owner), move `sigbot.db` to
  `data/sigbot.db`, and hand the bot's files back to the uid:gid it runs as:
  `sudo chown -R <PUID>:<PGID> data memory`, with the `PUID`/`PGID` values from your `.env` (`1000:1000`
  if you didn't set them). Restore `.env`, then
  `docker compose --profile bot up -d`.
- **Add the bot to another group:** add the bot's number to the group from your phone (if it was invited
  instead, accept as in step 4). List the groups as in step 4 to get its `internal_id`, then replace the
  served list with all the ids you want, the existing ones included:
  `/admin settings set group_ids <id1>,<id2>` in a private chat with the bot, or
  `docker compose exec bot sigbot config set group_ids <id1>,<id2>`. No restart needed. Each group gets its
  own memory, history and reminders.
- **Thinker (think_hard) — optional, off by default:** `think_hard` hands hard questions to a stronger
  model. The simplest way needs no container: list model ids with a slash in `think_models` (they run
  through `LLM_BASE_URL` or a configured provider). The `thinker` container instead runs Google's
  Antigravity CLI and needs a Google login (prompts then go to Google) — enable it only if you want it.
  Start it with `docker compose --profile thinker up -d --build`, set `THINK_URL=http://thinker:8090` in
  `.env`, and recreate the bot (`docker compose --profile bot up -d`). Bare Antigravity model names in
  `think_models` pick its model; with none, it uses `THINK_MODEL` from docker-compose.yml (`THINK_TIMEOUT`
  there caps one answer, default 180 s). First run needs the login (prints a Google link):
  `docker compose --profile thinker run --rm -it thinker agy`.
  If answers later fail with "is agy logged in?", sign in again the same way.
  agy is installed when the image is built: `docker compose --profile thinker build --no-cache thinker` updates it.
- **Update signal-cli** every month or two: bump the `signal-api` image tag in `docker-compose.yml`, run
  `docker compose up -d signal-api`, and check its logs.
- **Watchdog:** a hung signal-api can look exactly like a quiet chat. The bot rewrites `data/heartbeat` as
  events arrive (`watchdog_heartbeat`), and `scripts/receive-watchdog.sh`, run from the host's cron
  (for example every 15 minutes; the script's header has an example line), restarts signal-api and the
  bot when the heartbeat is older than `STALE_AFTER` seconds (default 10800 = 3 h), at most once per
  `RESTART_EVERY` seconds (default 7200 = 2 h). `SIGBOT_DIR` overrides the sigbot folder (default: the
  script's parent). Run it as a user that may use `docker compose` and write to `data/`. With no
  heartbeat file it does nothing.
