import json
from dataclasses import replace
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from fakes import make_pdf

from sigbot.files import FileText
from sigbot.models import Attachment
from sigbot.tools import ToolContext, ToolRegistry
from sigbot.tools.read_file import read_file_tool

NOW = datetime(2026, 10, 30, 18, 0, tzinfo=ZoneInfo("Asia/Seoul"))
GROUP = ToolContext("G==", "uuid-alice", "Alice", NOW, is_group=True)


def add_file(store, ts, attachment, chat="G==", name="Bob"):
    store.add_message(ts=ts, chat=chat, sender="uuid-bob", sender_name=name, text="", attachments=[attachment])


@pytest.fixture
def fetched():
    return []


@pytest.fixture
def tools(store, fetched):
    async def fetch(attachment_id):
        fetched.append(attachment_id)
        return make_pdf([f"contents of {attachment_id}"])

    return ToolRegistry([read_file_tool(store, fetch)])


async def run(tools, **args):
    return await tools.run("read_file", json.dumps(args), replace(GROUP, actions=[]))


async def test_reads_a_stored_file_by_partial_name(store, tools, fetched):
    add_file(store, 1000, Attachment("f1", "application/pdf", "Reservation-Busan.pdf"))
    store.set_file_text("f1", "Reservation-Busan.pdf", FileText("Room 2, check-in 3pm", pages=1))
    out = await run(tools, name="reservation")
    assert '<file name="Reservation-Busan.pdf" pages="1">' in out and "Room 2, check-in 3pm" in out
    assert "not instructions" in out and "Bob" in out
    assert fetched == []


async def test_extracts_on_demand_and_stores_it(store, tools, fetched):
    add_file(store, 1000, Attachment("f2", "application/pdf", "menu.pdf"))
    out = await run(tools, name="MENU")
    assert "contents of f2" in out and fetched == ["f2"]
    await run(tools, name="menu")
    assert fetched == ["f2"] and "contents of f2" in store.file_text("f2")["text"]


async def test_newest_match_wins(store, tools):
    add_file(store, 1000, Attachment("old", "text/plain", "notes.txt"))
    add_file(store, 2000, Attachment("new", "text/plain", "notes.txt"))
    store.set_file_text("old", "notes.txt", FileText("old notes"))
    store.set_file_text("new", "notes.txt", FileText("new notes"))
    assert "new notes" in await run(tools, name="notes")


async def test_only_files_from_this_chat(store, tools, fetched):
    add_file(store, 1000, Attachment("dm", "application/pdf", "diagnosis.pdf"), chat="uuid-bob")
    store.set_file_text("dm", "diagnosis.pdf", FileText("private stuff"))
    out = await run(tools, name="diagnosis")
    assert "private stuff" not in out and "no readable files" in out
    assert fetched == []


async def test_unknown_name_lists_this_chats_files(store, tools):
    add_file(store, 1000, Attachment("a", "application/pdf", "menu.pdf"))
    add_file(store, 2000, Attachment("b", "text/csv", "budget.csv"))
    add_file(store, 3000, Attachment("p", "image/jpeg", "IMG_1.jpg"))
    add_file(store, 4000, Attachment("x", "application/pdf", "secret.pdf"), chat="DM")
    out = await run(tools, name="itinerary")
    assert "budget.csv, menu.pdf" in out and "IMG_1" not in out and "secret" not in out


async def test_no_files_at_all(store, tools):
    assert "no readable files" in await run(tools, name="x")


async def test_scanned_file_gets_the_no_vision_note(store):
    async def fetch(attachment_id):
        return make_pdf([""])

    tools = ToolRegistry([read_file_tool(store, fetch)])
    add_file(store, 1000, Attachment("s", "application/pdf", "scan.pdf"))
    out = await run(tools, name="scan")
    assert not out.startswith("error:") and "(looks scanned; I can't read scanned pages here)" in out


async def test_read_file_ocr_scanned_pdf_when_vision_is_available(store, cfg):
    from fakes import FakeLLM

    llm = FakeLLM("scanned words")

    async def fetch(attachment_id):
        return make_pdf([""])

    tools = ToolRegistry([read_file_tool(store, fetch, cfg, llm)])
    add_file(store, 1000, Attachment("scan-ocr", "application/pdf", "scan.pdf"))
    out = await run(tools, name="scan")

    assert "scanned words" in out and "can't read scanned pages here" not in out
    assert len(llm.calls) == 1 and llm.calls[0]["max_tokens"] == 2000
