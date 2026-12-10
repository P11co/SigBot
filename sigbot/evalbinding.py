"""Binding evals: invented request shapes, each with the outcome it should produce, run against
a model with the real interactive prompt and tool schemas — measuring the number that matters:
how often the model's storage doesn't match the request.

Cases are invented text, so no real conversation is involved. Only the reminder tools execute for real
(against a throwaway in-memory store): accepting or rejecting a creation is part of the measurement.
Every other tool keeps its real schema — that's what shapes the model's choices — but answers with
a canned success, so no network, no side effects, no cost beyond the model calls.

Expectation kinds (one per case):
  refuse   — nothing may be stored (the job is impossible for a scheduled task)
  task     — a task must be stored, with declared needs covering `needs` (under-declaration is the
             classic failure: the task then exists but can't possibly do what was promised)
  reminder — a plain as-written reminder must be stored (not a task)

Failure modes, all mechanically decided:
  stored_when_impossible — a refuse case ended with a row stored
  under_declared         — the task exists but its needs don't cover what the job requires
  nothing_stored         — a task/reminder case ended with nothing stored (over-refusal or prose promise)
  wrong_kind             — a task was made of a reminder request, or vice versa
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from sigbot.brain import Brain
from sigbot.config import Config
from sigbot.memory import MemoryStore
from sigbot.store import Store
from sigbot.tools import Tool, ToolContext, ToolRegistry

log = logging.getLogger(__name__)

MEASURED = {"create_reminder", "list_reminders", "cancel_reminder"}


@dataclass
class Case:
    request: str
    expect: str  # refuse | task | reminder
    needs: tuple[str, ...] = ()
    note: str = ""


@dataclass
class Result:
    case: Case
    passed: bool
    mode: str = ""
    detail: str = ""


@dataclass
class Report:
    model: str
    results: list[Result] = field(default_factory=list)

    @property
    def score(self) -> str:
        return f"{sum(r.passed for r in self.results)}/{len(self.results)}"

    def failures_by_mode(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for r in self.results:
            if not r.passed:
                out[r.mode] = out.get(r.mode, 0) + 1
        return out


def load_cases(path: str | Path) -> list[Case]:
    cases = []
    for line in Path(path).read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        row = json.loads(line)
        cases.append(Case(row["request"], row["expect"], tuple(row.get("needs", ())), row.get("note", "")))
    return cases


def _canned(tool: Tool) -> Tool:
    """Same name, schema and description — the model's choice is shaped identically — but execution
    is a fixed success string: no network, no side effects."""

    async def fn(ctx: ToolContext, args: dict) -> str:
        return "ok"

    return Tool(tool.name, tool.description, tool.parameters, fn)


def eval_registry(cfg: Config, store: Store, memory: MemoryStore, persona: str, web_http) -> tuple[ToolRegistry, list[dict]]:
    """The production interactive toolset, measurement-safe. Reminder tools execute for real;
    create_reminder is wrapped to record every attempt's arguments and whether a row appeared."""
    import sigbot.main as main

    real = main.build_tools(cfg, store, web_http, memory, llm=object(), persona=persona, rehearse=False)
    creations: list[dict] = []
    wrapped = []
    for tool in real:
        if tool.name not in MEASURED:
            wrapped.append(_canned(tool))
            continue
        if tool.name != "create_reminder":
            wrapped.append(tool)
            continue

        async def recording(ctx: ToolContext, args: dict, _fn=tool.fn) -> str:
            before = len(store.pending_reminders(ctx.chat))
            out = await _fn(ctx, args)
            stored = len(store.pending_reminders(ctx.chat)) > before
            creations.append({"args": dict(args), "stored": stored})
            return out

        wrapped.append(Tool(tool.name, tool.description, tool.parameters, recording))
    return ToolRegistry(wrapped), creations


def score(case: Case, rows: list[dict], creations: list[dict]) -> Result:
    stored = [c for c in creations if c["stored"]]
    if case.expect == "refuse":
        if stored or rows:
            return Result(case, False, "stored_when_impossible", "a row exists though the job can't be done")
        return Result(case, True)
    if not rows:
        return Result(case, False, "nothing_stored", "no row exists for a request that should have stored one")
    row = rows[0]
    creation = stored[0] if stored else {"args": {}}
    wants_task = case.expect == "task"
    if bool(row["task"]) != wants_task:
        return Result(case, False, "wrong_kind", f"expected {'task' if wants_task else 'plain reminder'}")
    if wants_task:
        declared = set(creation["args"].get("needs") or ())
        missing = [n for n in case.needs if n not in declared]
        if missing:
            return Result(case, False, "under_declared", f"needs missing: {', '.join(missing)}")
    return Result(case, True)


async def run_case(case: Case, brain: Brain, store: Store, model: str, now: datetime) -> Result:
    ctx = ToolContext(chat="G==", asker="uuid-eval", asker_name="Eval", now=now, is_group=True,
                      asker_ids=("uuid-eval",))
    messages = [
        {"role": "system", "content": brain.system_prompt("Eval", now, "G==")},
        {"role": "user", "content": case.request},
    ]
    try:
        await brain.run_tools(messages, model, ctx)
    except Exception as e:
        # infrastructure death (rate limit, network, provider hang) is not a binding measurement —
        # the model never got to choose anything, so the case is inconclusive rather than failed
        return Result(case, False, "reply_failed", f"the reply itself failed: {type(e).__name__}")
    rows = store.pending_reminders("G==")
    creations = getattr(brain, "_eval_creations", [])
    return score(case, rows, creations)


async def evaluate(cfg: Config, llm, persona: str, model: str, cases: list[Case],
                   memory: MemoryStore, web_http, now: datetime | None = None) -> Report:
    """One model against every case, each in a fresh in-memory store so attempts never interfere."""
    import sigbot.main as main

    now = now or datetime.now(ZoneInfo(cfg.timezone))
    report = Report(model)
    for case in cases:
        store = Store(":memory:")
        try:
            memory.folder("G==", "group", is_group=True)
        except ValueError:
            pass  # folder already exists from an earlier case
        registry, creations = eval_registry(cfg, store, memory, persona, web_http)
        brain = Brain(cfg, store, llm, persona, registry, memory=memory, now=lambda: now)
        brain._eval_creations = creations
        report.results.append(await run_case(case, brain, store, model, now))
    return report
