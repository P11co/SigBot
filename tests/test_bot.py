import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
import openai
import pytest
from fakes import FakeSignal, make_msg

from sigbot.bot import (
    help_text,
    ACK_DEFAULT,
    ACKS,
    CANCEL_USAGE,
    LINK_NOT_FOUND,
    MODEL_USAGE,
    NOT_SCHEDULED,
    NOTHING_SCHEDULED,
    PRIVATE_ONLY,
    SAME_NAME,
    SIGNAL_DOWN,
    UNLINK_NOT_FOUND,
    UNSEEN_PHOTOS,
    Bot,
    ack_text,
    failure_reply,
    split_reply,
)
from sigbot.brain import EmptyReply, current_activity
from sigbot.signal_client import group_recipient


@pytest.fixture
def signal():
    return FakeSignal()


async def echo(msg, chat, text):
    return f"echo: {text}"


async def test_group_reply_quotes_trigger_and_is_logged(cfg, store, signal):
    bot = Bot(cfg, store, signal, echo)
    msg = make_msg(text="@sigbot hi")
    await bot.handle(msg, "G==", "@sigbot hi")

    recipient, text, quote, _ = signal.sent[0]
    assert recipient == group_recipient("G==")
    assert text == "echo: @sigbot hi"
    assert quote is msg
    assert signal.typing_calls == [True, False]
    logged = store.recent("G==", 10)[-1]
    assert logged["is_bot"] == 1 and logged["sender_name"] == "sigbot"


async def test_pending_receipts_ride_the_next_reply_once(cfg, store, signal):
    # overnight writes surface under the next reply, merged, then they're gone
    import time as _time
    store.add_pending_receipt("G==", "mem:people/alice.md +2 −0", int(_time.time()) - 3600)
    bot = Bot(cfg, store, signal, echo)
    await bot.handle(make_msg(text="@sigbot hi"), "G==", "@sigbot hi")
    assert "💾 overnight · people/alice.md +2" in signal.sent[0][1]
    assert store.pending_receipts("G==") == []  # claimed: they never repeat
    await bot.handle(make_msg(text="@sigbot again"), "G==", "@sigbot again")
    assert "💾" not in signal.sent[-1][1]


async def test_a_failed_send_keeps_the_pending_receipts(cfg, store, signal):
    class Flaky(FakeSignal):
        async def send(self, *a, **kw):
            from sigbot.signal_client import SignalSendError
            raise SignalSendError("down")

    store.add_pending_receipt("G==", "mem:MEMORY.md +1 −0", int(__import__("time").time()) - 3600)
    bot = Bot(cfg, store, Flaky(), echo)
    await bot.handle(make_msg(text="@sigbot hi"), "G==", "@sigbot hi")
    assert store.pending_receipts("G==") != []  # nothing was shown, so nothing is deleted


async def test_dm_reply_goes_to_sender(cfg, store, signal):
    await Bot(cfg, store, signal, echo).handle(make_msg(group_id=None), "uuid-alice", "hi")
    assert signal.sent[0][0] == "+15555550111"


async def test_responder_failure_says_it_failed_and_why(cfg, store, signal):
    async def broken(*args):
        raise RuntimeError("secret detail")

    await Bot(cfg, store, signal, broken).handle(make_msg(), "G==", "hi")
    assert signal.sent[0][1] == "request failed: internal error (RuntimeError)"
    assert signal.sent[0][2] is not None  # quotes the request
    assert signal.typing_calls == [True, False]


def _status(code):
    return httpx.Response(code, request=httpx.Request("POST", "https://llm.test/chat/completions"))


@pytest.mark.parametrize("error, reason", [
    (EmptyReply("x"), "the model sent back an empty answer"),
    (openai.APITimeoutError(request=httpx.Request("POST", "https://llm.test")), "the AI service took too long to answer"),
    (openai.APIConnectionError(request=httpx.Request("POST", "https://llm.test")), "couldn't reach the AI service"),
    (openai.RateLimitError("x", response=_status(429), body=None), "the AI service is rate-limiting us (429), try again in a minute"),
    (openai.AuthenticationError("x", response=_status(401), body=None), "the AI service rejected the API key (401)"),
    (openai.APIStatusError("x", response=_status(402), body=None), "out of AI credits (402)"),
    (openai.InternalServerError("x", response=_status(502), body=None), "the AI service returned an error (502)"),
    (ValueError("key=abc123"), "internal error (ValueError)"),
])
def test_failure_reply_names_the_reason_without_raw_error_text(error, reason):
    assert failure_reply(error) == f"request failed: {reason}"


async def test_long_reply_is_split_and_only_first_part_quotes(cfg, store, signal):
    async def long(*args):
        return ("word " * 500).strip()

    await Bot(cfg, store, signal, long).handle(make_msg(), "G==", "hi")
    assert len(signal.sent) == 2
    assert signal.sent[0][2] is not None and signal.sent[1][2] is None


async def test_replies_are_formatted_for_signal_but_logged_as_written(cfg, store, signal):
    async def styled(*args):
        return "**yes**, ~10 min"

    await Bot(cfg, store, signal, styled).handle(make_msg(), "G==", "hi")
    assert signal.sent[0][1] == "**yes**, \\~10 min"
    assert store.recent("G==", 10)[-1]["text"] == "**yes**, ~10 min"


async def test_empty_reply_sends_nothing(cfg, store, signal):
    async def action_only(*args):
        return ""

    await Bot(cfg, store, signal, action_only).handle(make_msg(), "G==", "hi")
    assert signal.sent == []
    assert signal.typing_calls == [True, False]
    assert store.recent("G==", 10) == []


def test_fixed_texts_render_as_written():
    from sigbot.formatting import to_signal

    acks = [*ACKS.values(), ACK_DEFAULT, UNSEEN_PHOTOS.format(model="x/y")]
    fails = [failure_reply(e) for e in (EmptyReply(), RuntimeError())]
    scheduled = [NOTHING_SCHEDULED, CANCEL_USAGE, NOT_SCHEDULED.format(id=9)]
    links = [PRIVATE_ONLY, LINK_NOT_FOUND, UNLINK_NOT_FOUND, SAME_NAME, SIGNAL_DOWN]
    from fakes import make_cfg
    for text in (help_text(make_cfg()), MODEL_USAGE, *links, *scheduled, *acks, *fails):
        assert to_signal(text) == text


