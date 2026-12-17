"""The settings backbone: registry, seeding, layering, validation, migrations. Values here are
invented."""
import json
import sqlite3

import pytest

from sigbot.config import LEGACY_YAML_KEYS, Config
from sigbot.settings import DEFINITIONS, LEGACY_KEYS, SEEDED_KEY, Settings, SettingsError
from sigbot.store import Store


def make_settings(tmp_path, legacy=None, persona_text=None, yaml_persona=True):
    cfg = Config(signal_api_url="http://s", bot_number="1", bot_uuid="u",
                 llm_base_url="http://l", llm_api_key="k", model="m")
    path = tmp_path / "persona.md"
    if persona_text is not None and yaml_persona:
        path.write_text(persona_text)
    cfg.persona_path = str(path)
    cfg.legacy.update(legacy or {})
    return Settings(Store(":memory:"), cfg)


# --- the registry itself ---

def test_registry_keys_are_unique_scoped_and_typed():
    assert len(DEFINITIONS) == len(set(DEFINITIONS))
    for defn in DEFINITIONS.values():
        assert defn.scope in ("deployment", "chat", "layered")
        assert defn.kind in (str, int, float, bool, list, dict)
        assert defn.description
        # the declared default must pass the definition's own validation
        assert defn.validate(defn.default) == "", defn.key


def test_legacy_key_sets_agree():
    """config.py decides which yaml keys are legacy; settings.py maps them to settings keys.
    The two lists can't drift: every legacy yaml key is mapped except group_id (folded into
    group_ids) and cooldown_seconds (tolerated so an existing config.yaml still loads, but inert)."""
    assert LEGACY_YAML_KEYS - {"group_id", "cooldown_seconds"} == set(LEGACY_KEYS)
    assert set(LEGACY_KEYS.values()) <= set(DEFINITIONS)


# --- seeding and migration ---

def test_fresh_install_seeds_pure_defaults(tmp_path):
    s = make_settings(tmp_path)
    assert s.daily_cap == 200 and s.journal_hour == 4
    assert s.max_tool_rounds == 5 and s.max_searches_per_reply == 2 and s.max_reply_tokens == 8192
    assert s.voice_models == []  # voice replies are opt-in
    # deciders are opt-in: no model, so the reply gate answers everything and honesty never asks
    assert s.get("decider.reply_gate.model") == "" and s.get("decider.reply_gate.fallback_model") == ""
    assert s.get("decider.reply_gate.thresholds") == {}
    assert s.get("decider.reply_gate.mode") == "live"
    assert s.get("decider.honesty.model") == "" and s.get("decider.honesty.fallback_model") == ""
    assert s.get("decider.honesty.mode") == "off"
    assert s.overnight_receipts is True
    assert s.persona == ""  # no persona.md at the configured path


def test_legacy_config_values_overlay_the_defaults(tmp_path):
    s = make_settings(tmp_path, legacy={
        "daily_cap": 42, "ack_seconds": 1.5, "models": ["a/one", "b/two"],
        "reply_gate_model": "x/decider", "reply_gate_daily_cap": 7,
        "reply_gate_thresholds": {"x/decider": 0.9}, "journal_hour": 3,
    })
    assert s.daily_cap == 42 and s.ack_seconds == 1.5 and s.journal_hour == 3
    assert s.models == ["a/one", "b/two"]
    assert s.get("decider.reply_gate.model") == "x/decider"
    assert s.get("decider.reply_gate.daily_cap") == 7
    assert s.get("decider.reply_gate.thresholds") == {"x/decider": 0.9}


def test_group_id_and_group_ids_merge_in_order_without_duplicates(tmp_path):
    s = make_settings(tmp_path, legacy={"group_id": "G1", "group_ids": ["G2", "G1", "G3"]})
    assert s.group_ids == ["G1", "G2", "G3"]
    assert s.serves("G1") and s.serves("G3") and not s.serves("G4")


