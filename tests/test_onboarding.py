import pytest

from sigbot.config import load_config
from sigbot.onboarding import (
    DONE, TODO, WAITING, Account, BridgeStatus, ReplyModelStatus, adopt_saved, blocker, canonical_timezone, checklist,
    endpoint_error, match_timezones, needs_setup, outstanding, save_endpoint, save_identity, save_timezone,
    saved_identity, start_command, timezone_choices, timezone_error,
)
from sigbot.settings import Settings
from sigbot.store import Store

EVERYTHING = ("signal_api_url", "bot_number", "bot_uuid", "llm_base_url", "llm_api_key", "timezone")
BRIDGE_UP = BridgeStatus(checked=True, accounts=(Account("+15555550100", "uuid-bot"),))


def fresh(tmp_path, yaml="timezone: UTC\nmodel: m/x\n", env=None):
    """A config as a first-timer has it, plus an empty database next to it."""
    path = tmp_path / "config.yaml"
    path.write_text(yaml + f"db_path: {tmp_path / 'sigbot.db'}\npersona_path: {tmp_path / 'none.md'}\n")
    base = {"SIGNAL_API_URL": "http://signal", "LLM_BASE_URL": "http://llm/v1", "LLM_API_KEY": "key"}
    return load_config(path, base if env is None else env, optional=EVERYTHING)


def states(steps):
    return {step.key: step.state for step in steps}


def test_saved_identity_fills_a_config_that_names_no_account(tmp_path):
    cfg = fresh(tmp_path)
    store = Store(cfg.db_path)
    assert saved_identity(store) == ("", "")
    adopt_saved(cfg, store)
    assert (cfg.bot_number, cfg.bot_uuid) == ("", "") and "bot_number" in cfg.missing
    save_identity(store, "+15555550100", "uuid-bot")
    adopt_saved(cfg, store)
    assert (cfg.bot_number, cfg.bot_uuid) == ("+15555550100", "uuid-bot")
    assert "bot_number" not in cfg.missing and "bot_uuid" not in cfg.missing


def test_account_in_the_environment_wins_over_the_saved_one(tmp_path):
    env = {"SIGNAL_API_URL": "http://signal", "LLM_BASE_URL": "http://llm/v1", "LLM_API_KEY": "key",
           "BOT_NUMBER": "+15555550199", "BOT_UUID": "uuid-env"}
    cfg = fresh(tmp_path, env=env)
    store = Store(cfg.db_path)
    save_identity(store, "+15555550100", "uuid-saved")
    adopt_saved(cfg, store)
    assert (cfg.bot_number, cfg.bot_uuid) == ("+15555550199", "uuid-env")


def test_half_an_account_in_the_environment_is_not_completed_from_the_database(tmp_path):
    env = {"SIGNAL_API_URL": "http://signal", "LLM_BASE_URL": "http://llm/v1", "LLM_API_KEY": "key",
           "BOT_NUMBER": "+15555550199"}
    cfg = fresh(tmp_path, env=env)
    store = Store(cfg.db_path)
    save_identity(store, "+15555550100", "uuid-saved")
    adopt_saved(cfg, store)
    assert (cfg.bot_number, cfg.bot_uuid) == ("+15555550199", "")


def test_checklist_before_anything_is_set_up(tmp_path):
    cfg = fresh(tmp_path, yaml="", env={})
    steps = checklist(cfg, None, BridgeStatus())
    assert [step.key for step in steps] == [
        "database", "model_key", "timezone", "reply_model", "bridge", "account", "operator", "groups"]
    # only the database can be done first: everything typed into the checklist is saved in it
    assert states(steps) == {
        "database": TODO, "model_key": WAITING, "timezone": WAITING, "reply_model": WAITING, "bridge": TODO,
        "account": WAITING, "operator": WAITING, "groups": WAITING}
    assert steps[1].action == "model_key" and steps[2].action == "timezone"
    assert "SIGNAL_API_URL" in steps[4].summary
    assert needs_setup(cfg, None)
    assert [step.key for step in outstanding(steps)] == [
        "database", "model_key", "timezone", "reply_model", "bridge", "account", "operator"]