def test_split_reply_prefers_newlines():
    parts = split_reply("a" * 10 + "\n" + "b" * 10, limit=15)
    assert parts == ["a" * 10, "b" * 10]


def test_split_reply_never_returns_empty():
    assert split_reply("   ") == ["🤷"]



@pytest.mark.parametrize("text", ["@sigbot help", "@sigbot /help", "@sigbot  HELP ", "help", "/help"])
async def test_help_replies_with_fixed_text_without_llm(cfg, store, signal, text):
    called = []

    async def responder(*args):
        called.append(args)
        return "x"

    await Bot(cfg, store, signal, responder).handle(make_msg(), "G==", text)
    assert called == []
    assert signal.typing_calls == []
    assert signal.sent[0][1] == help_text(cfg)
    assert "/link" in help_text(cfg) and "/forgetme" not in help_text(cfg)
    assert '"what did I miss?"' in help_text(cfg)
    assert '"find the photo/message where …"' in help_text(cfg)
    assert "send a PDF or text file with @sigbot" in help_text(cfg)
    assert "/tasks (what's scheduled here)" in help_text(cfg) and "/cancel <id>" in help_text(cfg)
    private_only = help_text(cfg)[help_text(cfg).index("private chat only:"):]
    assert "/model <group> (a group's models)" in private_only
    assert "in a private chat: /model <group> … does the same for a group you're in" in MODEL_USAGE


@pytest.mark.parametrize("text", ["@sigbot help me with my essay", "@sigbot /forgetme", "can you help"])
async def test_other_messages_go_to_the_llm(cfg, store, signal, text):
    await Bot(cfg, store, signal, echo).handle(make_msg(), "G==", text)
    assert signal.sent[0][1] == f"echo: {text}"


# --- /link (private chat only, no LLM) ---

GROUPS = [
    {"internal_id": "G==", "name": "Pals", "members": ["uuid-alice", "uuid-bob", "uuid-bot"]},
    {"internal_id": "B==", "name": "Book Club", "members": ["+15555550111", "uuid-bot"]},  # Alice listed by number
    {"internal_id": "S==", "name": "Secret Plans", "members": ["uuid-bob", "uuid-bot"]},  # Alice not in it
]


@pytest.fixture
def link_bot(cfg, store, signal):
    signal.group_list = [dict(g) for g in GROUPS]
    called = []

    async def responder(*args):
        called.append(args)
        return "llm"

    bot = Bot(cfg, store, signal, responder)
    bot.llm_calls = called
    return bot


async def private(bot, text):
    await bot.handle(make_msg(group_id=None, text=text), "uuid-alice", text)
    return bot.signal.sent[-1][1]


async def test_link_lists_only_the_senders_groups(link_bot):
    out = await private(link_bot, "/link")
    assert "Pals" in out and "Book Club" in out
    assert "Secret" not in out
    assert link_bot.llm_calls == [] and link_bot.signal.typing_calls == []


async def test_link_grants_read_only_access_and_list_marks_it(link_bot, store):
    assert await private(link_bot, "/link pals") == "linked Pals (read-only)"
    assert store.links("uuid-alice") == [{"group_chat": "G==", "name": "Pals"}]
    listing = await private(link_bot, "/LINK")
    assert "Pals (linked)" in listing and "Book Club (linked)" not in listing
    assert await private(link_bot, "@sigbot /link Book Club") == "linked Book Club (read-only)"
    assert link_bot.llm_calls == []


async def test_link_refuses_non_members_and_unknown_groups_alike(link_bot, store):
    secret = await private(link_bot, "/link secret plans")
    unknown = await private(link_bot, "/link no such group")
    assert secret == unknown == LINK_NOT_FOUND
    assert "Secret" not in secret
    assert store.links("uuid-alice") == []
    assert link_bot.llm_calls == []


async def test_unlink_removes_the_grant(link_bot, store):
    await private(link_bot, "/link Pals")
    assert await private(link_bot, "/unlink PALS") == "unlinked Pals"
    assert store.links("uuid-alice") == []
    assert await private(link_bot, "/unlink pals") == UNLINK_NOT_FOUND
    assert await private(link_bot, "/unlink") == UNLINK_NOT_FOUND
    assert link_bot.llm_calls == []


async def test_unlink_works_after_leaving_the_group(link_bot, store):
    await private(link_bot, "/link Pals")
    link_bot.signal.group_list[0]["members"] = ["uuid-bob", "uuid-bot"]
    assert await private(link_bot, "/unlink pals") == "unlinked Pals"
    assert store.links("uuid-alice") == []


async def test_link_when_signal_is_unreachable(link_bot, store):
    async def broken():
        raise RuntimeError("signal-api down")

    link_bot.signal.groups = broken
    out = await private(link_bot, "/link Pals")
    assert out == SIGNAL_DOWN and store.links("uuid-alice") == []


@pytest.mark.parametrize("text", ["@sigbot /link", "@sigbot /link Pals", "@sigbot /unlink Pals", "/link"])
async def test_link_commands_in_a_group_only_point_to_private_chat(link_bot, store, text):
    await link_bot.handle(make_msg(text=text), "G==", text)
    assert link_bot.signal.sent[-1][1] == PRIVATE_ONLY
    assert store.links("G==") == [] and store.links("uuid-alice") == []
    assert link_bot.llm_calls == []


@pytest.mark.parametrize("text", ["link me that video", "/linked", "/links please"])
async def test_link_lookalikes_go_to_the_llm(link_bot, text):
    assert await private(link_bot, text) == "llm"


# --- liveness: typing keep-alive and the "on it" ack on slow replies (fake clock, no real sleeping) ---

class FakeTime:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    async def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds
        await asyncio.sleep(0)