def test_persona_bootstraps_from_the_file_once(tmp_path):
    s = make_settings(tmp_path, persona_text="you are a test persona")
    assert s.persona == "you are a test persona"


def test_missing_persona_file_is_fine(tmp_path):
    assert make_settings(tmp_path).persona == ""


# --- layering ---

def test_layered_reads_chat_then_deployment_then_default(tmp_path):
    s = make_settings(tmp_path)
    assert s.for_chat("G==").overnight_receipts is True  # declared default
    s.set("overnight_receipts", False)                  # deployment row
    assert s.for_chat("G==").overnight_receipts is False
    assert s.for_chat("other").overnight_receipts is False
    s.set("overnight_receipts", True, chat="G==")       # chat row wins
    assert s.for_chat("G==").overnight_receipts is True
    assert s.for_chat("other").overnight_receipts is False
    s.reset("overnight_receipts", chat="G==")           # drops back to the deployment row
    assert s.for_chat("G==").overnight_receipts is False
    s.reset("overnight_receipts")                       # deployment back to the default
    assert s.overnight_receipts is True


def test_search_cap_is_layered_and_member_writable(tmp_path):
    s = make_settings(tmp_path)
    assert DEFINITIONS["max_searches_per_reply"].scope == "layered"
    assert DEFINITIONS["max_searches_per_reply"].chat_writable is True
    assert s.for_chat("G==").max_searches_per_reply == 2
    s.set("max_searches_per_reply", 5)                 # the deployment-wide default
    assert s.for_chat("G==").max_searches_per_reply == 5
    s.set("max_searches_per_reply", 1, chat="G==")     # one chat's group-wide override
    assert s.for_chat("G==").max_searches_per_reply == 1
    assert s.for_chat("H==").max_searches_per_reply == 5
    s.reset("max_searches_per_reply", chat="G==")
    assert s.for_chat("G==").max_searches_per_reply == 5


def test_search_cap_accepts_zero_to_twenty_for_every_writer(tmp_path):
    s = make_settings(tmp_path)
    for chat in (None, "G=="):
        for good in (0, 20):
            s.set("max_searches_per_reply", good, chat=chat)
            actual = s.chat_value(chat, "max_searches_per_reply") if chat else s.max_searches_per_reply
            assert actual == good
        for bad in (-1, 21):
            before = s.chat_value(chat, "max_searches_per_reply") if chat else s.max_searches_per_reply
            with pytest.raises(SettingsError, match="0-20"):
                s.set("max_searches_per_reply", bad, chat=chat)
            after = s.chat_value(chat, "max_searches_per_reply") if chat else s.max_searches_per_reply
            assert after == before


def test_chat_scope_values_have_no_deployment_layer(tmp_path):
    s = make_settings(tmp_path)
    s.set("persona_extra", "be chaotic", chat="G==")
    assert s.for_chat("G==").persona_extra == "be chaotic"
    assert s.for_chat("other").persona_extra == ""
    with pytest.raises(SettingsError, match="only exists per chat"):
        s.set("persona_extra", "nope")


def test_deployment_scope_values_cant_be_set_per_chat(tmp_path):
    s = make_settings(tmp_path)
    with pytest.raises(SettingsError, match="can't be set per chat"):
        s.set("daily_cap", 5, chat="G==")


# --- validation ---

def test_invalid_writes_change_nothing(tmp_path):
    s = make_settings(tmp_path)
    before = s.daily_cap
    for key, value, match in [
        ("daily_cap", "lots", "whole number"), ("daily_cap", 0, "1 or more"),
        ("daily_cap", True, "whole number"), ("journal_hour", 25, "0-23"),
        ("overnight_receipts", "yes", "true or false"), ("models", "a/b", "list"),
        ("decider.reply_gate.mode", "sometimes", "one of"),
        ("no_such_key", 1, "unknown setting"),
    ]:
        with pytest.raises(SettingsError, match=match):
            s.set(key, value)
    assert s.daily_cap == before
    assert s.get("decider.reply_gate.mode") == "live"


