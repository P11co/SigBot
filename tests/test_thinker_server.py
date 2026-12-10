import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "thinker"))
import server  # noqa: E402


def fake_agy(tmp_path, monkeypatch, output, *, record=None):
    """A stand-in agy that prints `output` and records its argv, cwd and env."""
    script = tmp_path / "agy"
    log = tmp_path / "calls.json"
    script.write_text(f"""#!{sys.executable}
import json, os, sys
json.dump({{"argv": sys.argv[1:], "cwd": os.getcwd(), "env": sorted(os.environ)}}, open({str(log)!r}, "w"))
print({output!r})
""")
    script.chmod(0o755)
    monkeypatch.setattr(server, "AGY", str(script))
    return log


def test_think_runs_agy_in_an_empty_dir_with_a_clean_env(tmp_path, monkeypatch):
    monkeypatch.setenv("SECRET_KEY", "x")
    out = json.dumps({"status": "SUCCESS", "response": " 42 ", "duration_seconds": 3, "usage": {"total_tokens": 9}})
    log = fake_agy(tmp_path, monkeypatch, "progress line\n" + out)
    assert server.think("what is 6*7?") == "42"
    call = json.loads(log.read_text())
    argv = call["argv"]
    assert argv[0] == "-p" and argv[1].startswith(server.PREAMBLE) and argv[1].endswith("what is 6*7?")
    assert argv[argv.index("--model") + 1] == server.MODEL and "--dangerously-skip-permissions" not in argv
    assert "SECRET_KEY" not in call["env"] and Path(call["cwd"]).name.startswith("task-")
    assert not Path(call["cwd"]).exists()  # removed afterwards


@pytest.mark.parametrize("output, reason", [
    (json.dumps({"status": "SUCCESS", "response": ""}), "came back empty"),
    (json.dumps({"status": "ERROR", "response": "x"}), "came back empty"),
    ("Error: Please sign in", "is agy logged in?"),
])
def test_think_failures(tmp_path, monkeypatch, output, reason):
    fake_agy(tmp_path, monkeypatch, output)
    with pytest.raises(RuntimeError, match=reason.replace("?", r"\?")):
        server.think("x")


def test_think_runs_the_requested_model(tmp_path, monkeypatch):
    log = fake_agy(tmp_path, monkeypatch, json.dumps({"status": "SUCCESS", "response": "ok"}))
    assert server.think("x", "gemini-3.8-pro") == "ok"
    argv = json.loads(log.read_text())["argv"]
    assert argv[argv.index("--model") + 1] == "gemini-3.8-pro"


@pytest.mark.parametrize("name, ok", [
    ("gemini-3.8-flash-medium", True), ("--dangerously-skip-permissions", False), ("a b", False), ("", False),
])
def test_model_names_are_checked_before_reaching_agy(name, ok):
    assert bool(server.MODEL_NAME.fullmatch(name)) is ok


def post(monkeypatch, body):
    """Run Handler.do_POST on a fake request; returns (status, body)."""
    import io

    out = {}
    handler = server.Handler.__new__(server.Handler)
    data = json.dumps(body).encode()
    handler.path, handler.headers, handler.rfile = "/think", {"Content-Length": str(len(data))}, io.BytesIO(data)
    handler._reply = lambda status, reply: out.update(status=status, reply=reply)
    monkeypatch.setattr(server, "think", lambda task, model: f"{model}: {task}")
    handler.do_POST()
    return out["status"], out["reply"]


def test_only_model_names_sent_in_are_checked(monkeypatch):
    monkeypatch.setattr(server, "MODEL", "Odd-Default")
    assert post(monkeypatch, {"task": "x"}) == (200, {"answer": "Odd-Default: x"})
    assert post(monkeypatch, {"task": "x", "model": "gemini-pro"}) == (200, {"answer": "gemini-pro: x"})
    assert post(monkeypatch, {"task": "x", "model": "--yolo"})[0] == 400
    assert post(monkeypatch, {"task": "x", "model": 5})[0] == 400
