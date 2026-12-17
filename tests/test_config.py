from pathlib import Path

import pytest

from sigbot.config import SETUP_KEYS, load_config

ENV = {
    "SIGNAL_API_URL": "http://signal",
    "BOT_NUMBER": "+15555550100",
    "BOT_UUID": "uuid-bot",
    "LLM_BASE_URL": "http://llm",
    "LLM_API_KEY": "key",
}


def test_config_example_loads_for_setup():
    """The file every install copies must never carry a runtime key the loader rejects."""
    example = Path(__file__).resolve().parents[1] / "config.example.yaml"
    cfg = load_config(example, {"SIGNAL_API_URL": "http://signal"}, optional=SETUP_KEYS)
    assert cfg.signal_api_url == "http://signal"


def test_merges_env_and_yaml_with_defaults(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("timezone: UTC\ngroup_id: G==\nmodel: some/model\nmembers:\n  uuid-alice: Alice\n")
    cfg = load_config(path, ENV)
    assert cfg.bot_number == "+15555550100"
    assert cfg.group_id == "G=="
    assert cfg.members == {"uuid-alice": "Alice"}
    assert cfg.timezone == "UTC"
    assert cfg.bot_name == "sigbot"


def test_only_carrier_keys_the_yaml_sets_count_as_seeds(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("timezone: UTC\ngroup_ids: [G1, G2]\nmodel: m\n")
    assert set(load_config(path, ENV).legacy) == {"group_ids", "model"}  # no derived group_id
    path.write_text("timezone: UTC\ngroup_id: G1\n")
    assert load_config(path, ENV).legacy == {"group_id": "G1"}  # no derived group_ids


def test_env_overrides_yaml(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("group_id: G==\nmodel: m\nmembers: {a: A}\nbot_number: '+111'\ntimezone: UTC\n")
    assert load_config(path, ENV).bot_number == "+15555550100"


def test_reports_missing_values(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("timezone: UTC\nmodel: m\n")
    with pytest.raises(ValueError, match="signal_api_url"):
        load_config(path, {})


def test_name_and_bot_lookup(cfg):
    assert cfg.name_of(None, "uuid-alice") == "Alice"
    assert cfg.name_of("nobody") is None
    assert cfg.is_bot("uuid-bot")
    assert cfg.is_bot(None, "+15555550100")
    assert not cfg.is_bot("uuid-alice", None)


def test_llm_api_key_is_the_generic_key_and_required(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("timezone: UTC\ngroup_id: G==\nmodel: m\nvision_model: v\nmembers: {a: A}\n")
    base = {k: v for k, v in ENV.items() if k != "LLM_API_KEY"}
    cfg = load_config(path, {**base, "LLM_API_KEY": "generic"})
    assert cfg.llm_api_key == "generic"
    assert cfg.legacy["vision_model"] == "v"  # runtime keys seed the settings table, not Config
    with pytest.raises(ValueError, match="llm_api_key"):
        load_config(path, base)


def test_a_provider_key_is_never_sent_to_another_host(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("timezone: UTC\ngroup_id: G==\nmodel: m\n")
    base = {k: v for k, v in ENV.items() if k != "LLM_API_KEY"}
    with pytest.raises(ValueError, match="llm_api_key"):  # http://llm is not OpenRouter
        load_config(path, {**base, "OPENROUTER_API_KEY": "or-key"})
    lookalike = {**base, "LLM_BASE_URL": "https://openrouter.ai.example.com/v1", "OPENROUTER_API_KEY": "or-key"}
    with pytest.raises(ValueError, match="llm_api_key"):
        load_config(path, lookalike)


def test_members_are_optional_and_two_way(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("timezone: UTC\ngroup_id: G==\nmodel: m\n")
    cfg = load_config(path, ENV)
    assert cfg.members == {}
    cfg.add_member("uuid-sara", "Sara")
    assert cfg.members == {"uuid-sara": "Sara"}
    assert cfg.member_id("sara") == "uuid-sara"
    assert cfg.member_id("Nobody") is None


def test_config_names_override_discovered_ones(cfg):
    cfg.add_member("uuid-alice", "Alice Kim")  # discovered later; config name wins
    assert cfg.name_of("uuid-alice") == "Alice"
    assert cfg.member_id("Alice") == "uuid-alice"


def test_name_clashes_get_last_initial_then_number(cfg):
    assert cfg.add_member("uuid-a2", "Alice", "Park") == "Alice P."
    assert cfg.add_member("uuid-a3", "Alice") == "Alice 2"
    assert cfg.member_id("alice p.") == "uuid-a2"
    assert cfg.member_id("Alice 2") == "uuid-a3"


@pytest.mark.parametrize("base_url, expected", [
    ("https://openrouter.ai/api/v1", "or-key"),
    ("http://localhost:11434/v1", "generic"),
])
def test_api_key_matches_the_provider(tmp_path, base_url, expected):
    path = tmp_path / "config.yaml"
    path.write_text("timezone: UTC\ngroup_id: G==\nmodel: m\n")
    env = {**ENV, "LLM_BASE_URL": base_url, "LLM_API_KEY": "generic",
           "OPENROUTER_API_KEY": "or-key"}
    assert load_config(path, env).llm_api_key == expected


def test_provider_key_falls_back_to_llm_api_key(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("timezone: UTC\ngroup_id: G==\nmodel: m\n")
    env = {**ENV, "LLM_BASE_URL": "https://openrouter.ai/api/v1", "LLM_API_KEY": "generic"}
    assert load_config(path, env).llm_api_key == "generic"


def test_dm_allowlist_from_yaml(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("timezone: UTC\ngroup_id: G==\nmodel: m\ndm_allowlist: [uuid-chris]\n")
    assert load_config(path, ENV).dm_allowlist == ["uuid-chris"]
    path.write_text("timezone: UTC\ngroup_id: G==\nmodel: m\n")
    assert load_config(path, ENV).dm_allowlist == []


def test_search_keys_come_from_both_env_vars_in_order(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("timezone: UTC\ngroup_id: G==\nmodel: m\nsearch_api_key: from-yaml\n")
    cfg = load_config(path, {**ENV, "SEARCH_API_KEY": "one", "SEARCH_API_KEY_2": "two"})
    assert cfg.search_api_keys == ["one", "two"]
    assert cfg.search_api_key == "one"


def test_numbered_search_keys_are_read_two_through_nine_in_order(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("timezone: UTC\ngroup_id: G==\nmodel: m\n")
    env = {**ENV, "SEARCH_API_KEY": "one", "SEARCH_API_KEY_9": "nine", "SEARCH_API_KEY_3": "three",
           "SEARCH_API_KEY_2": "two", "SEARCH_API_KEY_10": "ten"}
    assert load_config(path, env).search_api_keys == ["one", "two", "three", "nine"]


def test_search_keys_drop_empties_and_duplicates(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("timezone: UTC\ngroup_id: G==\nmodel: m\n")
    assert load_config(path, {**ENV, "SEARCH_API_KEY": "one", "SEARCH_API_KEY_2": "one"}).search_api_keys == ["one"]
    only_second = load_config(path, {**ENV, "SEARCH_API_KEY": "", "SEARCH_API_KEY_2": "two"})
    assert only_second.search_api_keys == ["two"] and only_second.search_api_key == "two"
    none = load_config(path, ENV)
    assert none.search_api_keys == [] and none.search_api_key == ""


def test_yaml_search_key_alone_is_the_only_entry(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("timezone: UTC\ngroup_id: G==\nmodel: m\nsearch_api_key: from-yaml\n")
    cfg = load_config(path, ENV)
    assert cfg.search_api_keys == ["from-yaml"]
    assert cfg.search_api_key == "from-yaml"


def test_group_ids_merge_with_the_old_group_id(tmp_path):
    path = tmp_path / "c.yaml"
    path.write_text("timezone: UTC\ngroup_id: G==\ngroup_ids: [B==, G==, '']\nmodel: m\n")
    cfg = load_config(path, env=ENV)
    assert cfg.group_ids == ["G==", "B=="] and cfg.group_id == "G=="
    assert cfg.serves("B==") and not cfg.serves("X==") and not cfg.serves(None)


def test_group_ids_alone_are_enough(tmp_path):
    path = tmp_path / "c.yaml"
    path.write_text("timezone: UTC\ngroup_ids: [B==]\nmodel: m\n")
    assert load_config(path, env=ENV).group_id == "B=="


def test_no_group_at_all_is_not_an_error(tmp_path):
    """Groups are runtime settings now: a config without any loads fine and serves nothing yet."""
    path = tmp_path / "c.yaml"
    path.write_text("timezone: UTC\nmodel: m\n")
    cfg = load_config(path, env=ENV)
    assert cfg.group_ids == [] and not cfg.serves("G==")


def test_names_in_a_group():
    from fakes import make_cfg

    cfg = make_cfg(group_ids=["B=="], members={"u-a": "Alice", "u-b": "Bob", "u-c": "Cleo"})
    assert cfg.names_in("B==") == ["Alice", "Bob", "Cleo"]  # members not known yet: everyone
    cfg.add_group_member("B==", "u-c")
    cfg.add_group_member("B==", "u-c")
    cfg.add_group_member("B==", "u-unknown")
    assert cfg.group_members["B=="] == ["u-c", "u-unknown"] and cfg.names_in("B==") == ["Cleo"]


def test_lists_with_no_entries_load_as_empty(tmp_path):
    from sigbot.config import load_config

    path = tmp_path / "c.yaml"
    path.write_text("timezone: UTC\nmodel: m\ngroup_ids: [G]\nmodels:\n#  - x\nthink_models:\n")
    env = {"SIGNAL_API_URL": "x", "BOT_NUMBER": "x", "BOT_UUID": "x", "LLM_API_KEY": "x", "LLM_BASE_URL": "x"}
    cfg = load_config(path, env)
    assert cfg.legacy["models"] == [] and cfg.legacy["think_models"] == []  # null lists normalize before seeding


def test_load_config_leaves_out_only_the_keys_a_caller_allows(tmp_path):
    from sigbot.config import IDENTITY_KEYS, REQUIRED, load_config

    path = tmp_path / "config.yaml"
    path.write_text("signal_api_url: http://signal\nllm_base_url: http://llm\nllm_api_key: key\ntimezone: UTC\n")
    cfg = load_config(path, env={}, optional=IDENTITY_KEYS)
    assert (cfg.bot_number, cfg.bot_uuid) == ("", "")
    assert cfg.missing == ("bot_number", "bot_uuid")
    assert load_config(path, env={"BOT_NUMBER": "+1", "BOT_UUID": "u"}, optional=IDENTITY_KEYS).missing == ()

    path.write_text("signal_api_url: http://signal\nllm_base_url: http://llm\ntimezone: UTC\n")
    try:
        load_config(path, env={}, optional=IDENTITY_KEYS)
    except ValueError as e:
        assert str(e) == "missing config: llm_api_key"  # names what blocks, not what was allowed
    else:
        raise AssertionError("llm_api_key must remain required")

    path.write_text("bot_name: x\n")
    cfg = load_config(path, env={}, optional=REQUIRED)
    assert cfg.missing == REQUIRED and cfg.timezone == "" and cfg.signal_api_url == ""
