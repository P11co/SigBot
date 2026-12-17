"""Scheduled tasks: reminders whose text is an instruction (reminders.task = 1). When one comes
due, sigbot carries the instruction out and the scheduler posts the answer in place of the text.

A task runs with nobody there to ask or to stop it, so it only gets tools that look things up
(TASK_TOOLS, this chat's memory only), and its answer only goes to the chat it was created in.

A run ends through exactly one of four outcome tools — post, skip, finish, cant — so an honest
ending always exists: a job that can't be done never has to improvise one.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from sigbot.bot import failure_reason
from sigbot.brain import Brain, EmptyReply
from sigbot.config import Config
from sigbot.memory import MemoryStore
from sigbot.model_choice import chat_models
from sigbot.store import Store
from sigbot.tools import Tool, ToolContext, ToolRegistry

log = logging.getLogger(__name__)

TASK_TOOLS = ("search_history", "web_search", "memory_search", "memory_read", "poll_results", "group_members")
MAX_TRIES = 3  # runs of one occurrence before the chat is told it couldn't be done
TIMEOUT = 300  # seconds for one run
REHEARSE_TIMEOUT = 120  # a rehearsal rides on a live reply; it can't be allowed to hang it
SHOWN = 120  # characters of the instruction quoted when it fails

PROMPT = """\
[Scheduled task: nobody just wrote to you. {asker} set this up earlier and it is due now.]
Task: {task}

Do it now with your tools, then end the run by calling exactly one outcome tool:
- post(text): the normal ending — your result is posted in the chat. Write only the result in it: \
no greeting, no "here's your update", nothing about schedules or tools.
- skip(): nothing worth posting this time — the chat hears nothing (for "only tell us if …" jobs).
- finish(text): post it and end the whole series (for "every week until …" jobs whose end has come).
- cant(reason): the job can't be done — say why in one short line. A fixed failure line is posted \
and the task ends. Never invent a result instead: an honest can't is always acceptable.

If you write a final message without calling one, it is posted as-is — but prefer the tools."""
FAILED = "couldn't do this scheduled task ({reason}): {task}"


@dataclass
class Outcome:
    """How a run ended: post/finish carry the text to post; skip posts nothing; cant's text is
    the model's one-line reason, rendered into the fixed failure line by Tasks.result."""
    kind: str  # post | skip | finish | cant
    text: str = ""


@dataclass
class _Run:
    """One occurrence of a task."""
    due: int
    tries: int = 0
    outcome: Outcome | None = None  # how it ended, once it did


def outcome_tools(holder: dict) -> list[Tool]:
    """The four ways a run can end. They don't act on the world — they record the ending in `holder`,
    which the runner reads when the model is done. The first call wins; later ones are told so."""

    def record(kind: str, text: str = "") -> str:
        if holder.get("kind"):
            return f"the run already ended ({holder['kind']}) — write nothing more"
        holder["kind"], holder["text"] = kind, text
        return f"recorded: the run ends with {kind}. Write nothing more."

    async def post(ctx: ToolContext, args: dict) -> str:
        return record("post", (args.get("text") or "").strip())

    async def skip(ctx: ToolContext, args: dict) -> str:
        return record("skip")

    async def finish(ctx: ToolContext, args: dict) -> str:
        return record("finish", (args.get("text") or "").strip())

    async def cant(ctx: ToolContext, args: dict) -> str:
        return record("cant", (args.get("reason") or "").strip())

    text_schema = {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}
    return [
        Tool("post", "End the run: post this result in the chat (the normal ending).", text_schema, post),
        Tool("skip", "End the run posting nothing: there was nothing worth saying this time.",
             {"type": "object", "properties": {}}, skip),
        Tool("finish", "End the run posting this, and end the whole repeating series.", text_schema, finish),
        Tool("cant", "End the run admitting the job can't be done (now or at all): a fixed failure line "
             "is posted and the task is marked failed. Never invent a result instead.",
             {"type": "object", "properties": {"reason": {"type": "string"}}, "required": ["reason"]}, cant),
    ]


