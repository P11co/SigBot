"""Audio normalization, transcription fallback/cache/caps and wake words."""
import io
import math
import struct
import wave
from types import SimpleNamespace

import av
import pytest

from sigbot.hearing import Transcriber, convert_audio, edit_distance, to_wav, wake_match
from sigbot.models import Attachment


def wav_bytes(seconds=1.0, rate=16000):
    samples = int(seconds * rate)
    pcm = b"".join(struct.pack("<h", int(8000 * math.sin(2 * math.pi * 440 * i / rate))) for i in range(samples))
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return out.getvalue()


def aac_bytes(seconds=1.0, rate=16000):
    outbuf = io.BytesIO()
    out = av.open(outbuf, "w", "mp4")
    stream = out.add_stream("aac", rate=rate)
    stream.layout = "mono"
    total = int(seconds * rate)
    written = 0
    while written < total:
        n = min(1024, total - written)
        pcm = b"".join(
            struct.pack("<h", int(8000 * math.sin(2 * math.pi * 440 * (written + i) / rate))) for i in range(n)
        )
        frame = av.AudioFrame(samples=n, format="s16", layout="mono")
        frame.planes[0].update(pcm)
        frame.sample_rate = rate
        for packet in stream.encode(frame):
            out.mux(packet)
        written += n
    for packet in stream.encode():
        out.mux(packet)
    out.close()
    return outbuf.getvalue()


def test_to_wav_decodes_aac_to_16khz_mono_wav():
    converted = convert_audio(aac_bytes(seconds=3.0))
    assert converted.seconds > 0
    assert not converted.truncated
    with wave.open(io.BytesIO(converted.wav), "rb") as wav:
        assert wav.getframerate() == 16000
        assert wav.getnchannels() == 1
        assert wav.getsampwidth() == 2
        # Resampled planes carry alignment padding; keeping it would spread zero-runs through the audio
        # and inflate the duration (3.0 s came out as 3.9 s). AAC encoder priming costs a frame or two,
        # so allow tolerance, but nowhere near the padding's inflation.
        duration = wav.getnframes() / 16000
        assert duration == pytest.approx(3.0, abs=0.2)
        assert b"\x00" * 200 not in wav.readframes(wav.getnframes())[1600:-1600]  # no zero-runs inside
    assert to_wav(aac_bytes()).startswith(b"RIFF")


def test_audio_over_five_minutes_is_cut():
    converted = convert_audio(wav_bytes(seconds=301))
    assert converted.truncated
    with wave.open(io.BytesIO(converted.wav), "rb") as wav:
        assert wav.getnframes() == 300 * 16000


def test_wake_word_allows_small_mishearings_but_not_common_words():
    assert edit_distance("sigbot", "sigbut") == 1
    assert edit_distance("sigbot", "shigabot") == 2
    assert wake_match("Hey Sigbut, remind us", ["sigbot"])
    assert wake_match("Shigabot, remind us", ["sigbot"])
    assert wake_match("시그봇, 알려줘", ["sigbot", "시그봇"])
    assert not wake_match("Hey Sigma, remind us", ["sigbot"])
    assert not wake_match("signal is working", ["sigbot"])
    assert not wake_match("bigshot energy", ["sigbot"])


class ScriptedLLM:
    def __init__(self, *items):
        self.items = list(items)
        self.calls = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        item = self.items.pop(0)
        if isinstance(item, Exception):
            raise item
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=item))])


async def fetch_wav(attachment_id):
    return wav_bytes()


async def test_transcriber_tries_the_next_model_after_an_exception(cfg, store):
    cfg.transcribe_models = ["bad", "good"]
    llm = ScriptedLLM(RuntimeError("down"), "hello there")
    transcriber = Transcriber(cfg, store, llm, fetch_wav)
    row = await transcriber(Attachment("a1", "audio/aac", is_voice_note=True))
    assert row["text"] == "hello there" and row["model"] == "good"
    assert [c["model"] for c in llm.calls] == ["bad", "good"]
    assert llm.calls[0]["messages"][0]["content"][1]["input_audio"]["format"] == "wav"
    assert llm.calls[0]["extra_body"] == {"reasoning": {"enabled": False}}
    assert llm.calls[0]["max_tokens"] == 1500


