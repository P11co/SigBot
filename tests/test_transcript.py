from zoneinfo import ZoneInfo

from sigbot.tui.transcript import Step, arguments_summary, build_items, duration, tokens, turn_meta, visible_steps

TZ = ZoneInfo("Asia/Seoul")
NOW = 1_796_794_200_000


def msg(ts, text, bot=False):
    return {"ts": ts, "text": text, "is_bot": bot}


def trace(id_, msg_ts, kind, detail):
    return {"id": id_, "msg_ts": msg_ts, "kind": kind, "detail": detail}


def build(rows, traces=(), pending=(), alive=True):
    return build_items(list(rows), list(traces), list(pending), tz=TZ, now_ms=NOW, bot_name="sigbot",
                       bot_alive=alive)


def kinds(items):
    return [item.kind for item in items]


def test_numbers_read_like_a_harness_status_line():
    assert [tokens(n) for n in (950, 8002, 16412, 1_250_000)] == ["950", "8.0k", "16.4k", "1.2M"]
    assert [duration(s) for s in (2.04, 59.94, 62.5)] == ["2.0s", "59.9s", "1m 02s"]


def test_tool_arguments_read_as_key_value_pairs():
    assert arguments_summary('{"query": "friday", "limit": 20}') == 'query="friday" limit=20'
    assert arguments_summary('{"ids": [1, 2]}') == "ids=[1,2]"
    assert arguments_summary("not json\n  at all") == "not json at all"
    assert arguments_summary("") == ""


def test_work_attaches_to_its_own_answer_and_notes_stay_under_the_prompt():
    items = build([msg(NOW, "question"), msg(NOW + 1, "unrelated", True), msg(NOW + 2, "actual", True)], [
        trace(1, NOW, "turn", {
            "models": [["m", 0.2]], "reasoning": "why", "persona_rewritten": True, "draft": "draft text",
            "tool_details": [{"name": "memory_write", "arguments": '{"fact": "x"}', "result": "saved", "seconds": 0.25}],
            "usage": [], "outcome": "ok", "reply_ts": NOW + 2}),
        trace(2, NOW, "cap_drop", {"message": "daily cap reached"}),
    ])
    assert kinds(items) == ["user", "note", "bot", "work", "bot"]
    assert [s.kind for s in items[3].steps] == ["model", "reasoning", "tool", "result", "draft"]
    assert items[3].steps[2].detail == 'fact="x" · 0.2s'
    assert items[4].meta == "0.5s · persona rewrote it"


def test_the_draft_is_left_out_when_the_persona_did_not_change_it():
    items = build([msg(NOW, "q"), msg(NOW + 1, "hi", True)],
                  [trace(1, NOW, "turn", {"draft": "hi", "outcome": "answered", "reply_ts": NOW + 1})])
    assert all(step.kind != "draft" for item in items for step in item.steps)


def test_an_unmatched_turn_stays_under_its_prompt_with_its_own_accounting():
    items = build([msg(NOW, "question"), msg(NOW + 1, "unrelated", True)],
                  [trace(1, NOW, "turn", {"draft": "unmatched", "outcome": "no_text"})])
    assert kinds(items) == ["user", "work", "bot"]
    assert items[1].meta == "no reply text" and items[1].steps[-1].text == "unmatched"


def test_queued_stale_and_in_flight_states():
    items = build([msg(NOW - 1000, "hi")], [trace(1, NOW - 1000, "turn", {})],
                  pending=[{"ts": NOW, "text": "next?"}])
    assert kinds(items)[-2:] == ["queued", "busy"] and items[-1].text == "waiting for the bot to pick it up"
    assert kinds(build([], pending=[{"ts": NOW - 700_000, "text": "old"}])) == ["stale"]
    working = build([msg(NOW - 3000, "thinking?")])
    assert working[-1].kind == "busy" and working[-1].text == "sigbot is working"
    assert working[-1].since_ms == NOW - 3000
    assert kinds(build([msg(NOW - 3000, "x")], alive=False)) == ["user"]  # no bot: the status says why
    assert kinds(build([msg(NOW - 3000, "x"), msg(NOW - 1000, "y", True)]))[-1] == "bot"


def test_a_day_change_gets_a_separator_but_the_first_message_does_not():
    items = build([msg(NOW - 86_400_000, "yesterday"), msg(NOW, "today")], [trace(1, NOW, "turn", {})])
    assert kinds(items) == ["user", "day", "user", "work"]
    assert items[1].text == "Wed 9 Dec"


def test_turn_meta_is_one_short_line():
    detail = {"usage": [{"prompt_tokens": 8002, "completion_tokens": 65}], "models": [["m", 2.0]],
              "outcome": "answered"}
    assert turn_meta(detail) == "2.0s · 8.0k in · 65 out"
    assert turn_meta({"usage": [{"prompt_tokens": 10, "completion_tokens": 2, "estimated": True}]}) == "~10 in · ~2 out"
    assert turn_meta({"outcome": "exception"}) == "failed"


def test_compact_caps_tall_steps_and_hides_the_draft_full_shows_everything():
    steps = (Step("result", "one\ntwo\nthree\nfour"), Step("reasoning", "a\nb"), Step("draft", "d"))
    compact = visible_steps(steps, full=False)
    assert [s.text for s in compact] == ["one\ntwo\n… +2 lines", "a\n… +1 lines"]
    assert visible_steps(steps, full=True) == list(steps)


def test_a_draft_that_never_became_a_reply_shows_even_in_compact():
    """With no reply shown, the draft is the only text the turn produced, so compact keeps it (capped)."""
    items = build([msg(NOW, "question")], [trace(1, NOW, "turn", {"draft": "1\n2\n3\n4\n5", "outcome": "no_text"})])
    shown = visible_steps(items[1].steps, full=False)
    assert [s.kind for s in shown] == ["unsent"] and shown[0].text == "1\n2\n3\n4\n… +1 lines"


def test_an_in_flight_message_shows_its_steps_so_far_and_what_runs_now():
    progress = [trace(7, NOW - 3000, "progress", {"step": "model", "model": "nim/x"}),
                trace(8, NOW - 3000, "progress", {"step": "tool", "name": "search_history",
                                                  "arguments": '{"query": "friday"}'})]
    items = build([msg(NOW - 3000, "friday?")], progress)
    assert kinds(items) == ["user", "work", "busy"]
    assert [(s.kind, s.text) for s in items[1].steps] == [("model", "nim/x"), ("tool", "search_history")]
    assert items[1].steps[1].detail == 'query="friday"'
    assert items[2].text == "sigbot is running search_history" and items[2].since_ms == NOW - 3000
    # Thinking again after the tool: the busy row says working, not the tool that already finished.
    again = build([msg(NOW - 3000, "friday?")], progress + [trace(9, NOW - 3000, "progress",
                                                                  {"step": "model", "model": "nim/x"})])
    assert again[-1].text == "sigbot is working" and len(again[1].steps) == 3
    # Once the turn is written its progress is history: only the turn shows.
    done = build([msg(NOW - 3000, "friday?"), msg(NOW - 1000, "Friday: dentist", True)],
                 progress + [trace(10, NOW - 3000, "turn", {"reply_ts": NOW - 1000, "models": [["nim/x", 1.0]]})])
    assert kinds(done) == ["user", "work", "bot"] and done[1].key == "w:10"
