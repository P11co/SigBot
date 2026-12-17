"""The model probes: checked answers, real speech, bursts, reasoning off."""
from types import SimpleNamespace

from sigbot.cli import one, probe_wav, probed_roles


class FakeLlm:
    """Answers probes by inspecting the request: colour for images, transcription for audio, tools on demand."""

    def __init__(self, text="hi there", colour="red", transcript="sigbot remind us", use_tools=True):
        self.text, self.colour, self.transcript, self.use_tools = text, colour, transcript, use_tools
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))
        self.calls = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        content = kwargs["messages"][0]["content"]
        if isinstance(content, list):
            kind = content[1]["type"]
            text = self.transcript if kind == "input_audio" else self.colour
        else:
            text = self.text
        tool_calls = [SimpleNamespace()] if kwargs.get("tools") and self.use_tools else None
        message = SimpleNamespace(content=text, tool_calls=tool_calls)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])


async def test_text_probe():
    assert await one(FakeLlm(), "m", "text") == "ok"
    assert await one(FakeLlm(text="  "), "m", "text") == "empty"


async def test_image_probe_checks_the_answer():
    assert await one(FakeLlm(colour="it is red"), "m", "image") == "ok"
    assert await one(FakeLlm(colour="blue"), "m", "image") == "wrong-answer"
    assert await one(FakeLlm(colour=""), "m", "image") == "empty"


async def test_audio_probe_expects_the_probe_words():
    assert await one(FakeLlm(transcript="Sigbot, remind us to check"), "m", "audio") == "ok"
    assert await one(FakeLlm(transcript="unrelated words"), "m", "audio") == "wrong-answer"


async def test_tools_probe_is_a_burst_of_five():
    llm = FakeLlm()
    assert await one(llm, "m", "tools") == "ok"
    assert sum(1 for c in llm.calls if c.get("tools")) == 5
    llm = FakeLlm(use_tools=False)
    assert await one(llm, "m", "tools") == "0/5"


async def test_probes_disable_reasoning():
    llm = FakeLlm()
    await one(llm, "m", "text")
    assert llm.calls[0]["extra_body"] == {"reasoning": {"enabled": False}}


def test_probe_wav_is_bundled_speech():
    import base64
    raw = base64.b64decode(probe_wav())
    assert raw[:4] == b"RIFF" and len(raw) > 10_000  # real audio, not the old silence


def test_probed_roles_cover_the_chat_model_when_it_sees_photos(cfg):
    cfg.models = ["main-model"]
    cfg.vision_model = ""
    roles = probed_roles(cfg)
    assert "main-model" in roles["image"]
    cfg.vision_model = "none"
    assert probed_roles(cfg)["image"] == set()
    cfg.vision_model = "vision-model"
    assert probed_roles(cfg)["image"] == {"vision-model"}


def test_every_command_reads_sigbot_config(tmp_path, monkeypatch, capsys):
    """config, models test, evals and journal run all load through one helper that honours SIGBOT_CONFIG."""
    import sys

    from sigbot import cli

    path = tmp_path / "elsewhere.yaml"
    path.write_text("signal_api_url: http://s\nbot_number: '+1'\nbot_uuid: u\nllm_base_url: http://l\n"
                    f"llm_api_key: k\ntimezone: UTC\nmodel: m/x\ndb_path: {tmp_path / 'cli.db'}\n"
                    f"persona_path: {tmp_path / 'persona.md'}\n")
    monkeypatch.chdir(tmp_path)  # no config.yaml here: only SIGBOT_CONFIG can find the file
    monkeypatch.setenv("SIGBOT_CONFIG", str(path))
    monkeypatch.setattr(cli, "load_dotenv", lambda: None)
    assert cli.config_path() == str(path)
    assert cli.load_cli_config().db_path == str(tmp_path / "cli.db")
    monkeypatch.setattr(sys, "argv", ["sigbot", "config", "get", "model"])
    cli.main()
    assert capsys.readouterr().out.startswith("model: m/x")


def test_sigbot_chat_starts_the_console_before_signal_is_configured(tmp_path, monkeypatch):
    import sys
    import sigbot.cli as cli
    import sigbot.tui.app as tui_app

    path = tmp_path / "config.yaml"
    path.write_text("llm_base_url: http://llm\nllm_api_key: key\ntimezone: UTC\n")
    seen = {}
    monkeypatch.setenv("SIGBOT_CONFIG", str(path))
    monkeypatch.setattr(sys, "argv", ["sigbot", "chat"])
    monkeypatch.setattr(tui_app, "run_console", lambda cfg, initial_tab: seen.update(cfg=cfg, tab=initial_tab))
    monkeypatch.setattr(cli, "load_dotenv", lambda: None)
    monkeypatch.setattr(cli, "has_terminal", lambda: True)
    cli.main()
    assert seen["tab"] == "chat"
    assert seen["cfg"].missing == ("signal_api_url", "bot_number", "bot_uuid")


