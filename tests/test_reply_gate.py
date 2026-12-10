import json

import httpx
import pytest

from sigbot.decisions import DecisionClient, decisions_url
from sigbot.reply_gate import ReplyGate

URL = "https://openrouter.ai/api/alpha/decisions"


def gate_with(handler, threshold=0.5, fallback_model="", thresholds=None, daily_cap=100):
    from fakes import make_cfg

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = DecisionClient(http, URL, "key")
    cfg = make_cfg()
    cfg.set("decider.reply_gate.model", "decider-a")
    cfg.set("decider.reply_gate.threshold", threshold)
    cfg.set("decider.reply_gate.fallback_model", fallback_model)
    cfg.set("decider.reply_gate.thresholds", thresholds or {})
    cfg.set("decider.reply_gate.daily_cap", daily_cap)
    return ReplyGate(client, cfg)


def answer(p):
    return lambda request: httpx.Response(200, json={"answers": {"q": {"type": "noul", "noul": p}}})


def test_decisions_url_sits_next_to_v1():
    assert decisions_url("https://openrouter.ai/api/v1") == URL
    assert decisions_url("https://openrouter.ai/api/v1/") == URL


async def test_request_shape():
    seen = {}

    def handler(request):
        seen["url"], seen["auth"] = str(request.url), request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return answer(0.9)(request)

    assert await gate_with(handler).should_answer("who had the rib eye?", "Chris", "me") is True
    assert seen["url"] == URL and seen["auth"] == "Bearer key"
    body = seen["body"]
    assert body["model"] == "decider-a"
    assert body["state"] == ['sigbot wrote: "who had the rib eye?"', 'Chris replied to that message: "me"']
    assert body["questions"]["q"]["type"] == "noul"


@pytest.mark.parametrize("p, expected", [(0.77, True), (0.5, True), (0.49, False), (0.07, False)])
async def test_threshold(p, expected):
    assert await gate_with(answer(p)).should_answer("x", "Chris", "y") is expected


FAIL_HANDLERS = [
    lambda r: httpx.Response(402, json={"error": {"message": "no credits"}}),
    lambda r: httpx.Response(200, json={"unexpected": True}),
    lambda r: (_ for _ in ()).throw(httpx.ConnectTimeout("slow")),
]


@pytest.mark.parametrize("handler", FAIL_HANDLERS)
async def test_a_failed_check_answers(handler, caplog):
    caplog.set_level("INFO")
    assert await gate_with(handler).should_answer("x", "Chris", "lol") is True
    assert "reason=all-models-failed" in caplog.text


async def test_fallback_model_is_asked_when_primary_fails():
    calls = []

    def handler(request):
        model = json.loads(request.content)["model"]
        calls.append(model)
        if model == "decider-a":
            return httpx.Response(503, json={"error": {"message": "down"}})
        return answer(0.1)(request)

    gate = gate_with(handler, fallback_model="decider-b")
    assert await gate.should_answer("x", "Chris", "lol") is False
    assert calls == ["decider-a", "decider-b"]


async def test_per_model_threshold_overrides_default():
    def handler(request):
        return answer(0.6)(request)

    gate = gate_with(handler, thresholds={"decider-a": 0.7})
    assert await gate.should_answer("x", "Chris", "y") is False


async def test_daily_cap_fails_open():
    def handler(request):
        return answer(0.0)(request)  # would always skip

    gate = gate_with(handler, daily_cap=2)
    assert await gate.should_answer("x", "Chris", "y") is False
    assert await gate.should_answer("x", "Chris", "y") is False
    assert await gate.should_answer("x", "Chris", "y") is True  # cap reached: fail open


async def test_long_texts_are_cut():
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        return answer(0.1)(request)

    await gate_with(handler).should_answer("a" * 5000, "Chris", "b" * 5000)
    assert all(len(s) < 1100 for s in seen["body"]["state"])


async def test_reply_text_is_not_logged(caplog):
    caplog.set_level("INFO")
    await gate_with(answer(0.8)).should_answer("x", "Chris", "my secret plan")
    assert "score=0.80" in caplog.text and "action=answer" in caplog.text and "secret" not in caplog.text


def test_decisions_exist_only_on_openrouter():
    from sigbot.decisions import is_openrouter

    assert decisions_url("http://localhost:11434/v1") == ""
    assert decisions_url("https://integrate.api.nvidia.com/v1") == ""
    assert decisions_url("https://openrouter.ai.example.com/api/v1") == ""  # a look-alike host
    assert is_openrouter("https://openrouter.ai/api/v1") and not is_openrouter("http://llm")


async def test_the_default_gate_answers_everything_without_a_call(caplog):
    from fakes import make_cfg

    calls = []

    def handler(request):
        calls.append(1)
        return answer(0.0)(request)

    cfg = make_cfg()
    assert cfg.get("decider.reply_gate.model") == "" and cfg.get("decider.reply_gate.thresholds") == {}
    caplog.set_level("INFO")
    gate = ReplyGate(DecisionClient(httpx.AsyncClient(transport=httpx.MockTransport(handler)), URL, "key"), cfg)
    assert await gate.should_answer("x", "Chris", "lol") is True
    assert not calls and gate._count == 0 and "decision" not in caplog.text  # no call, no cap count, no log


async def test_no_request_leaves_for_an_endpoint_without_the_decisions_api(caplog):
    from fakes import make_cfg

    calls = []

    def handler(request):
        calls.append(1)
        return answer(0.0)(request)

    cfg = make_cfg()  # LLM_BASE_URL http://llm — not OpenRouter
    cfg.set("decider.reply_gate.model", "decider-a")
    client = DecisionClient(httpx.AsyncClient(transport=httpx.MockTransport(handler)),
                            decisions_url(cfg.llm_base_url), "key")
    caplog.set_level("INFO")
    gate = ReplyGate(client, cfg)
    assert await gate.should_answer("x", "Chris", "lol") is True
    assert await client.noul("decider-a", ["x"], "q") is None
    assert not calls and gate._count == 0 and "decision" not in caplog.text


def test_startup_warns_once_when_deciders_are_configured_without_the_api():
    from fakes import make_cfg
    from sigbot.deciders import decider_active, startup_warning

    cfg = make_cfg()
    assert startup_warning(cfg) == ""  # nothing configured, nothing to warn about
    cfg.set("decider.reply_gate.model", "decider-a")
    cfg.set("decider.honesty.model", "decider-b")
    cfg.set("decider.honesty.mode", "shadow")
    warning = startup_warning(cfg)
    assert "reply_gate, honesty" in warning and "OpenRouter" in warning
    assert not decider_active(cfg, "reply_gate")
    cfg.llm_base_url = "https://openrouter.ai/api/v1"
    assert startup_warning(cfg) == "" and decider_active(cfg, "reply_gate")


async def test_question_and_state_use_the_configured_bot_name():
    from fakes import make_cfg

    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        return answer(0.9)(request)

    cfg = make_cfg(bot_name="Alfred")
    cfg.set("decider.reply_gate.model", "decider-a")
    gate = ReplyGate(DecisionClient(httpx.AsyncClient(transport=httpx.MockTransport(handler)), URL, "key"), cfg)
    await gate.should_answer("who had the rib eye?", "Chris", "me")
    assert seen["body"]["state"][0] == 'Alfred wrote: "who had the rib eye?"'
    instructions = seen["body"]["questions"]["q"]["instructions"]
    assert "Should Alfred" in instructions and "sigbot" not in instructions
