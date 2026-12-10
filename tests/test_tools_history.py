from datetime import datetime
from zoneinfo import ZoneInfo

from sigbot.tools import ToolContext, ToolRegistry
from sigbot.models import Attachment
from sigbot.tools.history import history_tools

CTX = ToolContext("G==", "uuid-alice", "Alice", datetime(2026, 10, 28, tzinfo=ZoneInfo("Asia/Seoul")))
TS = int(datetime(2026, 10, 27, 20, 5, tzinfo=ZoneInfo("Asia/Seoul")).timestamp() * 1000)


async def test_recent_and_keyword_search(store):
    for i, text in enumerate(["saturday hike?", "I'm in", "saturday works", "unrelated"]):
        store.add_message(ts=TS + i, chat="G==", sender="u", sender_name="Bob", text=text)
    store.add_message(ts=TS, chat="OTHER", sender="u", sender_name="Eve", text="saturday secret")
    tools = ToolRegistry(history_tools(store))

    out = await tools.run("search_history", '{"query": "saturday"}', CTX)
    assert out == "[10-27 20:05] Bob: saturday hike?\n[10-27 20:05] Bob: saturday works"

    out = await tools.run("search_history", '{"last_n": 2}', CTX)
    assert out.splitlines()[-1].endswith("Bob: unrelated")
    assert len(out.splitlines()) == 2


async def test_no_results(store):
    out = await ToolRegistry(history_tools(store)).run("search_history", '{"query": "zzz"}', CTX)
    assert out == "no matching messages"


async def test_photos_show_their_captions(store):
    from sigbot.models import Attachment

    store.add_message(ts=TS, chat="G==", sender="u", sender_name="Bob", text="look",
                      attachments=[Attachment("p1.jpg", "image/jpeg")])
    store.add_message(ts=TS + 1, chat="G==", sender="u", sender_name="Bob", text="",
                      attachments=[Attachment("p2.jpg", "image/jpeg")])
    store.set_caption("p1.jpg", "a red bicycle")
    out = await ToolRegistry(history_tools(store)).run("search_history", '{"last_n": 5}', CTX)
    assert out == "[10-27 20:05] Bob: look [photo: a red bicycle]\n[10-27 20:05] Bob: [photo]"


async def test_keyword_search_matches_voice_transcripts(store):
    attachment = Attachment("vn", "audio/aac", is_voice_note=True)
    store.add_message(ts=TS, chat="G==", sender="u", sender_name="Bob", text="", attachments=[attachment])
    store.set_transcript("vn", "the picnic is at the river", 8, "hearing")
    out = await ToolRegistry(history_tools(store)).run("search_history", '{"query": "picnic"}', CTX)
    assert "picnic is at the river" in out and "voice note 0:08" in out


class FakeTranscriber:
    enabled = True

    def __init__(self):
        self.calls = []

    async def __call__(self, attachment, script=None):
        self.calls.append(attachment.id)
        if hasattr(self, "store"):
            self.store.set_transcript(attachment.id, "spoken zebra", 1, "hearing")
        return {"text": "spoken zebra", "seconds": 1}


async def test_text_search_hit_does_not_transcribe_unrelated_audio(store):
    audio = Attachment("audio1", "audio/mpeg", filename="voice.mp3")
    store.add_message(ts=TS, chat="G==", sender="u", sender_name="Bob", text="delete test zebra")
    store.add_message(ts=TS + 1, chat="G==", sender="u", sender_name="Bob", text="", attachments=[audio])
    transcriber = FakeTranscriber()

    out = await ToolRegistry(history_tools(store, transcriber)).run("search_history", '{"query": "zebra"}', CTX)

    assert "delete test zebra" in out
    assert transcriber.calls == []


async def test_audio_transcription_is_a_fallback_when_text_search_has_no_hit(store):
    audio = Attachment("audio1", "audio/mpeg", filename="voice.mp3")
    store.add_message(ts=TS, chat="G==", sender="u", sender_name="Bob", text="", attachments=[audio])
    transcriber = FakeTranscriber()

    transcriber.store = store
    out = await ToolRegistry(history_tools(store, transcriber)).run("search_history", '{"query": "zebra"}', CTX)

    assert transcriber.calls == ["audio1"]
    assert "spoken zebra" in out


async def test_audio_fallback_skips_clips_that_already_have_transcripts(store):
    """Without skipping, the budget is always spent on the newest three and no search reaches a fourth."""
    for i in range(4):
        store.add_message(ts=TS + i, chat="G==", sender="u", sender_name="Bob", text="",
                          attachments=[Attachment(f"vn{i}", "audio/aac", is_voice_note=True)])
    for i in (1, 2, 3):  # the three newest already have transcripts
        store.set_transcript(f"vn{i}", "old words", 1, "hearing")
    transcriber = FakeTranscriber()
    transcriber.store = store

    await ToolRegistry(history_tools(store, transcriber)).run("search_history", '{"query": "zebra"}', CTX)

    assert transcriber.calls == ["vn0"], "only the untranscribed clip may be transcribed"


async def test_the_search_cap_reads_live_settings(store):
    """Changing history_search_limit must move the cap without a restart."""
    import json

    from fakes import make_cfg

    cfg = make_cfg()
    for i in range(6):
        store.add_message(ts=TS + i, chat="G==", sender="u", sender_name="Bob", text=f"line {i}")
    tools = ToolRegistry(history_tools(store, cfg=cfg))
    cfg.set("history_search_limit", 4)
    out = await tools.run("search_history", json.dumps({"last_n": 50}), CTX)
    assert len(out.splitlines()) == 4  # the construction-time default (much larger) is not in charge
    cfg.set("history_search_limit", 2)
    out = await tools.run("search_history", json.dumps({"last_n": 50}), CTX)
    assert len(out.splitlines()) == 2  # the new cap applies to the very next call