async def test_a_romanized_transcript_falls_back_and_is_marked_if_best(cfg, store):
    cfg.transcribe_models = ["romanizes"]
    llm = ScriptedLLM("shigabot community tanya gershi")
    row = await Transcriber(cfg, store, llm, fetch_wav)(
        Attachment("a2", "audio/aac", is_voice_note=True), script="CYRILLIC"
    )
    assert row["text"].endswith("(might be misheard)")


async def test_a_transcript_in_the_expected_script_is_kept_from_the_next_model(cfg, store):
    cfg.transcribe_models = ["romanizes", "good"]
    llm = ScriptedLLM("privet kak dela segodnya", "привет как дела сегодня")
    row = await Transcriber(cfg, store, llm, fetch_wav)(
        Attachment("a3", "audio/aac", is_voice_note=True), script="CYRILLIC"
    )
    assert row["text"] == "привет как дела сегодня" and row["model"] == "good"


@pytest.mark.parametrize("texts, script", [
    (["привет, как дела?"], "CYRILLIC"),
    (["", "مرحبا كيف حالك"], "ARABIC"),
    (["내일 뭐해?"], "HANGUL"),
    (["see you at 5", "ok"], None),           # Latin-script chat: no expectation
    (["ok", "👍", ""], None),                   # no letters (beyond Latin) at all
    ([], None),
    (["γεια", "hello there everyone, see you later"], None),  # a stray word doesn't outweigh the chat
    (["Ｔｏｋｙｏ"], None),                     # fullwidth Latin is still Latin
])
def test_dominant_script(texts, script):
    from sigbot.hearing import dominant_script
    assert dominant_script(*texts) == script


@pytest.mark.parametrize("transcript, script, expected", [
    ("", None, True),
    ("   ", "CYRILLIC", True),
    ("privet kak dela", "CYRILLIC", True),        # three words, none in the chat's script
    ("ok privet", "CYRILLIC", False),             # too short to judge
    ("ну okay давай", "CYRILLIC", False),         # mixed is fine
    ("see you at five", None, False),             # no expectation
    ("annyeong haseyo yeoreobun", "HANGUL", True),
])
def test_suspicious(transcript, script, expected):
    from sigbot.hearing import suspicious
    assert suspicious(transcript, script) is expected


async def test_transcript_cache_hit_makes_no_llm_call(cfg, store):
    cfg.transcribe_models = ["good"]
    llm = ScriptedLLM("cached words")
    transcriber = Transcriber(cfg, store, llm, fetch_wav)
    attachment = Attachment("same", "audio/aac", is_voice_note=True)
    first = await transcriber(attachment)
    second = await transcriber(attachment)
    assert first == second and len(llm.calls) == 1


async def test_transcribe_daily_cap(cfg, store):
    cfg.transcribe_models = ["good"]
    cfg.transcribe_daily_cap = 1
    llm = ScriptedLLM("one", "two")
    transcriber = Transcriber(cfg, store, llm, fetch_wav)
    assert await transcriber(Attachment("one", "audio/aac", is_voice_note=True)) is not None
    assert await transcriber(Attachment("two", "audio/aac", is_voice_note=True)) is None
    assert len(llm.calls) == 1


async def test_hearing_off_leaves_voice_notes_untranscribed(cfg, store):
    llm = ScriptedLLM("never")
    row = await Transcriber(cfg, store, llm, fetch_wav)(Attachment("off", "audio/aac", is_voice_note=True))
    assert row is None and llm.calls == []


def test_store_voice_note_includes_duration_and_transcript_and_search_matches_it(store):
    attachment = Attachment("voice1", "audio/aac", is_voice_note=True)
    store.add_message(ts=1, chat="G==", sender="u", sender_name="Alice", text="", attachments=[attachment])
    store.set_transcript("voice1", "pizza at six", 12.2, "test/model", now=1)
    row = store.recent("G==", 1)[0]
    assert store.attachment_notes(row) == ' [voice note 0:12: "pizza at six"]'
    assert [r["text"] for r in store.search("G==", "pizza")] == [""]