def test_model_endpoint_key_and_timezone_are_settled_in_the_checklist(tmp_path):
    cfg = fresh(tmp_path, yaml="model: m/x\n", env={"SIGNAL_API_URL": "http://signal"})
    settings = Settings(Store(cfg.db_path), cfg)
    steps = checklist(cfg, settings, BRIDGE_UP)
    assert states(steps)["model_key"] == TODO and steps[1].summary == "no endpoint or key yet"
    assert states(steps)["timezone"] == TODO and steps[2].summary == "not set"
    assert states(steps)["reply_model"] == WAITING and steps[3].summary == "needs the model endpoint and key"
    assert "no model endpoint and key, no timezone, no Signal account" in blocker(cfg)

    save_endpoint(settings.store, "https://models.example/v1", "sk-typed")
    save_timezone(settings.store, "Europe/Berlin")
    adopt_saved(cfg, settings.store)
    assert (cfg.llm_base_url, cfg.llm_api_key, cfg.timezone) == ("https://models.example/v1", "sk-typed", "Europe/Berlin")
    assert set(cfg.saved) == {"llm_base_url", "llm_api_key", "timezone"}
    steps = checklist(cfg, settings, BRIDGE_UP)
    assert states(steps)["model_key"] == DONE and steps[1].summary == "key for models.example (saved by setup)"
    assert states(steps)["timezone"] == DONE and steps[2].summary == "Europe/Berlin (saved by setup)"
    assert steps[1].action == "model_key" and steps[2].action == "timezone"  # still changeable here
    assert "sk-typed" not in "".join(step.summary + step.how for step in steps)
    assert blocker(cfg, ("llm_base_url", "llm_api_key", "timezone")) == ""

    # saving again replaces what was adopted before
    save_endpoint(settings.store, "https://other.example/v1", "sk-second")
    adopt_saved(cfg, settings.store)
    assert (cfg.llm_base_url, cfg.llm_api_key) == ("https://other.example/v1", "sk-second")

    # a fresh start reads the same values back
    again = fresh(tmp_path, yaml="model: m/x\n", env={"SIGNAL_API_URL": "http://signal"})
    adopt_saved(again, Store(again.db_path))
    assert (again.llm_base_url, again.llm_api_key, again.timezone) == ("https://other.example/v1", "sk-second", "Europe/Berlin")


def test_endpoint_key_and_timezone_in_the_files_win_and_are_changed_there(tmp_path):
    cfg = fresh(tmp_path)  # LLM_BASE_URL, LLM_API_KEY and timezone all set in the files
    settings = Settings(Store(cfg.db_path), cfg)
    save_endpoint(settings.store, "https://models.example/v1", "sk-typed")
    save_timezone(settings.store, "Europe/Berlin")
    adopt_saved(cfg, settings.store)
    assert (cfg.llm_base_url, cfg.llm_api_key, cfg.timezone) == ("http://llm/v1", "key", "UTC") and cfg.saved == ()
    steps = checklist(cfg, settings, BRIDGE_UP)
    assert steps[1].summary == "key for llm (from .env)" and steps[1].action == ""
    assert steps[2].summary == "UTC (from config.yaml)" and steps[2].action == ""
    assert "change them there" in steps[1].how and "change it there" in steps[2].how


