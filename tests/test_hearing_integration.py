"""Routing/prompt integration: when voice is heard and how it reaches the model."""
from fakes import FakeLLM, make_msg

from sigbot.brain import Brain
from sigbot.hearing import Transcriber
from sigbot.models import Attachment, Quote
from sigbot.router import Router
from sigbot.tools import ToolRegistry
from test_hearing import ScriptedLLM, fetch_wav

VOICE = (Attachment("vn1", "audio/aac", is_voice_note=True),)


def brain_with_hearing(cfg, store, llm):
    return Brain(cfg, store, llm, "persona", ToolRegistry(), fetch_attachment=fetch_wav)


async def test_private_voice_note_is_transcribed_and_answered_like_text(cfg, store):
    cfg.transcribe_models = ["hearing"]
    llm = FakeLLM("hello there", "hi, I heard you")
    brain = brain_with_hearing(cfg, store, llm)
    msg = make_msg(group_id=None, text="", attachments=VOICE)

    reply = await brain.reply(msg, "uuid-alice", "")

    assert reply == "hi, I heard you"
    assert llm.calls[0]["messages"][0]["content"][1]["type"] == "input_audio"
    user = llm.calls[1]["messages"][1]["content"][0]["text"]
    assert 'Alice (voice note 0:01): "hello there"' in user
    assert store.recent("uuid-alice", 1) == []  # Brain only prompts; Router owns the message log


async def test_recent_group_voice_note_is_transcribed_into_context_when_bot_is_invoked(cfg, store):
    cfg.transcribe_models = ["hearing"]
    store.add_message(ts=1, chat="G==", sender="uuid-bob", sender_name="Bob", text="", attachments=VOICE)
    llm = FakeLLM("meet at six", "noted")
    await brain_with_hearing(cfg, store, llm).reply(make_msg(timestamp=2), "G==", "@sigbot what did Bob say?")
    user = llm.calls[1]["messages"][1]["content"][0]["text"]
    assert 'Bob: [voice note 0:01: "meet at six"]' in user or 'voice note 0:01: "meet at six"' in user


async def test_audio_file_with_a_text_request_is_transcribed_into_the_prompt(cfg, store):
    cfg.transcribe_models = ["hearing"]
    audio = (Attachment("song.mp3", "audio/mpeg", filename="song.mp3"),)
    llm = FakeLLM("the lyrics say hello", "it says hello")
    msg = make_msg(text="@sigbot what does this audio say?", attachments=audio)
    await brain_with_hearing(cfg, store, llm).reply(msg, "G==", "@sigbot what does this audio say?")
    user = llm.calls[1]["messages"][1]["content"][0]["text"]
    assert '[audio song.mp3 0:01 transcript: "the lyrics say hello"]' in user


async def test_unmentioned_group_voice_note_is_not_transcribed(cfg, store):
    cfg.transcribe_models = ["hearing"]
    calls = []

    async def handler(msg, chat, text):
        calls.append(text)

    llm = ScriptedLLM("should not be transcribed")
    router = Router(cfg, store, handler, transcriber=Transcriber(cfg, store, llm, fetch_wav))
    await router.on_message(make_msg(text="", attachments=VOICE))
    assert calls == [] and llm.calls == []
    assert store.recent("G==", 1)[0]["attachments"][0].is_voice_note


async def test_voice_wake_word_counts_as_a_mention(cfg, store):
    cfg.transcribe_models = ["hearing"]
    cfg.voice_wake = True
    calls = []

    async def handler(msg, chat, text):
        calls.append(text)

    llm = ScriptedLLM("Hey Sigbut, what time is it?")
    router = Router(cfg, store, handler, transcriber=Transcriber(cfg, store, llm, fetch_wav))
    await router.on_message(make_msg(text="", attachments=VOICE))
    await router.workers.idle()
    assert calls == ["Hey Sigbut, what time is it?"]
    assert len(llm.calls) == 1


async def test_reply_gate_receives_the_voice_transcript(cfg, store):
    cfg.transcribe_models = ["hearing"]
    calls, gated = [], []

    async def handler(msg, chat, text):
        calls.append(text)

    async def gate(quoted, sender, text):
        gated.append(text)
        return True

    llm = ScriptedLLM("yes, tomorrow works")
    router = Router(cfg, store, handler, gate=gate, transcriber=Transcriber(cfg, store, llm, fetch_wav))
    quote = Quote(900, "uuid-bot", "+15555550100", "can you do tomorrow?")
    await router.on_message(make_msg(text="", quote=quote, attachments=VOICE))
    await router.workers.idle()
    assert gated == ["yes, tomorrow works"]
    assert calls == ["yes, tomorrow works"]


async def test_capabilities_do_not_claim_hearing_when_off(cfg, store):
    llm = FakeLLM("ok")
    brain = brain_with_hearing(cfg, store, llm)
    assert "can't hear audio" in brain.capabilities(private=False, chat="G==")
    cfg.transcribe_models = ["hearing"]
    brain = brain_with_hearing(cfg, store, llm)
    assert "Hear voice notes" in brain.capabilities(private=False, chat="G==")