def until(clock, t, reply="done", tool=None):
    """A responder that finishes once the fake clock reaches t, reporting `tool` as running meanwhile."""
    async def responder(*args):
        if tool and (activity := current_activity.get()):
            activity.tool = tool
        while clock.now < t:
            await asyncio.sleep(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    return responder


def live_bot(cfg, store, signal, clock, responder):
    return Bot(cfg, store, signal, responder, sleep=clock.sleep)


def test_liveness_defaults(cfg):
    assert cfg.typing_refresh_seconds == 10 and cfg.ack_seconds == 12


async def test_typing_is_refreshed_while_a_slow_reply_is_worked_on(cfg, store, signal):
    clock = FakeTime()
    await live_bot(cfg, store, signal, clock, until(clock, 35)).handle(make_msg(), "G==", "hi")
    assert signal.typing_calls == [True, True, True, True, False]  # start, 10 s, 20 s, 30 s, done
    assert signal.sent[-1][1] == "done"


async def test_fast_reply_gets_no_ack(cfg, store, signal):
    clock = FakeTime()
    await live_bot(cfg, store, signal, clock, until(clock, 11)).handle(make_msg(), "G==", "hi")
    assert [text for _, text, _, _ in signal.sent] == ["done"]
    assert signal.actions == []


async def test_instant_reply_never_waits(cfg, store, signal):
    clock = FakeTime()
    await live_bot(cfg, store, signal, clock, echo).handle(make_msg(), "G==", "hi")
    assert signal.typing_calls == [True, False] and signal.actions == [] and clock.now == 0


async def test_slow_reply_gets_one_ack_quoting_the_request_then_the_answer(cfg, store, signal):
    clock = FakeTime()
    msg = make_msg(timestamp=1234)
    await live_bot(cfg, store, signal, clock, until(clock, 45)).handle(msg, "G==", "@sigbot hi")
    assert [(text, quote) for _, text, quote, _ in signal.sent] == [(ACK_DEFAULT, msg), ("done", msg)]
    assert signal.actions == []  # the ack is a message, not a ⏳ reaction
    assert [m["text"] for m in store.recent("G==", 10)] == ["done"]  # the ack isn't logged


@pytest.mark.parametrize("tool, ack", [
    ("web_search", "looking it up 🔎"),
    ("catch_up", "scrolling back through the chat 📜"),
    ("read_file", "reading the file 📄"),
    ("transcribe", "listening to the voice note 🎧"),
    ("read_link", "reading the link 🔗"),
    ("memory_write", ACK_DEFAULT),
])
async def test_ack_says_what_the_bot_is_doing(cfg, store, signal, tool, ack):
    clock = FakeTime()
    await live_bot(cfg, store, signal, clock, until(clock, 15, tool=tool)).handle(make_msg(), "G==", "@sigbot hi")
    assert signal.sent[0][1] == ack


async def test_ack_is_the_same_whatever_language_the_request_is_in(cfg, store, signal):
    clock = FakeTime()
    bot = live_bot(cfg, store, signal, clock, until(clock, 15, tool="web_search"))
    await bot.handle(make_msg(), "G==", "@sigbot 내일 날씨 어때?")
    assert signal.sent[0][1] == "looking it up 🔎"


async def test_ack_then_failure_reason(cfg, store, signal):
    clock = FakeTime()
    await live_bot(cfg, store, signal, clock, until(clock, 25, EmptyReply())).handle(make_msg(), "G==", "hi")
    assert [text for _, text, _, _ in signal.sent] == [ACK_DEFAULT, "request failed: the model sent back an empty answer"]
    assert signal.typing_calls[-1] is False


async def test_ack_can_be_turned_off(cfg, store, signal):
    cfg.ack_seconds = 0
    clock = FakeTime()
    await live_bot(cfg, store, signal, clock, until(clock, 45)).handle(make_msg(), "G==", "hi")
    assert [text for _, text, _, _ in signal.sent] == ["done"]
    assert signal.typing_calls.count(True) == 5


async def test_dm_ack_goes_to_the_sender(cfg, store, signal):
    clock = FakeTime()
    msg = make_msg(group_id=None, sender_number=None, timestamp=77)
    await live_bot(cfg, store, signal, clock, until(clock, 15)).handle(msg, "uuid-alice", "hi")
    assert signal.sent[0][:3] == ("uuid-alice", ACK_DEFAULT, msg)


async def test_ack_failure_is_not_fatal(cfg, store):
    class Flaky(FakeSignal):
        calls = 0

        async def send(self, *args, **kwargs):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("400")
            return await super().send(*args, **kwargs)

    signal, clock = Flaky(), FakeTime()
    await live_bot(cfg, store, signal, clock, until(clock, 25)).handle(make_msg(), "G==", "hi")
    assert [text for _, text, _, _ in signal.sent] == ["done"] and signal.typing_calls[-1] is False


async def test_activity_is_cleared_after_the_reply(cfg, store, signal):
    clock = FakeTime()
    await live_bot(cfg, store, signal, clock, until(clock, 1, tool="web_search")).handle(make_msg(), "G==", "hi")
    assert current_activity.get() is None


async def test_commands_need_no_liveness(cfg, store, signal):
    clock = FakeTime()
    await live_bot(cfg, store, signal, clock, echo).handle(make_msg(), "G==", "@sigbot help")
    assert clock.sleeps == [] and signal.typing_calls == [] and signal.actions == []


# --- voice replies ("@sigbot voice …") ---

class FakeVoice:
    def __init__(self, error=None, cap=30):
        from sigbot.voice import Audio

        self.audio = Audio(b"ID3mp3", "audio/mpeg", "sigbot.mp3")
        self.error, self.daily_cap, self.used = error, cap, 0
        self.spoken = []

    def take(self, today):
        self.used += 1
        return self.used <= self.daily_cap

    async def speak(self, text, first=None):
        self.spoken.append(text)
        self.first = first
        if self.error:
            raise self.error
        return self.audio


def voice_bot(cfg, store, signal, responder=echo, voice=None, **kw):
    """A Bot with voice replies switched on: voice_models is empty by default, which turns them off."""
    cfg.set("voice_models", [{"model": "fish/tts", "format": "mp3"}])
    return Bot(cfg, store, signal, responder, voice=voice or FakeVoice(), **kw)


async def test_voice_request_sends_text_with_the_audio_attached(cfg, store, signal):
    seen = []

    async def responder(msg, chat, text):
        seen.append((text, current_activity.get().voice))
        return "**Sunny** tomorrow ☀️"

    voice = FakeVoice()
    msg = make_msg(text="@sigbot voice weather?")
    await voice_bot(cfg, store, signal, responder, voice).handle(msg, "G==", "@sigbot voice weather?")
    assert seen == [("@sigbot weather?", True)]  # the voice word is stripped; the Brain knows it'll be spoken
    assert voice.spoken == ["Sunny tomorrow"]
    assert signal.sent[0][1:3] == ("**Sunny** tomorrow ☀️", msg)
    assert signal.attachments == [(0, [("audio/mpeg", "sigbot.mp3", b"ID3mp3")])]
    assert store.recent("G==", 10)[-1]["text"] == "**Sunny** tomorrow ☀️"


async def test_operator_voice_words_trigger_and_show_in_help(cfg, store, signal):
    seen = []

    async def responder(msg, chat, text):
        seen.append((text, current_activity.get().voice))
        return "sí"

    bot = voice_bot(cfg, store, signal, responder)
    cfg.set("voice_words", ["habla", "voice"])
    await bot.handle(make_msg(text="@sigbot habla hola"), "G==", "@sigbot habla hola")
    assert seen == [("@sigbot hola", True)]
    assert '"@sigbot habla …" (or voice)' in help_text(cfg)
    cfg.set("voice_words", ["habla"])
    assert '"@sigbot habla …" —' in help_text(cfg)
    cfg.set("voice_words", [])
    assert "audio" not in help_text(cfg)  # no words, no way to ask: the line goes


async def test_normal_request_gets_no_audio(cfg, store, signal):
    voice = FakeVoice()
    await voice_bot(cfg, store, signal, voice=voice).handle(make_msg(), "G==", "@sigbot what are voice notes?")
    assert voice.spoken == [] and signal.attachments == []


async def test_voice_off_leaves_the_word_alone(cfg, store, signal):
    await Bot(cfg, store, signal, echo).handle(make_msg(), "G==", "@sigbot voice hi")
    assert signal.sent[0][1] == "echo: @sigbot voice hi" and signal.attachments == []


async def test_failed_speech_still_sends_the_text_with_why(cfg, store, signal):
    voice = FakeVoice(error=openai.RateLimitError("x", response=_status(429), body=None))
    await voice_bot(cfg, store, signal, voice=voice).handle(make_msg(), "G==", "@sigbot voice hi")
    assert signal.sent[0][1] == (
        "echo: @sigbot hi\n(couldn't make the voice version: the AI service is rate-limiting us (429), try again in a minute)"
    )
    assert signal.attachments == []


async def test_voice_cap_sends_text_only(cfg, store, signal):
    voice = FakeVoice(cap=0)
    cfg.set("voice_daily_cap", 0)  # the cap the message names is the live setting's
    await voice_bot(cfg, store, signal, voice=voice).handle(make_msg(), "G==", "@sigbot speak hi")
    assert signal.sent[0][1] == "echo: @sigbot hi\n(no voice version: today's 0 voice replies are used up)"
    assert voice.spoken == [] and signal.attachments == []


async def test_failed_answer_is_not_spoken(cfg, store, signal):
    async def broken(*args):
        raise EmptyReply()

    voice = FakeVoice()
    await voice_bot(cfg, store, signal, broken, voice).handle(make_msg(), "G==", "@sigbot voice hi")
    assert voice.spoken == [] and signal.sent[0][1].startswith("request failed:")


async def test_action_only_voice_answer_sends_nothing(cfg, store, signal):
    async def action_only(*args):
        return ""

    voice = FakeVoice()
    await voice_bot(cfg, store, signal, action_only, voice).handle(make_msg(), "G==", "@sigbot voice react 👍")
    assert voice.spoken == [] and signal.sent == []


async def test_long_voice_answer_attaches_audio_to_the_first_part_only(cfg, store, signal):
    async def long(*args):
        return ("word " * 500).strip()

    await voice_bot(cfg, store, signal, long).handle(make_msg(), "G==", "@sigbot voice essay")
    assert len(signal.sent) == 2 and [i for i, _ in signal.attachments] == [0]


async def test_slow_speech_gets_the_recording_ack(cfg, store, signal):
    clock = FakeTime()

    class SlowVoice(FakeVoice):
        async def speak(self, text, first=None):
            while clock.now < 15:
                await asyncio.sleep(0)
            return await super().speak(text)

    bot = voice_bot(cfg, store, signal, voice=SlowVoice(), sleep=clock.sleep)
    await bot.handle(make_msg(), "G==", "@sigbot voice hi")
    assert [text for _, text, _, _ in signal.sent] == ["recording a voice note 🎙️", "echo: @sigbot hi"]



# --- /model ---

LIST = ["dots/model", "gemma/model", "nemotron/model"]
THINK = ["gemini-flash", "gemini-pro"]
VOICES = [{"model": "fish/tts", "format": "mp3"}, {"model": "heygen/tts", "voice": "noelle", "format": "pcm"}]


@pytest.fixture
def model_bot(cfg, store, signal):
    cfg.model, cfg.vision_model = "dots/model", ""
    cfg.models, cfg.think_models, cfg.voice_models = list(LIST), list(THINK), list(VOICES)
    cfg.think_url = "http://thinker"
    called = []

    async def responder(*args):
        called.append(args)
        return "llm"

    bot = Bot(cfg, store, signal, responder, voice=FakeVoice())
    bot.llm_calls = called
    return bot


async def in_group(bot, text, chat="G=="):
    await bot.handle(make_msg(text=text), chat, text)
    return bot.signal.sent[-1][1]


async def test_model_lists_the_choices_and_marks_this_chats(model_bot, store):
    out = await in_group(model_bot, "@sigbot /model")
    assert "replies: dots/model\nthink_hard: gemini-flash\nvoice: fish/tts" in out
    assert "/model <number> (replies and photos):\n1. dots/model ←\n2. gemma/model\n3. nemotron/model" in out
    assert "/model think <number>:\n1. gemini-flash ←\n2. gemini-pro" in out
    assert "/model voice <number>:\n1. fish/tts ←\n2. heygen/tts" in out
    assert model_bot.llm_calls == [] and model_bot.signal.typing_calls == []


async def test_anyone_picks_by_number_or_id_for_this_chat_only(model_bot, store):
    assert await in_group(model_bot, "@sigbot /model 2") == "replies and photos in this chat now use gemma/model"
    assert await in_group(model_bot, "@sigbot /model think gemini-pro") == "think_hard in this chat now use gemini-pro"
    assert await in_group(model_bot, "@sigbot /model voice 2") == "voice replies in this chat now use heygen/tts"
    assert store.chat_models("G==") == {"chat": "gemma/model", "think": "gemini-pro", "voice": "heygen/tts"}
    assert store.chat_models("Other==") == {}
    out = await in_group(model_bot, "@sigbot /model")
    assert "2. gemma/model ←" in out and "2. gemini-pro ←" in out and "2. heygen/tts ←" in out
    assert model_bot.llm_calls == []


async def test_only_listed_models_can_be_picked(model_bot, store):
    assert "isn't on the list" in await in_group(model_bot, "@sigbot /model pricey/model")
    assert "pick a number" in await in_group(model_bot, "@sigbot /model 4")
    assert "pick a number" in await in_group(model_bot, "@sigbot /model think 0")
    assert "isn't on the list" in await in_group(model_bot, "@sigbot /model ²")  # not a plain digit
    assert "isn't on the list" in await in_group(model_bot, "@sigbot /model voice other/tts")
    assert store.chat_models("G==") == {}


async def test_think_and_voice_choices_need_the_feature_on(model_bot, cfg):
    cfg.think_url, cfg.think_models = "", []
    assert await in_group(model_bot, "@sigbot /model think 1") == "there are no think_hard models to choose from"
    assert "think_hard" not in await in_group(model_bot, "@sigbot /model")
    model_bot.voice = None
    assert await in_group(model_bot, "@sigbot /model voice 1") == "voice replies are off"


async def test_think_models_are_choosable_without_a_thinker_container(model_bot, cfg):
    """think_models run in-process when THINK_URL is unset, so /model offers them all the same."""
    cfg.think_url = ""
    listing = await in_group(model_bot, "@sigbot /model")
    assert "think_hard:" in listing and "/model think <number>" in listing
    assert await in_group(model_bot, "@sigbot /model think 1") == f"think_hard in this chat now use {cfg.think_models[0]}"


async def test_model_reset_and_bad_usage(model_bot, store):
    await in_group(model_bot, "@sigbot /model 3")
    assert await in_group(model_bot, "@sigbot /model reset") == "back to the default models"
    assert store.chat_models("G==") == {}
    assert "/model think <number>" in await in_group(model_bot, "@sigbot /model two words")


async def test_reset_one_kind_only(model_bot, store):
    await in_group(model_bot, "@sigbot /model 2")
    await in_group(model_bot, "@sigbot /model voice 2")
    assert await in_group(model_bot, "@sigbot /model voice reset") == "voice replies back to the default"
    assert store.chat_models("G==") == {"chat": "gemma/model"}


async def test_the_chosen_voice_is_tried_first(model_bot, store):
    store.set_chat_model("G==", "voice", "heygen/tts")
    await model_bot.handle(make_msg(text="@sigbot voice hi"), "G==", "@sigbot voice hi")
    assert model_bot.voice.first == "heygen/tts"


async def test_ids_match_in_any_case_and_an_empty_list_means_no_choice(model_bot, cfg, store):
    cfg.think_models = ["Gemini-Pro"]
    assert await in_group(model_bot, "@sigbot /model GEMMA/Model") == "replies and photos in this chat now use gemma/model"
    assert await in_group(model_bot, "@sigbot /model think gemini-pro") == "think_hard in this chat now use Gemini-Pro"
    cfg.models = []
    assert await in_group(model_bot, "@sigbot /model pricey/model") == "there are no models to choose from"
    assert store.chat_models("G==") == {"chat": "gemma/model", "think": "Gemini-Pro"}


async def test_picking_the_default_text_only_model_keeps_photos(model_bot, cfg, store):
    cfg.text_only_models, cfg.vision_model = ["dots/model"], "vision/model"  # dots is the default
    assert "(text only)" not in await in_group(model_bot, "@sigbot /model")
    assert await in_group(model_bot, "@sigbot /model 1") == "replies and photos in this chat now use dots/model"
    assert "text only" not in await in_group(model_bot, "@sigbot /model")


async def test_text_only_models_are_marked_and_warned_about(model_bot, cfg, store):
    cfg.text_only_models = ["gemma/model"]
    assert "2. gemma/model (text only)\n" in await in_group(model_bot, "@sigbot /model")
    out = await in_group(model_bot, "@sigbot /model 2")
    assert out == "replies in this chat now use gemma/model. ⚠️ it takes text only: photos sent here will be ignored"
    assert "replies: gemma/model (text only: photos are ignored)" in await in_group(model_bot, "@sigbot /model")


def blind_responder(answer="a cat?"):
    async def responder(msg, chat, text):
        current_activity.get().unseen_photos = "flint/model"
        return answer
    return responder


async def test_reply_warns_when_the_chats_model_couldnt_see_the_photo(cfg, store, signal):
    await Bot(cfg, store, signal, blind_responder()).handle(make_msg(), "G==", "@sigbot what's this")
    assert signal.sent[-1][1] == ("a cat?\n(I can't see photos: this chat uses flint/model, which takes text only. "
                                  "switch with /model)")
    await Bot(cfg, store, signal, blind_responder()).handle(make_msg(), "G==", "@sigbot 이거 뭐야")
    assert signal.sent[-1][1].endswith("(I can't see photos: this chat uses flint/model, which takes text only. "
                                       "switch with /model)")  # fixed texts are English whatever the request
    await Bot(cfg, store, signal, blind_responder("")).handle(make_msg(), "G==", "@sigbot react to this")
    assert signal.sent[-1][1].startswith("(I can't see photos")  # an action-only answer still gets the warning


# --- /model <group> … from a private chat: the same, for a group the sender is in ---

@pytest.fixture
def remote_bot(model_bot, cfg):
    model_bot.signal.group_list = [dict(g) for g in GROUPS]
    cfg.group_ids += ["B==", "S=="]
    return model_bot


async def test_private_chat_shows_a_groups_models(remote_bot, store):
    store.set_chat_model("G==", "chat", "gemma/model")
    out = await private(remote_bot, "/model pals")
    assert out.startswith("models in Pals:\nreplies: gemma/model\n")
    assert "/model Pals <number> (replies and photos):\n1. dots/model\n2. gemma/model ←\n3. nemotron/model" in out
    assert "/model Pals think <number>:" in out and "/model Pals voice <number>:" in out
    assert out.endswith("/model Pals reset: back to the defaults")
    assert remote_bot.llm_calls == [] and remote_bot.signal.typing_calls == []


async def test_private_chat_picks_for_a_group_and_nowhere_else(remote_bot, store):
    assert await private(remote_bot, "/model pals 2") == "replies and photos in Pals now use gemma/model"
    assert await private(remote_bot, "/model PALS think gemini-pro") == "think_hard in Pals now use gemini-pro"
    out = await private(remote_bot, "@sigbot /model Book Club voice 2")
    assert out == "voice replies in Book Club now use heygen/tts"
    assert store.chat_models("G==") == {"chat": "gemma/model", "think": "gemini-pro"}
    assert store.chat_models("B==") == {"voice": "heygen/tts"}
    assert store.chat_models("uuid-alice") == {}
    assert {recipient for recipient, *_ in remote_bot.signal.sent} == {"+15555550111"}  # nothing is posted in the group
    assert remote_bot.llm_calls == []


async def test_private_chat_resets_a_group_and_keeps_its_own_picks(remote_bot, store):
    store.set_chat_model("uuid-alice", "chat", "nemotron/model")
    await private(remote_bot, "/model pals 2")
    await private(remote_bot, "/model pals voice 2")
    assert await private(remote_bot, "/model pals voice reset") == "voice replies in Pals back to the default"
    assert store.chat_models("G==") == {"chat": "gemma/model"}
    assert await private(remote_bot, "/model pals reset") == "Pals is back to the default models"
    assert store.chat_models("G==") == {}
    assert store.chat_models("uuid-alice") == {"chat": "nemotron/model"}


async def test_a_groups_errors_point_at_its_listing(remote_bot, cfg, store):
    cfg.text_only_models = ["gemma/model"]
    assert await private(remote_bot, "/model pals 9") == "pick a number from the list (send /model Pals to see it)"
    out = await private(remote_bot, "/model pals pricey/model")
    assert out == "pricey/model isn't on the list, send /model Pals to see it"
    assert await private(remote_bot, "/model pals two words") == MODEL_USAGE
    assert store.chat_models("G==") == {}
    out = await private(remote_bot, "/model pals 2")
    assert out == "replies in Pals now use gemma/model. ⚠️ it takes text only: photos sent there will be ignored"


async def test_commands_for_the_private_chat_itself_stay_its_own(remote_bot, store):
    async def unreachable():
        raise AssertionError("the private chat's own commands need no group lookup")

    remote_bot.signal.groups = unreachable
    assert (await private(remote_bot, "/model")).startswith("models in this chat:")
    assert await private(remote_bot, "/model 2") == "replies and photos in this chat now use gemma/model"
    out = await private(remote_bot, "/model NEMOTRON/model")
    assert out == "replies and photos in this chat now use nemotron/model"
    assert await private(remote_bot, "/model 9") == "pick a number from the list (send /model to see it)"
    assert await private(remote_bot, "/model think 2") == "think_hard in this chat now use gemini-pro"
    assert await private(remote_bot, "/model voice heygen/tts") == "voice replies in this chat now use heygen/tts"
    assert await private(remote_bot, "/model voice reset") == "voice replies back to the default"
    assert store.chat_models("uuid-alice") == {"chat": "nemotron/model", "think": "gemini-pro"}
    assert await private(remote_bot, "/model reset") == "back to the default models"
    assert store.chat_models("uuid-alice") == store.chat_models("G==") == {}


async def test_groups_the_sender_isnt_in_look_like_no_group(remote_bot, cfg, store):
    cfg.set("group_ids", [g for g in cfg.group_ids if g != "B=="])  # in Book Club but doesn't serve it
    answers = [await private(remote_bot, f"/model {name} 2") for name in ("secret plans", "book club", "no such")]
    assert answers == [MODEL_USAGE] * 3
    answers = [await private(remote_bot, f"/model {name}") for name in ("secret plans", "book club", "no such")]
    assert answers == [MODEL_USAGE] * 3
    assert await private(remote_bot, "/model nosuch") == "nosuch isn't on the list, send /model to see it"
    assert store.chat_models("S==") == store.chat_models("B==") == store.chat_models("uuid-alice") == {}


async def test_group_model_with_two_groups_of_one_name(remote_bot, cfg, store):
    remote_bot.signal.group_list.append({"internal_id": "P2==", "name": "pals", "members": ["uuid-alice", "uuid-bot"]})
    cfg.set("group_ids", [*cfg.group_ids, "P2=="])
    out = await private(remote_bot, "/model pals 2")
    assert out == "you're in more than one group with that name, rename one first"
    assert store.chat_models("G==") == store.chat_models("P2==") == {}


async def test_group_model_when_signal_is_unreachable(remote_bot, store):
    async def broken():
        raise RuntimeError("signal-api down")

    remote_bot.signal.groups = broken
    assert await private(remote_bot, "/model pals 2") == SIGNAL_DOWN
    assert store.chat_models("G==") == {}


async def test_in_a_group_another_groups_name_does_nothing(remote_bot, store):
    assert await in_group(remote_bot, "@sigbot /model book club 2") == MODEL_USAGE
    assert await in_group(remote_bot, "@sigbot /model pals") == "pals isn't on the list, send /model to see it"
    assert store.chat_models("B==") == store.chat_models("G==") == {}


# --- /tasks and /cancel (what's scheduled in this chat; no LLM) ---

DAILY = {"freq": "daily", "interval": 1}
HEADLINES = "search today's headlines"
TODAY = datetime(2026, 11, 16, 11, 0, tzinfo=ZoneInfo("Asia/Seoul"))


def at(*args):
    return int(datetime(*args, tzinfo=ZoneInfo("Asia/Seoul")).timestamp())


@pytest.fixture
def plain_bot(cfg, store, signal):
    called = []

    async def responder(*args):
        called.append(args)
        return "llm"

    bot = Bot(cfg, store, signal, responder, now=lambda: TODAY)
    bot.llm_calls = called
    return bot


async def test_tasks_lists_this_chats_reminders_and_tasks(plain_bot, store):
    store.add_reminder(creator="uuid-alice", chat="G==", due=at(2026, 11, 20, 18, 0), text="book the table")
    store.add_reminder(creator="uuid-bob", chat="G==", due=at(2026, 11, 17, 2, 0), text=HEADLINES, task=True, repeat=DAILY)
    store.add_reminder(creator="uuid-alice", chat="Other==", due=at(2026, 11, 18, 9, 0), text="elsewhere")
    assert await in_group(plain_bot, "@sigbot /tasks") == (
        "scheduled in this chat:\n"
        "\n"
        "**#2** · task · every day, 02:00\n"
        "search today's headlines\n"
        "\n"
        "**#1** · reminder · Fri 20 Nov, 18:00\n"
        "book the table\n"
        "\n"
        "to cancel one: /cancel 2"
    )
    assert plain_bot.llm_calls == [] and plain_bot.signal.typing_calls == []


async def test_tasks_with_nothing_scheduled(plain_bot, store):
    store.add_reminder(creator="uuid-alice", chat="Other==", due=at(2026, 11, 18, 9, 0), text="elsewhere")
    assert await in_group(plain_bot, "/tasks") == NOTHING_SCHEDULED
    assert plain_bot.llm_calls == []


async def test_tasks_names_the_year_when_it_isnt_this_one(plain_bot, store):
    store.add_reminder(creator="uuid-alice", chat="G==", due=at(2027, 1, 1, 10, 0), text="Take MBTI again")
    assert "**#1** · reminder · Fri 1 Jan 2027, 10:00\nTake MBTI again" in await in_group(plain_bot, "/tasks")


async def test_tasks_shows_the_next_date_of_a_series_that_skips(plain_bot, store):
    store.add_reminder(creator="uuid-alice", chat="G==", due=at(2026, 11, 23, 2, 0), text="bins",
                       repeat={"freq": "weekly", "interval": 2, "weekdays": ["mon"]})
    store.add_reminder(creator="uuid-alice", chat="G==", due=at(2027, 3, 3, 9, 0), text="🎂 Sara",
                       repeat={"freq": "yearly", "interval": 1})
    out = await in_group(plain_bot, "/tasks")
    assert "**#1** · reminder · every 2 weeks Mon, 02:00 (next Mon 23 Nov)\nbins" in out
    assert "**#2** · reminder · every year on Mar 3, 09:00 (next Wed 3 Mar 2027)\n🎂 Sara" in out


async def test_tasks_cuts_a_long_instruction(plain_bot, store):
    store.add_reminder(creator="uuid-alice", chat="G==", due=at(2026, 11, 20, 18, 0), text="x" * 500, task=True)
    lines = (await in_group(plain_bot, "/tasks")).split("\n")
    assert lines[2] == "**#1** · task · Fri 20 Nov, 18:00" and lines[3] == "x" * 120 + "…"


async def test_tasks_shows_each_text_on_a_single_line(plain_bot, store):
    store.add_reminder(creator="uuid-alice", chat="G==", due=at(2026, 11, 20, 18, 0),
                       text="search the news\n\nthen list 5 bullets", task=True)
    lines = (await in_group(plain_bot, "/tasks")).split("\n")
    assert lines[3] == "search the news then list 5 bullets" and len(lines) == 6


@pytest.mark.parametrize("text", ["@sigbot /cancel 1", "/cancel #1", "@sigbot /CANCEL 1"])
async def test_cancel_stops_it_and_says_what_it_was(plain_bot, store, text):
    # Bob made it, Alice cancels it: anyone in the chat may
    store.add_reminder(creator="uuid-bob", chat="G==", due=at(2026, 11, 17, 2, 0), text=HEADLINES, task=True, repeat=DAILY)
    assert await in_group(plain_bot, text) == "cancelled #1 (task, every day, 02:00): search today's headlines"
    assert store.pending_reminders("G==") == []
    assert plain_bot.llm_calls == [] and plain_bot.signal.typing_calls == []


async def test_cancel_only_reaches_this_chat(plain_bot, store):
    other = store.add_reminder(creator="uuid-alice", chat="Other==", due=at(2026, 11, 18, 9, 0), text="elsewhere")
    assert await in_group(plain_bot, f"/cancel {other}") == NOT_SCHEDULED.format(id=other)
    assert await in_group(plain_bot, "/cancel 99") == NOT_SCHEDULED.format(id=99)  # same answer: no such id
    assert [r["id"] for r in store.pending_reminders("Other==")] == [other]


async def test_cancel_cant_cancel_what_already_went_out(plain_bot, store):
    rid = store.add_reminder(creator="uuid-alice", chat="G==", due=1, text="done already")
    store.mark_done(rid)
    assert await in_group(plain_bot, f"/cancel {rid}") == NOT_SCHEDULED.format(id=rid)


@pytest.mark.parametrize("text", ["/cancel", "/cancel all", "/cancel 1 2", "/cancel ²", "/cancel -1", "/cancel #"])
async def test_cancel_without_one_id_explains_itself(plain_bot, store, text):
    store.add_reminder(creator="uuid-alice", chat="G==", due=at(2026, 11, 20, 18, 0), text="book the table")
    assert await in_group(plain_bot, text) == CANCEL_USAGE
    assert len(store.pending_reminders("G==")) == 1 and plain_bot.llm_calls == []


async def test_tasks_and_cancel_work_in_a_private_chat(plain_bot, store):
    store.add_reminder(creator="uuid-alice", chat="uuid-alice", due=at(2026, 11, 20, 18, 0), text="call mum")
    assert "**#1** · reminder · Fri 20 Nov, 18:00\ncall mum" in await private(plain_bot, "/tasks")
    assert await private(plain_bot, "/cancel 1") == "cancelled #1 (reminder, Fri 20 Nov, 18:00): call mum"
    assert plain_bot.signal.sent[-1][0] == "+15555550111" and store.pending_reminders("uuid-alice") == []


async def test_list_times_are_in_the_configured_zone(plain_bot, cfg, store):
    cfg.timezone = "Europe/Berlin"
    store.add_reminder(creator="uuid-alice", chat="G==", due=at(2026, 11, 20, 18, 0), text="book the table")
    assert "**#1** · reminder · Fri 20 Nov, 10:00\nbook the table" in await in_group(plain_bot, "/tasks")


@pytest.mark.parametrize("text", ["cancel the headlines", "/cancelled", "/tasksplease", "what tasks are there"])
async def test_tasks_and_cancel_lookalikes_go_to_the_llm(plain_bot, text):
    assert await in_group(plain_bot, text) == "llm"


def test_help_lists_the_settings_surfaces(cfg):
    text = help_text(cfg)
    assert "/settings" in text and "/persona" in text
    assert "web searches per reply" in text
    assert "redo it with up to 20" not in text  # web search is off in the test deployment
    cfg.set("search_provider", "brave")
    assert "redo it with up to 20" in help_text(cfg)
    assert "/admin" not in text  # groups never see the operator surface exists
    assert "/admin settings" in help_text(cfg, private=True)


# --- command payloads and CLI seams ---

def test_raw_command_preserves_newlines_in_payloads():
    """Persona text keeps its newlines — the mention token is stripped and
    everything else arrives verbatim."""
    from sigbot.bot import command_of, raw_command

    payload = raw_command("@sigbot /persona set line one\nline two", "sigbot")
    assert payload == "/persona set line one\nline two"
    assert command_of("@sigbot   HELP   Please", "sigbot") == "help please"  # verbs still normalize


def test_probed_roles_reads_the_settings_backed_config(tmp_path):
    """`sigbot models test` reads model roles through the settings-backed config — pin the seam."""
    from sigbot.cli import live_settings, probed_roles
    from sigbot.config import load_config
    from sigbot.store import Store

    (tmp_path / "config.yaml").write_text(
        "signal_api_url: http://s\nbot_number: '+15555550100'\nbot_uuid: u\n"
        "llm_base_url: http://l\nllm_api_key: k\ntimezone: UTC\nmodel: m/x\nmodels: [m/x, n/y]\n"
        f"db_path: {tmp_path / 'test.db'}\n"
        "transcribe_models: [q/w]\n")
    cfg = live_settings(load_config(str(tmp_path / "config.yaml")))
    roles = probed_roles(cfg)
    assert roles["text"] == {"m/x", "n/y"} and roles["audio"] == {"q/w"}
    assert "m/x" in roles["image"]  # vision_model empty: the chat model sees photos


async def test_version_command_hides_the_baseline_on_a_release(cfg, store, signal, monkeypatch):
    import sigbot.version as version

    monkeypatch.setattr(version, "PUBLIC_BASELINE", version.VERSION)  # a release incorporates itself
    bot = Bot(cfg, store, signal, echo)
    await bot.handle(make_msg(text="@sigbot /version"), "G==", "/version")
    import re
    text = signal.sent[-1][1]
    assert text.startswith(f"sigbot {version.VERSION} — running since ")
    assert re.search(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", text)  # the deploy datetime is always there
    assert "Public baseline" not in text


async def test_version_command_shows_the_baseline_on_a_development_build(cfg, store, signal, monkeypatch):
    import sigbot.version as version

    monkeypatch.setattr(version, "PUBLIC_BASELINE", "0.1.0")  # a dev build incorporates an older release
    bot = Bot(cfg, store, signal, echo)
    await bot.handle(make_msg(text="@sigbot /version"), "G==", "/version")
    assert signal.sent[-1][1].endswith("\nPublic baseline: 0.1.0")


async def test_version_and_help_use_the_configured_bot_name(store, signal):
    from fakes import make_cfg
    from sigbot.version import VERSION

    cfg = make_cfg(store, bot_name="Alfred")
    bot = Bot(cfg, store, signal, echo)
    await bot.handle(make_msg(text="@Alfred /version"), "G==", "@Alfred /version")
    assert signal.sent[-1][1].startswith(f"Alfred (sigbot {VERSION}) — running since ")
    text = help_text(cfg)
    assert "hi, I'm Alfred" in text and "(@Alfred)" in text and "file with @Alfred" in text
    assert "sigbot" not in text


def test_version_matches_pyproject():
    import tomllib
    from pathlib import Path as _Path

    from sigbot.version import VERSION

    root = _Path(__file__).parent.parent
    pyproject = tomllib.loads((root / "pyproject.toml").read_text())
    assert VERSION == pyproject["project"]["version"]
    lock = (root / "uv.lock").read_text()
    assert f'name = "sigbot"\nversion = "{VERSION}"' in lock


async def test_admin_usage_says_where_sigbot_config_runs(cfg, store, signal):
    bot = Bot(cfg, store, signal, echo)
    dm = make_msg(group_id=None, text="/admin")
    await bot.handle(dm, dm.sender_uuid, "/admin")
    text = signal.sent[-1][1]
    assert "on the host" not in text
    assert "docker compose exec bot sigbot config" in text


def test_help_advertises_the_version_command():
    from fakes import make_cfg

    text = help_text(make_cfg())
    assert "/version" in text


# --- /usage ---

async def test_usage_command_answers_with_counts(cfg, store, signal):
    cfg.set("model_contexts", ["test/model=128000"])
    bot = Bot(cfg, store, signal, echo)
    import time as _time
    now = int(_time.time())
    store.record_usage("reply", "test/model", "G==", 5000, 250, False, now)
    store.record_usage("search", "", "G==", 0, 0, False, now)
    store.record_usage("search", "", "G==", 0, 0, False, now)

    await bot.handle(make_msg(text="/usage"), "G==", "/usage")

    text = signal.sent[0][1]
    assert "tokens this month: 5.0k in · 250 out" in text
    assert "web searches this month: 2" in text
    assert "this chat: 5.2k of 128.0k tokens in context (4% full)" in text
    assert "rough estimate" not in text


async def test_usage_marks_estimates_and_undeclared_windows(cfg, store, signal):
    bot = Bot(cfg, store, signal, echo)  # no model_contexts: the window is undeclared
    import time as _time
    store.record_usage("reply", "test/model", "G==", 4000, 100, True, int(_time.time()))

    await bot.handle(make_msg(text="/usage"), "G==", "/usage")

    text = signal.sent[0][1]
    assert "this chat: 4.1k tokens in context (rough estimate)" in text
    assert "% full" not in text  # no declared window, no invented percentage


async def test_usage_without_any_reply_says_so(cfg, store, signal):
    bot = Bot(cfg, store, signal, echo)
    await bot.handle(make_msg(text="/usage"), "G==", "/usage")
    text = signal.sent[0][1]
    assert "no reply metered yet" in text
    # content-freedom: nothing but counts — no member names, no message text
    assert "Alice" not in text


async def test_usage_in_help_text(cfg):
    assert "/usage" in help_text(cfg)


async def test_admin_erase_reply_promises_nothing_about_backup_timing(cfg, store, signal, tmp_path):
    from sigbot import groups as gl

    cfg.memory_dir = str(tmp_path / "memory")
    store.mark_first_seen("G==", 100)
    store.note_absent("G==", 200)
    store.note_absent("G==", 300)  # second sighting: removed
    bot = Bot(cfg, store, signal, echo)
    command = f"/admin erase {gl.handle_of('G==')}"
    dm = make_msg(group_id=None, text=command)
    await bot.handle(dm, dm.sender_uuid, command)
    text = signal.sent[-1][1]
    assert text.startswith("erased — nothing live remains") and "own retention" in text
    assert "14 days" not in text and "rotate" not in text


def test_inspect_image_has_a_photo_ack():
    assert ack_text("inspect_image") == "looking closer at the photo 🔍"