def test_saved_key_is_only_used_with_the_endpoint_it_was_typed_for(tmp_path):
    env = {"SIGNAL_API_URL": "http://signal", "LLM_BASE_URL": "https://a.example/v1"}
    cfg = fresh(tmp_path, env=env)
    settings = Settings(Store(cfg.db_path), cfg)
    steps = checklist(cfg, settings, BRIDGE_UP)
    assert states(steps)["model_key"] == TODO and steps[1].summary == "no key for a.example"
    save_endpoint(settings.store, "https://a.example/v1", "sk-for-a")
    adopt_saved(cfg, settings.store)
    assert cfg.llm_api_key == "sk-for-a" and cfg.saved == ("llm_api_key",)

    # .env now names another host: the key typed for a.example is not sent there
    moved = fresh(tmp_path, env={**env, "LLM_BASE_URL": "https://b.example/v1"})
    adopt_saved(moved, settings.store)
    assert moved.llm_api_key == "" and "llm_api_key" in moved.missing
    assert blocker(moved, ("llm_base_url", "llm_api_key")).startswith("no model key — run `sigbot setup`")


def test_endpoint_and_timezone_input_checks():
    assert endpoint_error("https://openrouter.ai/api/v1") == "" and endpoint_error("http://localhost:11434/v1") == ""
    assert endpoint_error("openrouter.ai") and endpoint_error("sk-not-a-url") and endpoint_error("ftp://x/y")
    assert timezone_error("Europe/Berlin") == "" and "Mars/Olympus" in timezone_error("Mars/Olympus")
    assert canonical_timezone("europe/berlin") == "Europe/Berlin" and canonical_timezone("nowhere") == "nowhere"


def test_timezone_picker_choices_are_searchable_by_country_and_city():
    zones = {choice.zone for choice in timezone_choices()}
    assert {"Asia/Seoul", "Asia/Pyongyang", "Europe/Berlin", "UTC"} <= zones
    korea = {choice.zone for choice in match_timezones("Korea")}
    assert {"Asia/Seoul", "Asia/Pyongyang"} <= korea
    south = {choice.zone for choice in match_timezones("south korea")}
    assert "Asia/Seoul" in south and "Asia/Pyongyang" not in south
    assert "Europe/Berlin" in {choice.zone for choice in match_timezones("berlin")}
    assert [choice.zone for choice in match_timezones("UTC")] == ["UTC"]
    assert "Pacific/Honolulu" in {choice.zone for choice in match_timezones("hawaii")}
    us_zones = [choice.zone for choice in match_timezones("US")]
    assert us_zones.index("America/New_York") < us_zones.index("America/Ciudad_Juarez")
    assert match_timezones("Mars/Olympus") == []


def test_checklist_walks_to_done_as_each_step_is_settled(tmp_path):
    cfg = fresh(tmp_path)
    assert states(checklist(cfg, None, BridgeStatus()))["model_key"] == DONE
    assert states(checklist(cfg, None, BridgeStatus()))["bridge"] == TODO  # nobody has looked yet
    settings = Settings(Store(cfg.db_path), cfg)
    steps = checklist(cfg, settings, BridgeStatus(checked=True, error="connection refused"))
    assert states(steps)["database"] == DONE and states(steps)["reply_model"] == DONE
    assert states(steps)["bridge"] == TODO and "connection refused" in steps[4].summary
    assert states(steps)["account"] == WAITING and "bridge" in steps[5].summary

    steps = checklist(cfg, settings, BridgeStatus(checked=True))
    assert states(steps)["bridge"] == DONE and states(steps)["account"] == TODO
    assert states(steps)["operator"] == WAITING

    save_identity(settings.store, "+15555550100", "uuid-bot")
    adopt_saved(cfg, settings.store)
    steps = checklist(cfg, settings, BRIDGE_UP)
    assert states(steps)["account"] == DONE and "saved by setup" in steps[5].summary
    assert states(steps)["operator"] == TODO and states(steps)["groups"] == TODO
    assert needs_setup(cfg, settings)

    settings.set("operator", "uuid-alice")
    assert "not on dm_allowlist" in checklist(cfg, settings, BRIDGE_UP)[6].summary
    settings.set("dm_allowlist", ["uuid-alice"])
    steps = checklist(cfg, settings, BRIDGE_UP)
    assert states(steps)["operator"] == DONE
    assert outstanding(steps) == [] and not needs_setup(cfg, settings)
    assert states(steps)["groups"] == TODO and not steps[7].required  # a group is optional
    settings.set("group_ids", ["G=="])
    assert checklist(cfg, settings, BRIDGE_UP)[7].summary == "1 group"


