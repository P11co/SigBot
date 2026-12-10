from fakes import make_cfg
import io
import wave
from datetime import date
from types import SimpleNamespace

import httpx
import openai
import pytest

from sigbot.voice import MAX_SPOKEN_CHARS, Voice, pcm_to_wav, spoken_text, voice_request

FISH = {"model": "fish-audio/s2.1-pro-free:free", "format": "mp3"}
HEYGEN = {"model": "heygen/heygen-voice-1-turbo:free", "voice": "noelle", "format": "pcm"}


WORDS = ["voice", "speak"]  # the voice_words default


@pytest.mark.parametrize("text, rest", [
    ("@sigbot voice what's up", "@sigbot what's up"),
    ("@SigBot Speak: hi there", "@SigBot hi there"),
    ("voice hi", "hi"),  # private chat: no @mention
    ("@sigbot voice", "@sigbot"),
])
def test_voice_words_at_the_start_trigger(text, rest):
    assert voice_request(text, "sigbot", WORDS) == rest


@pytest.mark.parametrize("text", [
    "@sigbot what are voice notes?", "@sigbot voicemail me", "@sigbot", "", "@sigbot can you speak french",
])
def test_other_requests_are_not_voice(text):
    assert voice_request(text, "sigbot", WORDS) is None


@pytest.mark.parametrize("text, rest", [
    ("@sigbot sprich wie geht's", "@sigbot wie geht's"),
    ("@sigbot 음성 내일 날씨", "@sigbot 내일 날씨"),
    ("@sigbot ГОЛОС привет", "@sigbot привет"),  # matched case-insensitively in any script
])
def test_operator_added_voice_words_trigger(text, rest):
    assert voice_request(text, "sigbot", [*WORDS, "sprich", "음성", "голос"]) == rest


def test_without_voice_words_nothing_triggers():
    assert voice_request("@sigbot voice hi", "sigbot", []) is None


def test_spoken_text_drops_formatting_links_and_emoji():
    text = "**Sunny** in Busan ☀️, ~22°C — see https://weather.example/busan 🎉 ||nice||"
    assert spoken_text(text) == "Sunny in Busan , 22°C — see nice"


def test_spoken_text_is_cut_at_a_sentence_end():
    text = ("This is one sentence. " * 40).strip()
    out = spoken_text(text)
    assert len(out) <= MAX_SPOKEN_CHARS and out.endswith(".")
    assert spoken_text("short.") == "short."


def test_spoken_text_without_sentence_ends_is_cut_at_a_space():
    out = spoken_text("word " * 200, limit=50)
    assert len(out) <= 50 and not out.endswith(" ") and out.split() == ["word"] * len(out.split())


def test_pcm_becomes_a_playable_wav():
    pcm = b"\x00\x01" * 4410
    with wave.open(io.BytesIO(pcm_to_wav(pcm, 22050, 1))) as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth(), w.getnframes()) == (22050, 1, 2, 4410)


class FakeSpeech:
    def __init__(self, *results):
        self.results = list(results)  # bytes+content type, or an exception, per call
        self.calls = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        data, content_type = result
        return SimpleNamespace(content=data, response=SimpleNamespace(headers={"content-type": content_type}))


def llm_with(speech):
    return SimpleNamespace(audio=SimpleNamespace(speech=speech))


async def test_fish_first_without_a_voice():
    speech = FakeSpeech((b"ID3mp3", "audio/mpeg"))
    audio = await Voice(llm_with(speech), make_cfg(voice_models=[FISH, HEYGEN])).speak("hi")
    assert (audio.data, audio.content_type, audio.filename) == (b"ID3mp3", "audio/mpeg", "sigbot.mp3")
    assert speech.calls == [{"model": FISH["model"], "input": "hi", "voice": openai.omit, "response_format": "mp3"}]


async def test_falls_back_to_heygen_and_wraps_its_pcm():
    err = openai.APIConnectionError(request=httpx.Request("POST", "https://llm.test"))
    speech = FakeSpeech(err, (b"\x00\x00" * 10, "audio/pcm;rate=44100;channels=1"))
    audio = await Voice(llm_with(speech), make_cfg(voice_models=[FISH, HEYGEN])).speak("hi")
    assert audio.content_type == "audio/wav" and audio.filename == "sigbot.wav"
    assert speech.calls[1]["voice"] == "noelle" and speech.calls[1]["response_format"] == "pcm"
    with wave.open(io.BytesIO(audio.data)) as w:
        assert w.getframerate() == 44100 and w.getnframes() == 10


async def test_raises_the_last_error_when_every_model_fails():
    speech = FakeSpeech(RuntimeError("a"), ValueError("b"))
    with pytest.raises(ValueError):
        await Voice(llm_with(speech), make_cfg(voice_models=[FISH, HEYGEN])).speak("hi")


async def test_nothing_to_say_is_an_error():
    with pytest.raises(ValueError):
        await Voice(llm_with(FakeSpeech()), make_cfg(voice_models=[FISH])).speak("")


def test_daily_cap_resets_each_day():
    voice = Voice(None, make_cfg(voice_models=[FISH], voice_daily_cap=2))
    day = date(2026, 11, 2)
    assert [voice.take(day) for _ in range(3)] == [True, True, False]
    assert voice.take(date(2026, 11, 3)) is True


async def test_a_chats_chosen_voice_is_tried_first_with_the_rest_as_fallback():
    err = openai.APIConnectionError(request=httpx.Request("POST", "https://llm.test"))
    speech = FakeSpeech(err, (b"ID3mp3", "audio/mpeg"))
    await Voice(llm_with(speech), make_cfg(voice_models=[FISH, HEYGEN])).speak("hi", first=HEYGEN["model"])
    assert [c["model"] for c in speech.calls] == [HEYGEN["model"], FISH["model"]]
