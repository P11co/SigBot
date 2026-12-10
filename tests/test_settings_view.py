from sigbot import settings_view

from tests.fakes import make_cfg


def test_groups_and_detail_are_ordered_and_mask_secrets():
    cfg = make_cfg(search_api_keys=["secret-token"])
    groups = settings_view.groups_for(cfg)
    assert groups[0].label == "🤖 models"
    keys = [row.key for row in groups[0].rows]
    assert keys[:3] == ["model", "vision_model", "models"]
    detail = settings_view.detail_for(cfg, "search_api_keys")
    assert detail["display"] == "(hidden)"
    assert detail["secret"] is True
    assert "secret-token" not in repr(detail)


def test_filter_matches_key_or_description():
    cfg = make_cfg()
    found = settings_view.filter_groups(settings_view.groups_for(cfg), "silence")
    assert [row.key for group in found for row in group.rows] == ["llm_silence_seconds"]


def test_editor_round_trips_kind_specific_values():
    cfg = make_cfg()
    assert settings_view.editor_text(cfg, "models") == ""
    result = settings_view.write_editor(cfg, "models", "one\ntwo")
    assert result.ok
    assert cfg.get("models") == ["one", "two"]
    assert settings_view.editor_text(cfg, "persona") == cfg.get("persona")
    result = settings_view.write_editor(cfg, "daily_cap", "7")
    assert result.ok and cfg.daily_cap == 7
    result = settings_view.write_editor(cfg, "daily_cap", "nope")
    assert not result.ok and cfg.daily_cap == 7


def test_secret_append_remove_and_clear_never_render_values():
    cfg = make_cfg(search_api_keys=[])
    result = settings_view.secret_append(cfg, "search_api_keys", "typed-secret")
    assert result.ok
    assert settings_view.secret_count(cfg, "search_api_keys") == 1
    assert "typed-secret" not in result.message
    result = settings_view.secret_append(cfg, "search_api_keys", "second-secret")
    assert result.ok and settings_view.secret_count(cfg, "search_api_keys") == 2
    result = settings_view.secret_remove(cfg, "search_api_keys", 1)
    assert result.ok and settings_view.secret_count(cfg, "search_api_keys") == 1
    assert cfg.get("search_api_keys") == ["second-secret"]
    result = settings_view.secret_clear(cfg, "search_api_keys")
    assert result.ok and settings_view.secret_count(cfg, "search_api_keys") == 0


def test_structured_write_result_and_reset_result():
    cfg = make_cfg()
    result = settings_view.write_editor(cfg, "model", "new-model")
    assert result.ok and result.before == "test/model" and result.after == "new-model"
    result = settings_view.reset_key(cfg, "model")
    assert result.ok and result.after == ""


def test_every_deployment_and_layered_setting_appears_exactly_once():
    from sigbot.settings import DEFINITIONS

    cfg = make_cfg()
    seen = [row.key for group in settings_view.groups_for(cfg) for row in group.rows]
    expected = sorted(key for key, definition in DEFINITIONS.items() if definition.scope in ("deployment", "layered"))
    assert sorted(seen) == expected
    assert len(seen) == len(set(seen))
    assert all(DEFINITIONS[key].scope != "chat" for key in seen)


def test_structured_voice_models_round_trip_as_json():
    cfg = make_cfg()
    value = [{"model": "voice/model", "format": "mp3"}]
    import json
    result = settings_view.write_editor(cfg, "voice_models", json.dumps(value, indent=2))
    assert result.ok
    assert cfg.get("voice_models") == value
    assert json.loads(settings_view.editor_text(cfg, "voice_models")) == value


def test_secret_write_results_do_not_carry_values_even_as_data():
    cfg = make_cfg(search_api_keys=[])
    result = settings_view.secret_append(cfg, "search_api_keys", "data-secret")
    assert result.ok
    assert "data-secret" not in repr(result)


def test_editor_text_never_returns_secret_values():
    cfg = make_cfg(search_api_keys=["editor-secret"])
    assert settings_view.editor_text(cfg, "search_api_keys") == ""
    outputs = [settings_view.groups_for(cfg), settings_view.detail_for(cfg, "search_api_keys")]
    assert "editor-secret" not in repr(outputs)


def test_secret_keys_are_refused_by_the_regular_editor():
    cfg = make_cfg(search_api_keys=["existing-secret"])
    result = settings_view.write_editor(cfg, "search_api_keys", "replacement-secret")
    assert not result.ok
    assert result.message == "search_api_keys: use the masked editor"
    assert cfg.get("search_api_keys") == ["existing-secret"]
    assert "replacement-secret" not in repr(result)


def test_ordinary_list_lines_keep_commas_literal_and_clearing_means_empty():
    from sigbot.settings import DEFINITIONS

    definition = DEFINITIONS["models"]
    raw = settings_view.raw_from_editor(definition, "alpha, beta\n[bracketed]")
    assert raw == '["alpha, beta", "[bracketed]"]'
    cfg = make_cfg()
    result = settings_view.write_editor(cfg, "models", "alpha, beta\n[bracketed]")
    assert result.ok
    assert cfg.get("models") == ["alpha, beta", "[bracketed]"]
    result = settings_view.write_editor(cfg, "models", "")
    assert result.ok and cfg.get("models") == []


def test_empty_regular_string_editor_uses_the_documented_empty_form():
    from sigbot.settings import DEFINITIONS

    assert settings_view.raw_from_editor(DEFINITIONS["model"], "") == '""'
    cfg = make_cfg()
    result = settings_view.write_editor(cfg, "persona", "")
    assert result.ok and cfg.get("persona") == ""


def test_voice_models_editor_is_json_even_when_empty():
    cfg = make_cfg()
    cfg.set("voice_models", [])
    assert settings_view.editor_text(cfg, "voice_models") == "[]"
