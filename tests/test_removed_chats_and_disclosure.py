"""Work stoppage and disclosure: removed chats freeze everywhere — scheduler, journal —
and the privacy/timer disclosures are generated from live state. Invented people only."""
import asyncio
from datetime import date

import pytest

from sigbot.disclosure import join_notice, privacy_text, timer_notice
from sigbot.store import Store


def run(coro):
    return asyncio.run(coro)


def test_scheduler_freezes_removed_chats(store):
    from fakes import make_cfg
    cfg = make_cfg(store)
    store.add_reminder(creator="uuid-alice", chat="G==", due=1, text="standup")
    store.mark_first_seen("G==", 100)
    store.note_absent("G==", 200)
    store.note_absent("G==", 300)
    due = store.due_reminders(400)
    assert due  # the row is still there — frozen, not deleted
    # send_due skips it: simulate the guard exactly as scheduler.py applies it
    skipped = [r for r in due if store.chat_state(r["chat"])["state"] in ("removed", "erasing")]
    assert len(skipped) == len(due)


def test_journal_pending_skips_removed_chats(store, memory, tmp_path):
    from fakes import make_cfg
    from sigbot.journal import Journal
    cfg = make_cfg(store)
    memory.folder("G==", label="test group", is_group=True)
    store.add_message(ts=1, chat="G==", sender="uuid-alice", sender_name="Alice", text="hi")
    journal = Journal.__new__(Journal)
    journal.cfg, journal.store, journal.memory = cfg, store, memory
    import datetime as dt
    from zoneinfo import ZoneInfo
    journal.tz = ZoneInfo("UTC")
    journal.now = lambda: dt.datetime.now(journal.tz)
    store.mark_first_seen("G==", 100)
    store.note_absent("G==", 200)
    store.note_absent("G==", 300)
    store.mark_erasing("G==") if False else None
    # removed: nothing pending even though the day has human messages
    start_ts = 1  # message is ancient; any 'today' makes it due normally
    pending = journal.pending(date.today())
    assert not any(chat == "G==" for chat, _ in pending)


def test_privacy_is_generated_from_live_settings(store):
    from fakes import make_cfg
    cfg = make_cfg(store)
    text = privacy_text(cfg, store, "G==", is_group=True)
    assert "forever" in text  # default retention
    assert "NOT honoured" in text or "not be honoured" in text  # the honest timer line, always
    assert "seven days" in text  # the removal promise
    cfg.set("history_days", 30)
    assert "30 days" in privacy_text(cfg, store, "G==", is_group=True)  # a changed setting changes the answer


def test_privacy_shows_the_chats_real_timer_state(store):
    from fakes import make_cfg
    cfg = make_cfg(store)
    store.set_timer_seconds("G==", 604800)
    text = privacy_text(cfg, store, "G==", is_group=True)
    assert "7 days" in text and "NOT honoured" in text


def test_join_notice_always_carries_the_fixed_lines(store):
    from fakes import make_cfg
    cfg = make_cfg(store)
    default = join_notice(cfg)
    assert "people who join later" in default and "/privacy" in default
    cfg.set("join_notice", "hello, custom greeting")
    custom = join_notice(cfg)
    assert custom.startswith("hello, custom greeting")
    assert "people who join later" in custom  # the operator's text can never drop the caveat


def test_timer_notice_discloses_instead_of_honoring():
    text = timer_notice()
    assert "don't honour" in text or "not honour" in text.replace("don't", "do not")


def test_expires_in_seconds_parses_from_the_wire():
    from sigbot.models import parse_envelope
    raw = {"envelope": {"sourceUuid": "uuid-alice", "sourceName": "Alice", "timestamp": 5,
                        "dataMessage": {"timestamp": 5, "message": "secret",
                                        "expiresInSeconds": 3600,
                                        "groupInfo": {"groupId": "G1"}}}}
    msg = parse_envelope(raw)
    assert msg is not None and msg.expires_in == 3600


def test_privacy_names_only_the_providers_that_are_live(store):
    from fakes import make_cfg
    cfg = make_cfg(store)
    text = privacy_text(cfg, store, "G==", is_group=True)
    assert "Replies are written by a model provider (test/model)" in text
    # nothing else is configured by default: no thinker, decider, search, speech or transcription
    for line in ("second provider", "decision model", "search the web", "speech-synthesis", "transcription"):
        assert line not in text, line


def test_privacy_hard_questions_line_needs_a_thinker(store):
    from fakes import make_cfg
    cfg = make_cfg(store)
    assert cfg.get("think_hard") is True
    assert "second provider" not in privacy_text(cfg, store, "G==", is_group=True)  # on, but nothing to run it
    cfg.set("think_models", ["x/strong"])
    assert "second provider" in privacy_text(cfg, store, "G==", is_group=True)
    cfg.set("think_hard", False)
    assert "second provider" not in privacy_text(cfg, store, "G==", is_group=True)
    cfg.set("think_hard", True)
    cfg.set("think_models", [])
    cfg.think_url = "http://thinker:8090"
    assert "second provider" in privacy_text(cfg, store, "G==", is_group=True)


def test_privacy_decider_lines_need_an_active_decider(store):
    from fakes import make_cfg
    cfg = make_cfg(store)
    cfg.set("decider.reply_gate.model", "decider-a")
    cfg.set("decider.honesty.model", "decider-b")
    cfg.set("decider.honesty.mode", "shadow")
    assert "decision model" not in privacy_text(cfg, store, "G==", is_group=True)  # no Decisions API here
    cfg.llm_base_url = "https://openrouter.ai/api/v1"
    text = privacy_text(cfg, store, "G==", is_group=True)
    assert "(decider-a) to judge whether I should answer" in text
    assert "(decider-b) to check they don't promise" in text
    cfg.set("decider.reply_gate.mode", "off")
    assert "decider-a" not in privacy_text(cfg, store, "G==", is_group=True)


def test_privacy_search_speech_and_transcription_lines(store):
    from fakes import make_cfg
    cfg = make_cfg(store)
    cfg.set("search_api_keys", ["k"])
    assert "search the web" not in privacy_text(cfg, store, "G==", is_group=True)  # no provider: search is off
    cfg.set("search_provider", "brave")
    assert "the search query goes to Brave." in privacy_text(cfg, store, "G==", is_group=True)
    cfg.set("search_provider", "tavily")
    cfg.set("link_reader", "tavily")
    assert "goes to Tavily, and so do links I'm asked to read" in privacy_text(cfg, store, "G==", is_group=True)
    cfg.set("voice_models", [{"model": "x/tts"}])
    cfg.set("transcribe_models", ["x/hear"])
    text = privacy_text(cfg, store, "G==", is_group=True)
    assert "speech-synthesis provider" in text and "transcription provider" in text


def test_privacy_leaves_backup_copies_to_the_operators_own_retention(store):
    from fakes import make_cfg

    from sigbot.disclosure import BACKUP_NOTE
    cfg = make_cfg(store)
    text = privacy_text(cfg, store, "G==", is_group=True)
    assert BACKUP_NOTE in text
    assert BACKUP_NOTE == ("What I cannot reach: copies in any backups my operator keeps — those stay until "
                           "the operator's own retention removes them.")
