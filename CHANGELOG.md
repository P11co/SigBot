# Changelog

Notable public releases. Newest first; versions match `/version` in chat.

## 0.2.0

- **Photos reach the model more reliably.** A photo attached to any message in a batched burst, or to
  an edited message being quoted, is sent directly instead of being reduced to its short caption.
  Numeric quote ids and edit-event quote timestamps are handled correctly.
- **Closer photo inspection.** When an earlier photo's caption is not detailed enough — for example a
  receipt, menu or screenshot — the bot can re-open the original image with a task-specific question.
- **Exact equal splits.** `split_bill` can divide one final total equally by named people or by count,
  with cents distributed by code. The model still never performs receipt arithmetic.
- **Live free-model discovery in `/model`.** On OpenRouter, `/model` can offer free tool-calling text
  models discovered from the live catalogue, ten per page after the configured choices. Menu snapshots
  prevent a changed list from silently remapping a numbered choice; discovery refreshes, expires and
  fails closed to the configured models. Operators can turn it off with
  `/admin settings set offer_free_models false`.
- **Operational self-help and reviewed source introspection.** The bot can answer “how do you work?”
  from its own operational guide, and can answer a small set of implementation questions from reviewed,
  digest-pinned source excerpts with function and line citations. It never exposes keys, settings values,
  logs, chat data or arbitrary files.
- **Group roster lookups and fair random picks.** Replies and scheduled jobs can look up group members
  as names only — never phone numbers or internal ids. Random winners for things like lucky draws are
  picked by code, not invented by the model.
- **Per-chat web-search limits and one-shot redos.** Members can set
  `/settings set max_searches_per_reply <0-20>`; `0` disables web search in that chat. If an answer runs
  out of searches, sigbot may offer one redo at up to 20 searches. Only the original asker can accept by
  replying “yes” within 10 minutes, and the redo is refused if the source messages were edited or deleted.
- **Reasoning-model compatibility.** Endpoints that understand the reasoning toggle (OpenRouter and
  NVIDIA NIM) now actually receive it. A model that rejects the toggle with a 400 gets one retry without
  it and is remembered, so captions, transcription and photo inspection keep working on picky models.

Upgrade notes:

- `offer_free_models` defaults on. It is added with that default when an existing install upgrades;
  disable it live if wanted.
- On OpenRouter the bot now stores a snapshot of the `/models` catalogue, may refresh it when `/model`
  is used and refreshes it about every 50 minutes. This sends no chat content; it uses the configured
  endpoint key to read the model catalogue.
- Stored `max_searches_per_reply` values above 20 are clamped to 20 once on startup.
- Search-cost note: members can raise their chat's cap as high as 20, and an accepted redo may use up
  to 20 searches even when the deployment default is lower. On a metered search key that raises the
  possible cost of one request; there is no operator-only hard ceiling below 20.
- No database schema migration or configuration-file rewrite is required.

## 0.1.0

First public release: a self-hosted AI member for Signal group chats with photos and files, web search,
memory, reminders and scheduled jobs, bill splitting, voice replies, personas, the terminal operator
console, privacy disclosure, group-removal lifecycle handling, and an offline test suite.
