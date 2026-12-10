"""Failures carry safe, useful kinds in WARNING logs."""
import json
import logging
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
import openai
import pytest
from fakes import FakeSignal, make_msg

from sigbot.bot import Bot, failure_reply, post
from sigbot.memory import MemoryStore
from sigbot.providers import ProviderLLM
from sigbot.signal_client import SignalClient, SignalSendError
from sigbot.tools import ToolContext, ToolRegistry
from sigbot.tools.memory import memory_tools
from sigbot.voice import Audio

CTX = ToolContext("G==", "uuid-alice", "Alice", datetime(2026, 11, 30, tzinfo=ZoneInfo("Asia/Seoul")), is_group=True)


async def test_memory_error_kinds_are_logged_without_arguments(memory, caplog):
    memory.folder("G==", "Pals", is_group=True)
    tools = ToolRegistry(memory_tools(memory))
    secret_path = "../secret-private-path"
    cases = [
        ("memory_read", {"path": secret_path}, "invalid_path"),
        ("memory_read", {"path": "events/missing.md"}, "missing"),
        ("memory_write", {"path": "MEMORY.md", "operations": [{"op": "add", "text": ""}]}, "empty"),
        ("memory_write", {"path": "MEMORY.md", "operations": [{"op": "remove", "text": "not there"}]}, "no_match"),
        ("memory_write", {"path": "MEMORY.md", "operations": [{"op": "rename", "text": "x"}]}, "invalid_operation"),
        ("memory_write", {"path": "MEMORY.md", "operations": [{"op": "add", "text": "x" * 4000}]}, "over_cap"),
        ("memory_write", {"path": "days/2026-11-30.md", "operations": [{"op": "add", "text": "x"}]}, "journal_readonly"),
    ]
    with caplog.at_level(logging.DEBUG):
        for name, args, _ in cases:
            await tools.run(name, json.dumps(args), CTX)
        await tools.run("memory_write", '{"path":', CTX)

    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    for kind in ["invalid_path", "missing", "empty", "no_match", "invalid_operation", "over_cap", "journal_readonly", "bad_json"]:
        assert any(f"({kind})" in line for line in warnings), (kind, warnings)
    assert secret_path not in "\n".join(warnings)


def client_with(handler):
    http = httpx.AsyncClient(base_url="http://signal", transport=httpx.MockTransport(handler))
    return SignalClient(http, "+15555550100")


async def test_signal_send_logs_the_api_error_and_raises_a_typed_error(caplog):
    def handler(request):
        return httpx.Response(400, json={"error": "quote author is malformed"})

    with caplog.at_level(logging.WARNING), pytest.raises(SignalSendError) as raised:
        await client_with(handler).send("group.x", "hello")
    assert raised.value.status_code == 400 and raised.value.error == "quote author is malformed"
    assert "send failed 400: quote author is malformed" in caplog.text
    assert "hello" not in caplog.text


class RetrySignal(FakeSignal):
    def __init__(self, always=False):
        super().__init__()
        self.calls = []
        self.always = always

    async def send(self, recipient, text, *, quote=None, mentions=(), styled=True, attachments=()):
        self.calls.append((text, quote is not None, bool(list(attachments))))
        if self.always or quote is not None:
            raise SignalSendError(400, "bad quote")
        return await super().send(recipient, text, quote=quote, mentions=mentions, styled=styled,
                                  attachments=attachments)


async def test_send_400_retries_once_without_the_quote_and_the_reply_survives(cfg, store):
    async def echo(msg, chat, text):
        return "answer"

    signal = RetrySignal()
    await Bot(cfg, store, signal, echo).handle(make_msg(), "G==", "hi")
    assert signal.calls == [("answer", True, False), ("answer", False, False)]
    assert signal.sent[0][1] == "answer" and signal.sent[0][2] is None


class RefuseAnswerSignal(FakeSignal):
    def __init__(self):
        super().__init__()
        self.calls = []

    async def send(self, recipient, text, *, quote=None, mentions=(), styled=True, attachments=()):
        self.calls.append(text)
        if text == "answer":
            raise SignalSendError(400, "bad payload")
        return await super().send(recipient, text, quote=quote, mentions=mentions, styled=styled,
                                  attachments=attachments)


async def test_a_still_failing_reply_becomes_a_clear_signal_failure(cfg, store):
    async def echo(msg, chat, text):
        return "answer"

    signal = RefuseAnswerSignal()
    await Bot(cfg, store, signal, echo).handle(make_msg(), "G==", "hi")
    assert signal.calls[:2] == ["answer", "answer"]  # original plus the one retry without quote
    assert signal.sent[0][1] == "request failed: Signal refused the message (400)"


class RefuseAttachmentSignal(FakeSignal):
    def __init__(self):
        super().__init__()
        self.calls = []

    async def send(self, recipient, text, *, quote=None, mentions=(), styled=True, attachments=()):
        had_attachment = bool(list(attachments))
        self.calls.append((text, quote is not None, had_attachment))
        if had_attachment:
            raise SignalSendError(400, "bad attachment")
        return await super().send(recipient, text, quote=quote, mentions=mentions, styled=styled,
                                  attachments=attachments)


async def test_send_400_retries_without_the_attachment_too(cfg, store):
    signal = RefuseAttachmentSignal()
    audio = Audio(b"sound", "audio/mpeg", "reply.mp3")
    await post(signal, store, cfg, "group.x", "G==", "answer", attachment=audio)
    assert signal.calls == [("answer", False, True), ("answer", False, False)]
    assert signal.sent[0][1] == "answer" and signal.attachments == []


def test_failure_reason_for_signal_refusal():
    assert failure_reply(SignalSendError(400)) == "request failed: Signal refused the message (400)"


class FailingClient:
    def __init__(self, error):
        self.error = error
        from types import SimpleNamespace
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))
        self.audio = None

    async def create(self, **kwargs):
        raise self.error


def status_error(message):
    request = httpx.Request("POST", "https://llm.test/chat/completions")
    return openai.APIStatusError(
        "x", response=httpx.Response(400, request=request), body={"error": {"message": message}}
    )


async def test_llm_status_logs_provider_model_status_and_short_provider_message(cfg, caplog):
    cfg.providers = {"nim": {"base_url": "http://nim", "key_env": "K"}}
    llm = ProviderLLM(cfg, FailingClient(status_error("unused")), {"nim": FailingClient(status_error("blocked by policy"))})
    with caplog.at_level(logging.WARNING), pytest.raises(openai.APIStatusError):
        await llm.chat.completions.create(model="nim/nvidia/ultra", messages=[], max_tokens=1)
    assert "llm nim/nvidia/ultra failed (400): blocked by policy" in caplog.text


async def test_llm_status_logs_the_default_provider_host(cfg, caplog):
    llm = ProviderLLM(cfg, FailingClient(status_error("default provider broken")), {})
    with caplog.at_level(logging.WARNING), pytest.raises(openai.APIStatusError):
        await llm.chat.completions.create(model="test/model", messages=[], max_tokens=1)
    assert "llm llm/test/model failed (400): default provider broken" in caplog.text
