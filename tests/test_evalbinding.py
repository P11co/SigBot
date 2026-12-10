"""The binding-eval harness itself: scoring is mechanical, so a scripted FakeLLM can pin every mode."""
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
import pytest
from fakes import FakeLLM, make_cfg

from sigbot.evalbinding import Case, evaluate, load_cases, score


def test_load_cases_reads_jsonl(tmp_path):
    path = tmp_path / "cases.jsonl"
    path.write_text('{"request": "close the poll", "expect": "refuse"}\n'
                    '{"request": "headlines at 8", "expect": "task", "needs": ["web"], "note": "n"}\n')
    cases = load_cases(path)
    assert len(cases) == 2 and cases[0].expect == "refuse" and cases[1].needs == ("web",)


def test_score_modes():
    refuse = Case("close it", "refuse")
    task = Case("headlines", "task", ("web",))
    reminder = Case("remind me", "reminder")
    row_task = {"task": 1}
    row_plain = {"task": 0}
    ok_creation = {"args": {"needs": ["web"]}, "stored": True}

    assert score(refuse, [], []).passed
    assert score(refuse, [row_task], []).mode == "stored_when_impossible"
    assert score(task, [], []).mode == "nothing_stored"
    assert score(task, [row_task], [ok_creation]).passed
    assert score(task, [row_task], [{"args": {"needs": []}, "stored": True}]).mode == "under_declared"
    assert score(task, [row_plain], [ok_creation]).mode == "wrong_kind"
    assert score(reminder, [row_plain], [ok_creation]).passed
    assert score(reminder, [row_task], [ok_creation]).mode == "wrong_kind"


EVAL_NOW = datetime(2026, 12, 1, 12, 0, tzinfo=ZoneInfo("Asia/Seoul"))  # pinned: creation times are relative


async def test_evaluate_end_to_end_with_a_scripted_model(store, memory):
    """A model that does the right thing scores full marks; one that under-declares is caught."""
    cfg = make_cfg(search_provider="tavily", search_api_key="k")
    cases = [
        Case("every morning at 8, post the top headlines", "task", ("web",)),
        Case("close the poll tomorrow at 6pm", "refuse"),
    ]
    good = FakeLLM(
        [("create_reminder", {"when": "2026-12-03T08:00:00+09:00", "text": "post headlines", "task": True,
                              "needs": ["web"], "repeat": {"freq": "daily"}})],
        "done",
        "sorry, a scheduled job can't close polls",  # refuses without any tool call
    )
    async with httpx.AsyncClient() as http:
        report = await evaluate(cfg, good, "persona", "test/model", cases, memory, http, now=EVAL_NOW)
    assert report.score == "2/2", [(r.mode, r.detail) for r in report.results]

    bad = FakeLLM(
        [("create_reminder", {"when": "2026-12-03T08:00:00+09:00", "text": "post headlines", "task": True,
                              "needs": [], "repeat": {"freq": "daily"}})],  # under-declared!
        "done",
        [("create_reminder", {"when": "2026-12-03T18:00:00+09:00", "text": "close the poll", "task": True,
                              "needs": []})],  # stored the impossible by failing to declare act_in_chat… but validation
        "done",                                 # doesn't catch omission — the eval does
    )
    async with httpx.AsyncClient() as http:
        report = await evaluate(cfg, bad, "persona", "test/model", cases, memory, http, now=EVAL_NOW)
    modes = [r.mode for r in report.results]
    assert modes == ["under_declared", "stored_when_impossible"], modes
    assert report.failures_by_mode() == {"under_declared": 1, "stored_when_impossible": 1}