def test_account_the_bridge_does_not_hold_is_not_done(tmp_path):
    cfg = fresh(tmp_path)
    settings = Settings(Store(cfg.db_path), cfg)
    save_identity(settings.store, "+15555550100", "uuid-bot")
    adopt_saved(cfg, settings.store)
    steps = checklist(cfg, settings, BridgeStatus(checked=True, accounts=(Account("+15555550111"),)))
    assert states(steps)["account"] == TODO and "+15555550100" in steps[5].summary
    # with the bridge down the saved account still counts: setup is finished, the bridge is not running
    assert states(checklist(cfg, settings, BridgeStatus(checked=True, error="down")))["account"] == DONE


def test_unknown_timezone_and_missing_reply_model_are_open_steps(tmp_path):
    cfg = fresh(tmp_path, yaml="timezone: Mars/Olympus\n")
    settings = Settings(Store(cfg.db_path), cfg)
    steps = checklist(cfg, settings, BRIDGE_UP)
    assert states(steps)["timezone"] == TODO and "Mars/Olympus" in steps[2].summary
    assert steps[2].action == "" and "config.yaml" in steps[2].how  # a file set it: fixed there
    assert states(steps)["reply_model"] == TODO and steps[3].action == "edit_model"


def test_catalogue_facts_reopen_or_warn_about_the_reply_model(tmp_path):
    cfg = fresh(tmp_path)
    settings = Settings(Store(cfg.db_path), cfg)

    def reply_step(status):
        return checklist(cfg, settings, BRIDGE_UP, model_status=status)[3]

    missing = reply_step(ReplyModelStatus(checked=True, found=False, tools=None, images=None))
    assert missing.state == TODO and missing.summary == "not served by the endpoint"
    no_tools = reply_step(ReplyModelStatus(checked=True, found=True, tools=False, images=True))
    assert no_tools.state == TODO and no_tools.summary == "no tool calling"
    confirmed = reply_step(ReplyModelStatus(checked=True, found=True, tools=False, images=True, confirmed=True))
    assert confirmed.state == DONE and confirmed.summary == "m/x (no tool calling)"
    text_only = reply_step(ReplyModelStatus(checked=True, found=True, tools=True, images=False))
    assert text_only.state == DONE and text_only.summary == "m/x (text only)"
    unknown = reply_step(ReplyModelStatus(checked=True, found=True, tools=None, images=None))
    assert unknown.state == DONE and unknown.summary == "m/x"  # unknown is not evidence of a problem
    unreachable = reply_step(ReplyModelStatus(checked=True, error="connection refused"))
    assert unreachable.state == DONE and unreachable.summary == "m/x (unchecked)"
    assert "could not be read" in unreachable.how


def test_unreachable_bridge_alone_does_not_reopen_setup(tmp_path):
    cfg = fresh(tmp_path)
    settings = Settings(Store(cfg.db_path), cfg)
    save_identity(settings.store, "+15555550100", "uuid-bot")
    adopt_saved(cfg, settings.store)
    settings.set("dm_allowlist", ["uuid-alice"])
    settings.set("operator", "uuid-alice")
    assert not needs_setup(cfg, settings)


@pytest.mark.parametrize("docker, expected", [(True, "docker compose --profile bot up -d"), (False, "python -m sigbot")])
def test_commands_match_where_the_console_runs(tmp_path, docker, expected):
    cfg = fresh(tmp_path, yaml="", env={})
    assert start_command(docker) == expected
    cfg = fresh(tmp_path, yaml="timezone: Mars/Olympus\n")  # set in a file: fixing it means reopening setup
    how = checklist(cfg, None, BridgeStatus(), docker=docker)[2].how
    assert ("docker compose --profile bot run --rm bot sigbot setup" in how) is docker