class Tasks:
    def __init__(
        self, cfg: Config, store: Store, llm, persona: str, tools: list[Tool],
        memory: MemoryStore | None = None, now: Callable[[], datetime] | None = None,
    ):
        self.cfg = cfg
        self.store = store
        self.memory = memory
        # No attachments and only the task tools, so the prompt's capabilities match what a run can do.
        # The brain is rebuilt per run because the outcome tools close over that run's ending.
        self._brain_kwargs = dict(cfg=cfg, store=store, llm=llm, persona=persona, memory=memory, now=now)
        self._base_tools = list(tools)
        self.brain = self._make_brain({})  # exposed for rehearsal/system-prompt reuse; runs build their own
        self._runs: dict[int, _Run] = {}  # reminder id -> its latest occurrence

    def _make_brain(self, holder: dict) -> Brain:
        tools = ToolRegistry(self._base_tools + outcome_tools(holder))
        return Brain(tools=tools, **self._brain_kwargs)

    async def result(self, r: dict) -> Outcome | None:
        """What to do for a due task: the run's outcome or, after MAX_TRIES failed runs, a cant with the
        reason. None = it failed, ask again on the next tick. The outcome is kept until the task's next
        occurrence, so a failed send is sent again without running the task again."""
        run = self._runs.get(r["id"])
        if run is None or run.due != r["due"]:
            run = self._runs[r["id"]] = _Run(r["due"])
        if run.outcome is None:
            try:
                run.outcome = await asyncio.wait_for(self._run(r), TIMEOUT)
            except Exception as e:
                run.tries += 1
                reason = "it took too long" if isinstance(e, TimeoutError) else failure_reason(e)
                # the instruction can be private, so only its id is logged
                log.warning("task #%s failed (%s), try %d of %d", r["id"], reason, run.tries, MAX_TRIES)
                if run.tries < MAX_TRIES:
                    return None
                run.outcome = Outcome("cant", reason)
        if run.outcome.kind == "cant":
            task = r["text"] if len(r["text"]) <= SHOWN else r["text"][:SHOWN].rstrip() + "…"
            return Outcome("cant", FAILED.format(reason=run.outcome.text or "it can't be done", task=task))
        return run.outcome

    async def rehearse(self, r: dict) -> str:
        """Run a freshly made task once, straight away, with the runner's own tools: the asker finds
        out now — while they're still there — whether the job can be done at all, not when it fires."""
        outcome = await asyncio.wait_for(self._run(r), REHEARSE_TIMEOUT)
        if outcome.kind == "skip":
            return "(it decided there was nothing to post this time)"
        if outcome.kind == "cant":
            return f"(it can't do this job: {outcome.text})"
        return outcome.text

    async def _run(self, r: dict) -> Outcome:
        chat, asker = r["chat"], self.cfg.members.get(r["creator"], "someone")
        group = bool(r["is_group"]) or self.cfg.serves(chat)
        if self.memory is not None:
            try:
                self.memory.folder(chat)
            except ValueError:  # no folder yet (the reply that made the task normally creates it)
                self.memory.folder(chat, "group" if group else asker, is_group=group)
        holder: dict = {}
        brain = self._make_brain(holder)
        now = brain.now()
        messages = [
            {"role": "system", "content": brain.system_prompt(asker, now, chat, private=not group)},
            {"role": "user", "content": PROMPT.format(asker=asker, task=r["text"])},
        ]
        ctx = ToolContext(chat=chat, asker=r["creator"], asker_name=asker, now=now, is_group=group,
                          asker_ids=(r["creator"],))
        # the run ends the moment an outcome tool is called: no wasted rounds, no way to talk past it
        import time as _time

        from sigbot.brain import ReplyStats
        started, stats = _time.perf_counter(), ReplyStats()
        text = (await brain.run_tools(messages, chat_models(self.cfg, self.store, chat)[0], ctx, stats,
                                      stop=lambda: bool(holder.get("kind")))).strip()
        log.info("task #%s run: %s", r["id"], stats.line(_time.perf_counter() - started).replace("reply", "took"))
        if not holder.get("kind"):
            # a final message instead of an outcome tool: the backward-compatible implicit post
            if not text:
                raise EmptyReply("the task's answer was empty")
            holder["kind"], holder["text"] = "post", text
        outcome = Outcome(holder["kind"], holder.get("text", ""))
        if outcome.kind in ("post", "finish") and not outcome.text:
            raise EmptyReply(f"the task called {outcome.kind} with nothing to post")
        log.info("task #%s done (%s)", r["id"], outcome.kind)
        return outcome