def test_int_is_accepted_for_float_and_stored_as_float(tmp_path):
    s = make_settings(tmp_path)
    s.set("ack_seconds", 3)
    assert s.ack_seconds == 3.0 and isinstance(s.ack_seconds, float)


def test_writes_are_visible_immediately_and_persist(tmp_path):
    store = Store(":memory:")
    cfg = Config(signal_api_url="http://s", bot_number="1", bot_uuid="u",
                 llm_base_url="http://l", llm_api_key="k", model="m")
    cfg.persona_path = str(tmp_path / "none.md")
    s = Settings(store, cfg)
    s.set("daily_cap", 99)
    assert s.daily_cap == 99  # the cache, before any reload
    again = Settings(store, cfg)  # a second object on the same database sees the write
    assert again.daily_cap == 99


# --- schema migrations ---

def test_fresh_database_starts_at_the_current_version():
    store = Store(":memory:")
    assert store.db.execute("SELECT version FROM schema_version").fetchone()["version"] == store.CURRENT_SCHEMA


def test_legacy_database_migrates_model_picks_and_drops_the_old_table(tmp_path):
    db_path = tmp_path / "old.db"
    raw = sqlite3.connect(db_path)
    raw.execute("CREATE TABLE messages (ts INTEGER, chat TEXT, sender TEXT, sender_name TEXT, text TEXT,"
                " attachments TEXT, is_bot INTEGER, edited INTEGER, edit_ts INTEGER, previews TEXT,"
                " PRIMARY KEY (ts, sender))")
    raw.execute("INSERT INTO messages VALUES (1, 'G==', 'u', 'Alice', 'hi', '[]', 0, 0, 0, '[]')")
    raw.execute("CREATE TABLE chat_models (chat TEXT, kind TEXT, model TEXT, PRIMARY KEY (chat, kind))")
    raw.execute("INSERT INTO chat_models VALUES ('G==', 'chat', 'a/one')")
    raw.execute("INSERT INTO chat_models VALUES ('G==', 'think', 'gemini-x')")
    raw.commit()
    raw.close()

    store = Store(db_path)
    rows = store.all_chat_settings()
    assert {(r["chat"], r["key"]): json.loads(r["value"]) for r in rows} == {
        ("G==", "model.chat"): "a/one", ("G==", "model.think"): "gemini-x"}
    tables = {r["name"] for r in store.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "chat_models" not in tables
    assert store.db.execute("SELECT version FROM schema_version").fetchone()["version"] == Store.CURRENT_SCHEMA


def test_warnings_name_the_legacy_keys(tmp_path):
    s = make_settings(tmp_path, legacy={"daily_cap": 5, "journal_hour": 3})
    warnings = s.warnings_for_legacy({"daily_cap": 5, "journal_hour": 3})
    assert len(warnings) == 2
    assert any("'daily_cap'" in w and "ignored" in w for w in warnings)
    assert any("'journal_hour'" in w for w in warnings)


def test_legacy_keys_seed_silently_then_warn_on_later_startups(tmp_path):
    """First start: keys are consumed without a complaint. Every startup after, the same keys
    are dead weight in the file — the warning names them as ignored."""
    cfg = Config(signal_api_url="http://s", bot_number="1", bot_uuid="u",
                 llm_base_url="http://l", llm_api_key="k", persona_path=str(tmp_path / "none.md"))
    cfg.legacy.update({"daily_cap": 5})
    store = Store(tmp_path / "s.db")
    first = Settings(store, cfg)
    assert first.first_run is True  # seeding startup: the keys are consumed, no warnings due
    second = Settings(store, cfg)
    assert second.first_run is False
    warnings = second.warnings_for_legacy(cfg.legacy)
    assert len(warnings) == 1 and "daily_cap" in warnings[0] and "ignored" in warnings[0]


def test_memory_people_in_prompt_reads_live_when_cfg_is_attached(tmp_path):
    from sigbot.memory import MemoryStore

    store = Store(":memory:")
    cfg = Config(signal_api_url="http://s", bot_number="1", bot_uuid="u",
                 llm_base_url="http://l", llm_api_key="k")
    settings = Settings(store, cfg)
    memory = MemoryStore(tmp_path / "mem", store, people_in_prompt=20, cfg=settings)
    settings.set("memory_people_in_prompt", 3)
    assert memory.cfg.memory_people_in_prompt == 3  # a restart is no longer needed to change the bound


# --- seeding robustness and validation ---

def file_settings(tmp_path, cfg, name="sigbot.db"):
    return Store(str(tmp_path / name)), cfg


def test_an_interrupted_seed_rolls_back_and_the_next_start_retries(tmp_path):
    """A crash mid-seed must not skip the legacy overlay forever."""
    cfg = Config(signal_api_url="http://s", bot_number="1", bot_uuid="u",
                 llm_base_url="http://l", llm_api_key="k", model="m")
    cfg.persona_path = str(tmp_path / "persona.md")
    cfg.legacy.update({"model": "x/legacy", "daily_cap": 99})

    store, _ = file_settings(tmp_path, cfg)

    class CrashProxy:
        """Forwards everything to the real connection except the Nth settings insert."""

        def __init__(self, real):
            self.real = real
            self.n = 0

        def execute(self, sql, *args, **kwargs):
            if sql.startswith("INSERT INTO settings"):
                self.n += 1
                if self.n == 20:  # defaults and the first legacy writes landed — the worst moment
                    raise sqlite3.OperationalError("injected crash")
            return self.real.execute(sql, *args, **kwargs)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return self.real.__exit__(*exc)

        def __getattr__(self, name):
            return getattr(self.real, name)

    real_db = store.db
    store.db = CrashProxy(real_db)
    with pytest.raises(sqlite3.OperationalError):
        Settings(store, cfg)
    store.db = real_db
    # nothing half-landed: no marker, none of the seed rows — the transaction rolled back
    assert store.all_settings() == {}

    second = Settings(store, cfg)  # same database: the seed retries as a whole
    assert second.model == "x/legacy" and second.daily_cap == 99
    assert second.first_run is True  # the retry IS the seeding startup — migration-day semantics hold
    third = Settings(store, cfg)
    assert third.first_run is False and third.model == "x/legacy"  # and it never seeds again


def test_an_unreadable_persona_does_not_wedge_the_seed(tmp_path, monkeypatch):
    cfg = Config(signal_api_url="http://s", bot_number="1", bot_uuid="u",
                 llm_base_url="http://l", llm_api_key="k", model="m")
    persona = tmp_path / "persona.md"
    persona.write_text("seed persona")
    cfg.persona_path = str(persona)

    original = type(persona).read_text
    def boom(self, *a, **k):
        raise OSError("disk ate it")
    monkeypatch.setattr(type(persona), "read_text", boom)
    store, _ = file_settings(tmp_path, cfg)
    seeded = Settings(store, cfg)  # the seed completes despite the unreadable file
    assert seeded.first_run is True
    monkeypatch.setattr(type(persona), "read_text", original)
    again = Settings(store, cfg)
    assert again.first_run is False  # the marker landed — it never re-seeds


def test_legacy_values_validate_during_seeding(tmp_path):
    """A malformed yaml value must not poison the database."""
    cfg = Config(signal_api_url="http://s", bot_number="1", bot_uuid="u",
                 llm_base_url="http://l", llm_api_key="k", model="m")
    cfg.persona_path = str(tmp_path / "persona.md")
    cfg.legacy.update({"daily_cap": "5"})  # a string where a number belongs
    store, _ = file_settings(tmp_path, cfg)
    seeded = Settings(store, cfg)
    assert seeded.daily_cap == 200  # the declared default, not the malformed yaml string
    cfg.legacy["daily_cap"] = 42
    store2 = Store(str(tmp_path / "second.db"))
    assert Settings(store2, cfg).daily_cap == 42  # a well-formed one still lands

    cfg.legacy.update({"daily_cap": 42, "max_searches_per_reply": 30})  # beyond the hard ceiling
    store3 = Store(str(tmp_path / "third.db"))
    assert Settings(store3, cfg).max_searches_per_reply == 2  # invalid legacy input keeps the default


def test_a_stored_search_cap_above_twenty_is_clamped_once(tmp_path, caplog):
    cfg = Config(signal_api_url="http://s", bot_number="1", bot_uuid="u",
                 llm_base_url="http://l", llm_api_key="k", model="m")
    cfg.persona_path = str(tmp_path / "persona.md")
    store = Store(str(tmp_path / "clamped.db"))
    store.write_setting("max_searches_per_reply", json.dumps(50))  # an old/raw deployment row
    store.write_setting(SEEDED_KEY, json.dumps(True))              # from a database that had finished seeding
    with caplog.at_level("WARNING"):
        seeded = Settings(store, cfg)
    assert seeded.max_searches_per_reply == 20
    assert json.loads(store.read_setting("max_searches_per_reply")) == 20
    assert "above the ceiling" in caplog.text and "G==" not in caplog.text


def test_content_validation_rejects_bad_shapes(tmp_path):
    """Contents of lists/dicts validate, not just the container."""
    cfg = make_settings(tmp_path)
    assert cfg.validate("decider.reply_gate.thresholds", {"m": "high"})  # not a probability
    assert cfg.validate("decider.reply_gate.thresholds", {"m": 1.5})  # out of range
    assert cfg.validate("decider.reply_gate.thresholds", {"m": 0.5}) == ""
    assert cfg.validate("voice_models", ["fish", "heygen"])  # strings, not {model: ...} dicts
    assert cfg.validate("voice_models", [{"model": "x/y"}]) == ""
    assert cfg.validate("models", ["a/b", 3])  # a non-string element
    float_key = next(k for k, d in DEFINITIONS.items() if d.kind is float)
    assert cfg.validate(float_key, float("nan"))
    assert cfg.validate(float_key, float("inf"))
    assert cfg.validate(float_key, 1.5) == ""


def test_every_legacy_yaml_key_round_trips_through_load_config(tmp_path):
    """Swapping two LEGACY_KEYS entries must fail the suite — every key is
    asserted end-to-end from a yaml file, not a hand-picked few."""
    import yaml as yaml_mod

    samples = {}
    for yaml_key, key in sorted(LEGACY_KEYS.items()):
        defn = DEFINITIONS[key]
        if defn.kind is str:
            samples[yaml_key] = f"value-for-{yaml_key}"
        elif defn.kind is bool:
            samples[yaml_key] = yaml_key.endswith("on") or len(yaml_key) % 2 == 0
        elif defn.kind is int:
            samples[yaml_key] = 5
        elif defn.kind is float:
            samples[yaml_key] = 0.5
        elif defn.kind is list:
            samples[yaml_key] = [f"{yaml_key}-entry"]
        else:
            samples[yaml_key] = {}
    # keys whose validation is stricter than the bare kind get valid contents
    for yaml_key, key in LEGACY_KEYS.items():
        defn = DEFINITIONS[key]
        if defn.kind is dict and "thresholds" in key:
            samples[yaml_key] = {"m/x": 0.5}
        if key == "voice_models":
            samples[yaml_key] = [{"model": "v/x"}]
        if key == "link_reader":
            samples[yaml_key] = "off"
        if key == "search_provider":
            samples[yaml_key] = "tavily"
        if key.endswith(".mode"):
            samples[yaml_key] = "shadow"
    samples.update({"signal_api_url": "http://s", "bot_number": "+15555550100", "bot_uuid": "u",
                    "llm_base_url": "http://l", "llm_api_key": "k", "timezone": "UTC"})
    path = tmp_path / "config.yaml"
    path.write_text(yaml_mod.safe_dump(samples))
    from sigbot.config import load_config

    raw = load_config(str(path))
    store, _ = file_settings(tmp_path, raw, "roundtrip.db")
    cfg = Settings(store, raw)
    missing = [k for k in LEGACY_KEYS if k not in samples]
    assert not missing, "every legacy key has a sample above"
    for yaml_key, key in LEGACY_KEYS.items():
        expected = samples[yaml_key]
        assert cfg.get(key) == expected, f"{yaml_key} → {key}: {cfg.get(key)!r} != {expected!r}"


def test_persona_file_is_read_once_at_seeding_and_never_again(tmp_path):
    """'once' must be real — after seeding the file is dead to the bot."""
    cfg = Config(signal_api_url="http://s", bot_number="1", bot_uuid="u",
                 llm_base_url="http://l", llm_api_key="k", model="m")
    persona = tmp_path / "persona.md"
    persona.write_text("the seeded persona")
    cfg.persona_path = str(persona)
    store, _ = file_settings(tmp_path, cfg)
    first = Settings(store, cfg)
    assert first.get("persona") == "the seeded persona"

    persona.write_text("EDITED — must never apply")  # the trap: editing the file after migration
    second = Settings(store, cfg)
    assert second.get("persona") == "the seeded persona"

    persona.unlink()  # even deleting it changes nothing — the database is the truth
    third = Settings(store, cfg)
    assert third.get("persona") == "the seeded persona"


def test_dead_yaml_warnings_fire_only_after_migration_day(tmp_path):
    """Inverting the first-run gate must fail the suite."""
    from sigbot.main import dead_yaml_warnings

    cfg = Config(signal_api_url="http://s", bot_number="1", bot_uuid="u",
                 llm_base_url="http://l", llm_api_key="k", model="m")
    cfg.persona_path = str(tmp_path / "persona.md")
    cfg.legacy.update({"daily_cap": 99})
    store, _ = file_settings(tmp_path, cfg)
    first = Settings(store, cfg)
    assert dead_yaml_warnings(first) == []  # first start: the keys are consumed, not ignored
    second = Settings(store, cfg)
    warnings = dead_yaml_warnings(second)
    assert len(warnings) == 1 and "daily_cap" in warnings[0]


def test_memory_people_bound_is_behavioral_not_cosmetic(tmp_path):
    """Reverting MemoryStore to a construction-time bound must fail this test —
    the snapshot itself is asserted, not the settings object."""
    from sigbot.memory import MemoryStore

    store = Store(":memory:")
    cfg = Config(signal_api_url="http://s", bot_number="1", bot_uuid="u",
                 llm_base_url="http://l", llm_api_key="k")
    settings = Settings(store, cfg)
    memory = MemoryStore(tmp_path / "mem", store, people_in_prompt=20, cfg=settings)
    folder = memory.folder("G==", "Pals", is_group=True)
    import time
    for i in range(4):
        path = folder / "people" / f"person{i}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"facts about person {i}")
        time.sleep(0.01)  # distinct mtimes — the newest-first sort must be deterministic
    assert memory.snapshot("G==").count("## people/") == 4  # the wide default injects them all
    settings.set("memory_people_in_prompt", 1)
    after = memory.snapshot("G==")
    assert after.count("## people/") == 1  # the live bound shaped the snapshot — no restart
    assert "person3" in after  # the newest survives


def test_search_config_imports_into_settings_once_and_never_resurrects(tmp_path):
    """Deployment carries search keys in env/config.yaml; after the migration they live in the
    database. A deliberately emptied setting must NOT refill from config on the next boot."""
    cfg = Config(signal_api_url="http://s", bot_number="1", bot_uuid="u",
                 llm_base_url="http://l", llm_api_key="k", timezone="UTC", model="m")
    cfg.search_api_keys = ["k1", "k2"]
    cfg.search_provider = ""
    store, _ = file_settings(tmp_path, cfg, "search-import.db")
    first = Settings(store, cfg)
    assert first.get("search_api_keys") == ["k1", "k2"]
    # keys without a provider import as-is; nothing guesses the provider, so search stays off
    assert first.get("search_provider") == ""

    # the operator empties the keys deliberately; a later boot must not resurrect them
    first.set("search_api_keys", [])
    again = Settings(store, cfg)
    assert again.get("search_api_keys") == []
    # and the already-seeded rows are not re-created either — the import ran exactly once
    assert again.get("search_provider") == ""


def test_secret_settings_never_render_their_values(tmp_path):
    """A key pasted into /admin settings must not echo back into the chat it was typed in."""
    from sigbot.setting_cmds import render_secret
    cfg = make_settings(tmp_path)
    cfg.set("search_api_keys", ["sk-secret-value"])
    assert "sk-secret-value" not in render_secret("search_api_keys", cfg.get("search_api_keys"))
    assert render_secret("search_api_keys", []) == "(empty)"
    assert render_secret("daily_cap", 200) == "200"  # non-secrets render normally
    # the full listing masks too
    from sigbot.setting_cmds import listing
    listing_text = listing(cfg)
    assert "sk-secret-value" not in listing_text
    assert "(hidden)" in listing_text


def test_search_keys_without_a_provider_warn_and_name_the_providers(tmp_path, caplog):
    cfg = Config(signal_api_url="http://s", bot_number="1", bot_uuid="u",
                 llm_base_url="http://l", llm_api_key="k", timezone="UTC", model="m")
    cfg.search_api_keys = ["k1"]
    with caplog.at_level("WARNING"):
        s = Settings(Store(":memory:"), cfg)
    assert s.get("search_api_keys") == ["k1"] and s.get("search_provider") == ""
    assert "no search provider" in caplog.text and "tavily, brave" in caplog.text


def test_search_keys_with_a_provider_import_both(tmp_path):
    cfg = Config(signal_api_url="http://s", bot_number="1", bot_uuid="u",
                 llm_base_url="http://l", llm_api_key="k", timezone="UTC", model="m")
    cfg.search_api_keys, cfg.search_provider = ["k1"], "brave"
    s = Settings(Store(":memory:"), cfg)
    assert s.get("search_api_keys") == ["k1"] and s.get("search_provider") == "brave"


def test_an_inert_yaml_key_still_loads(tmp_path):
    """cooldown_seconds is no setting, but an existing config.yaml that carries it must still load."""
    from sigbot.config import load_config

    path = tmp_path / "config.yaml"
    path.write_text("timezone: UTC\nmodel: m\ncooldown_seconds: 5\n")
    raw = load_config(path, {"SIGNAL_API_URL": "http://s", "BOT_NUMBER": "+1", "BOT_UUID": "u",
                             "LLM_BASE_URL": "http://l", "LLM_API_KEY": "k"})
    raw.persona_path = str(tmp_path / "persona.md")
    s = Settings(Store(":memory:"), raw)
    assert "cooldown_seconds" not in DEFINITIONS
    assert s.daily_cap == 200  # seeded normally; the inert key changed nothing


def test_existing_voice_words_are_never_overwritten(tmp_path):
    cfg = Config(signal_api_url="http://s", bot_number="1", bot_uuid="u",
                 llm_base_url="http://l", llm_api_key="k", model="m")
    store = Store(":memory:")
    store.write_setting("_meta.seeded", "true")
    store.write_setting("voice_words", json.dumps(["audio"]))
    assert Settings(store, cfg).voice_words == ["audio"]
    assert make_settings(tmp_path).voice_words == ["voice", "speak"]  # fresh installs keep the public default
