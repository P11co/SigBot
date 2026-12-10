import pytest
from fakes import make_msg

from sigbot.models import Mention
from sigbot.router import Router

BOT_MENTION = (Mention("uuid-bot", "+15555550100", 0, 1),)


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


@pytest.fixture
def setup(cfg, store):
    calls = []

    async def handler(msg, chat, text):
        calls.append((msg, chat, text))

    clock = Clock()
    return Router(cfg, store, handler, clock=clock), calls, clock


async def test_logs_group_message_without_responding(setup, store):
    router, calls, _ = setup
    await router.on_message(make_msg(text="just chatting"))
    assert calls == []
    assert [r["text"] for r in store.recent("G==", 10)] == ["just chatting"]


async def test_mention_triggers_handler_with_rendered_text(setup, store):
    router, calls, _ = setup
    await router.on_message(make_msg(text="￼ hi", mentions=BOT_MENTION))
    await router.workers.idle()
    assert len(calls) == 1
    _, chat, text = calls[0]
    assert chat == "G=="
    assert text == "@sigbot hi"
    assert store.recent("G==", 1)[0]["sender_name"] == "Alice"


async def test_other_groups_are_ignored_entirely(setup, store):
    router, calls, _ = setup
    await router.on_message(make_msg(group_id="OTHER", mentions=BOT_MENTION))
    assert calls == []
    assert store.recent("OTHER", 10) == []


async def test_direct_messages_only_from_the_dm_allowlist(setup, cfg, store):
    router, calls, _ = setup
    cfg.dm_allowlist = ["uuid-alice"]
    await router.on_message(make_msg(timestamp=1, group_id=None, text="hey no mention needed"))
    await router.on_message(make_msg(timestamp=2, group_id=None, sender_uuid="uuid-bob", sender_number="+15555550122"))
    await router.on_message(make_msg(timestamp=3, group_id=None, sender_uuid="uuid-stranger", sender_number="+999"))
    await router.workers.idle()
    assert [(chat, text) for _, chat, text in calls] == [("uuid-alice", "hey no mention needed")]
    assert [r["text"] for r in store.recent("uuid-alice", 10)] == ["hey no mention needed"]
    assert store.recent("uuid-bob", 10) == [] and store.recent("uuid-stranger", 10) == []


async def test_direct_messages_ignored_when_allowlist_empty(setup, store):
    router, calls, _ = setup
    await router.on_message(make_msg(group_id=None, text="hey"))
    assert calls == [] and store.recent("uuid-alice", 10) == []

async def test_ignores_own_messages(setup, store):
    router, calls, _ = setup
    await router.on_message(make_msg(sender_uuid="uuid-bot", mentions=BOT_MENTION))
    assert calls == []
    assert store.recent("G==", 10) == []


async def test_nothing_is_dropped_in_a_burst(setup):
    # The per-sender cooldown is gone: rapid-fire messages are never dropped — each is admitted
    # and queued, in order, however close together they arrive.
    router, calls, clock = setup
    m = dict(text="￼", mentions=BOT_MENTION)
    await router.on_message(make_msg(timestamp=1, **m))
    await router.on_message(make_msg(timestamp=2, **m))
    await router.on_message(make_msg(timestamp=3, sender_uuid="uuid-bob", **m))
    await router.on_message(make_msg(timestamp=4, **m))
    await router.workers.idle()
    assert [msg.timestamp for msg, _, _ in calls] == [1, 2, 3, 4]


async def test_daily_cap(cfg, store):
    cfg.daily_cap = 1
    calls = []

    async def handler(*args):
        calls.append(args)

    clock = Clock()
    router = Router(cfg, store, handler, clock=clock)
    for ts in (1, 2):
        await router.on_message(make_msg(timestamp=ts, text="￼", mentions=BOT_MENTION))
    await router.workers.idle()
    assert len(calls) == 1
    clock.t += 86400  # next day: the cap resets
    await router.on_message(make_msg(timestamp=3, text="￼", mentions=BOT_MENTION))
    await router.workers.idle()
    assert len(calls) == 2


async def test_new_sender_is_learned_from_their_profile_name(setup, cfg, store):
    router, calls, _ = setup
    await router.on_message(make_msg(timestamp=1, sender_uuid="uuid-sara", sender_number=None, sender_name="Sara", text="hi all"))
    assert cfg.name_of("uuid-sara") == "Sara"
    assert cfg.member_id("sara") == "uuid-sara"
    await router.on_message(make_msg(timestamp=2, text="￼ hey", mentions=(Mention("uuid-sara", None, 0, 1),)))
    assert store.recent("G==", 1)[0]["text"] == "@Sara hey"


# --- replies to sigbot's own messages (no @mention) ---

from sigbot.models import Quote  # noqa: E402

BOT_QUOTE = Quote(500, "uuid-bot", None, "who had the rib eye?")


def gated(cfg, store, verdict):
    calls, asked = [], []

    async def handler(msg, chat, text):
        calls.append(text)

    async def gate(bot_text, sender, reply):
        asked.append((bot_text, sender, reply))
        return verdict

    return Router(cfg, store, handler, clock=Clock(), gate=gate), calls, asked