def test_sigbot_chat_missing_config_is_a_plain_error(tmp_path, monkeypatch, capsys):
    import sys
    import sigbot.cli as cli

    monkeypatch.setenv("SIGBOT_CONFIG", str(tmp_path / "missing.yaml"))
    monkeypatch.setattr(sys, "argv", ["sigbot", "chat"])
    monkeypatch.setattr(cli, "load_dotenv", lambda: None)
    monkeypatch.setattr(cli, "has_terminal", lambda: True)
    try:
        cli.main()
    except SystemExit as e:
        assert e.code == 1
    else:
        raise AssertionError("missing config must exit")
    out = capsys.readouterr()
    assert "sigbot chat:" in out.err
    assert "Traceback" not in out.err + out.out


def test_sigbot_config_without_action_opens_settings_console(tmp_path, monkeypatch):
    import sys
    import sigbot.cli as cli
    import sigbot.tui.app as tui_app

    path = tmp_path / "config.yaml"
    path.write_text("llm_base_url: http://llm\nllm_api_key: key\ntimezone: UTC\n")
    seen = {}
    monkeypatch.setenv("SIGBOT_CONFIG", str(path))
    monkeypatch.setattr(sys, "argv", ["sigbot", "config"])
    monkeypatch.setattr(cli, "load_dotenv", lambda: None)
    monkeypatch.setattr(cli, "has_terminal", lambda: True)
    monkeypatch.setattr(tui_app, "run_console", lambda cfg, initial_tab: seen.update(tab=initial_tab))
    cli.main()
    assert seen["tab"] == "settings"


def test_console_commands_refuse_non_terminal_without_escape_sequences(tmp_path, monkeypatch, capsys):
    import sys
    import sigbot.cli as cli

    path = tmp_path / "config.yaml"
    path.write_text("llm_base_url: http://llm\nllm_api_key: key\ntimezone: UTC\n")
    monkeypatch.setenv("SIGBOT_CONFIG", str(path))
    monkeypatch.setattr(sys, "argv", ["sigbot", "chat"])
    monkeypatch.setattr(cli, "load_dotenv", lambda: None)
    monkeypatch.setattr(cli, "has_terminal", lambda: False)
    try:
        cli.main()
    except SystemExit as e:
        assert e.code == 2
    else:
        raise AssertionError("non-terminal console launch must exit")
    out = capsys.readouterr()
    assert "sigbot config list|get|set|reset" in out.err
    assert "\x1b" not in out.err + out.out


def test_console_entry_does_not_import_textual_for_non_terminal(tmp_path, monkeypatch):
    import sys
    import sigbot.cli as cli

    monkeypatch.setenv("SIGBOT_CONFIG", str(tmp_path / "missing.yaml"))
    monkeypatch.setattr(sys, "argv", ["sigbot", "chat"])
    monkeypatch.setattr(cli, "load_dotenv", lambda: None)
    monkeypatch.setattr(cli, "has_terminal", lambda: False)
    sys.modules.pop("textual", None)
    try:
        cli.main()
    except SystemExit:
        pass
    assert "textual" not in sys.modules


def test_sigbot_chat_invalid_yaml_is_generic_and_never_echoes_secret_lines(tmp_path, monkeypatch, capsys):
    import sys
    import sigbot.cli as cli

    path = tmp_path / "config.yaml"
    path.write_text('llm_api_key: yaml-secret\nbroken: [unclosed\n')
    monkeypatch.setenv("SIGBOT_CONFIG", str(path))
    monkeypatch.setattr(sys, "argv", ["sigbot", "chat"])
    monkeypatch.setattr(cli, "load_dotenv", lambda: None)
    monkeypatch.setattr(cli, "has_terminal", lambda: True)
    try:
        cli.main()
    except SystemExit as e:
        assert e.code == 1
    else:
        raise AssertionError("invalid yaml must exit")
    out = capsys.readouterr()
    assert "invalid YAML" in out.err
    assert "yaml-secret" not in out.err + out.out


def test_help_lists_the_current_commands_and_not_the_removed_decide_commands(capsys):
    import sys

    import sigbot.cli as cli

    argv = sys.argv
    sys.argv = ["sigbot", "--help"]
    try:
        try:
            cli.main()
        except SystemExit as e:
            assert e.code == 0
    finally:
        sys.argv = argv
    out = capsys.readouterr().out
    for command in ("setup", "chat", "evals", "models"):
        assert command in out
    assert "decide-batch" not in out and "decide" not in out
