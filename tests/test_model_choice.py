from sigbot.model_choice import chat_models, choice, offered, text_only_pick, think_model


def test_offered_lists_per_kind(cfg):
    cfg.models, cfg.think_models = ["a/m", "b/m"], ["gemini-flash"]
    cfg.voice_models = [{"model": "fish/tts"}]
    assert offered(cfg, "chat") == ["a/m", "b/m"]
    assert offered(cfg, "think") == ["gemini-flash"]
    assert offered(cfg, "voice") == ["fish/tts"]


def test_a_pick_counts_only_while_listed(cfg, store):
    cfg.models = ["a/m"]
    store.set_chat_model("G==", "chat", "a/m")
    assert chat_models(cfg, store, "G==") == ("a/m", "")
    cfg.models = ["b/m"]
    assert chat_models(cfg, store, "G==") == (cfg.model, cfg.vision_model)
    cfg.models = []  # no list: no choice
    assert choice(cfg, store, "G==", "chat") is None
    assert chat_models(cfg, store, None) == (cfg.model, cfg.vision_model)


def test_think_model_defaults_to_the_first_listed(cfg, store):
    cfg.think_models = []
    assert think_model(cfg, store, "G==") is None
    cfg.think_models = ["gemini-flash", "gemini-pro"]
    assert think_model(cfg, store, "G==") == "gemini-flash"
    store.set_chat_model("G==", "think", "gemini-pro")
    assert think_model(cfg, store, "G==") == "gemini-pro"
    store.set_chat_model("G==", "think", "gone")
    assert think_model(cfg, store, "G==") == "gemini-flash"


def test_a_text_only_pick_ignores_photos(cfg, store):
    cfg.models, cfg.text_only_models = ["a/m", "flint/m"], ["flint/m"]
    store.set_chat_model("G==", "chat", "flint/m")
    store.set_chat_model("B==", "chat", "a/m")
    assert chat_models(cfg, store, "G==") == ("flint/m", "none") and text_only_pick(cfg, store, "G==") == "flint/m"
    assert chat_models(cfg, store, "B==") == ("a/m", "") and text_only_pick(cfg, store, "B==") is None


def test_picking_the_default_changes_nothing(cfg, store):
    cfg.models, cfg.text_only_models, cfg.vision_model = [cfg.model], [cfg.model], "vision/m"
    store.set_chat_model("G==", "chat", cfg.model)
    assert chat_models(cfg, store, "G==") == (cfg.model, "vision/m") and text_only_pick(cfg, store, "G==") is None


def test_think_name_pattern_matches_the_thinkers():
    from pathlib import Path

    from sigbot.model_choice import THINK_MODEL_NAME

    server = Path(__file__).parent.parent / "thinker" / "server.py"
    assert f're.compile(r"{THINK_MODEL_NAME.pattern}")' in server.read_text()