async def test_reply_to_sigbot_is_answered_when_the_gate_says_so(cfg, store):
    store.add_message(ts=500, chat="G==", sender="uuid-bot", sender_name="sigbot", text="**who** had the rib eye?",
                      is_bot=True)
    router, calls, asked = gated(cfg, store, True)
    await router.on_message(make_msg(text="Chris had it", quote=BOT_QUOTE))
    await router.workers.idle()
    assert calls == ["Chris had it"]
    assert asked == [("**who** had the rib eye?", "Alice", "Chris had it")]  # sigbot's text as logged


async def test_reply_the_gate_turns_down_is_only_logged(cfg, store):
    router, calls, asked = gated(cfg, store, False)
    await router.on_message(make_msg(text="lol", quote=BOT_QUOTE))
    assert calls == [] and len(asked) == 1
    assert store.recent("G==", 10)[-1]["text"] == "lol"
    assert asked[0][0] == "who had the rib eye?"  # falls back to the quote's text when not logged


async def test_turned_down_reply_does_not_use_the_daily_cap(cfg, store):
    # a reply the gate rejects never reaches admission, so it can't spend the money fuse
    cfg.daily_cap = 1
    router, calls, _ = gated(cfg, store, False)
    await router.on_message(make_msg(text="lol", quote=BOT_QUOTE))
    await router.on_message(make_msg(text="lol again", quote=BOT_QUOTE))
    await router.on_message(make_msg(text="￼ now?", mentions=BOT_MENTION))
    await router.workers.idle()
    assert len(calls) == 1


async def test_mentions_skip_the_gate(cfg, store):
    router, calls, asked = gated(cfg, store, False)
    await router.on_message(make_msg(text="￼ thanks", mentions=BOT_MENTION, quote=BOT_QUOTE))
    await router.workers.idle()
    assert len(calls) == 1 and asked == []


async def test_replies_to_people_never_reach_the_gate(cfg, store):
    router, calls, asked = gated(cfg, store, True)
    await router.on_message(make_msg(text="same", quote=Quote(400, "uuid-bob", None, "pizza?")))
    assert calls == [] and asked == []


async def test_private_chat_needs_no_gate(cfg, store):
    cfg.dm_allowlist = ["uuid-alice"]
    router, calls, asked = gated(cfg, store, False)
    await router.on_message(make_msg(group_id=None, text="lol", quote=BOT_QUOTE))
    await router.workers.idle()
    assert len(calls) == 1 and asked == []


async def test_without_a_gate_every_reply_to_sigbot_is_answered(cfg, store):
    calls = []

    async def handler(msg, chat, text):
        calls.append(text)

    router = Router(cfg, store, handler, clock=Clock())
    await router.on_message(make_msg(text="lol", quote=BOT_QUOTE))
    await router.workers.idle()
    assert calls == ["lol"]


# --- several groups ---

async def test_every_listed_group_is_served_and_others_ignored(cfg, store):
    cfg.group_ids = ["G==", "B=="]
    calls = []

    async def handler(msg, chat, text):
        calls.append(chat)

    router = Router(cfg, store, handler, clock=Clock())
    await router.on_message(make_msg(group_id="B==", text="￼ hi", mentions=BOT_MENTION))
    router.clock.t += 60
    await router.on_message(make_msg(group_id="X==", text="￼ hi", mentions=BOT_MENTION))
    await router.workers.idle()
    assert calls == ["B=="]
    assert store.recent("X==", 10) == []  # unserved groups aren't even logged


async def test_group_members_are_learned_per_group(cfg, store):
    cfg.group_ids = ["G==", "B=="]

    async def handler(*args):
        pass

    router = Router(cfg, store, handler, clock=Clock())
    await router.on_message(make_msg(group_id="B==", sender_uuid="uuid-bob", text="yo"))
    await router.on_message(make_msg(group_id=None, sender_uuid="uuid-alice", text="dm"))
    assert cfg.group_members == {"B==": ["uuid-bob"]}


async def test_routing_transcription_takes_the_script_from_recent_chat(cfg, store):
    """The voice note's own text is empty, so the hint must come from recent chat text."""
    from fakes import make_msg
    from sigbot.models import Attachment, Quote
    from sigbot.router import Router

    store.add_message(ts=900, chat="G==", sender="uuid-bob", sender_name="Bob", text="내일 뭐해?")
    calls = []

    class Transcriber:
        enabled = True
        async def __call__(self, attachment, script=None):
            calls.append(script)
            return {"text": "hello", "seconds": 1}

    async def handler(msg, chat, text):
        pass

    router = Router(cfg, store, handler, transcriber=Transcriber())
    voice = Attachment("vn", "audio/aac", is_voice_note=True)
    msg = make_msg(text="", attachments=(voice,), quote=Quote(800, "uuid-bot", None, "answer me"))
    await router.on_message(msg)
    assert calls == ["HANGUL"], "the recent chat's script must reach the transcriber on the routing path"
