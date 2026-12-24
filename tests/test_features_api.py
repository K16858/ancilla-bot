import argparse

import pytest

from ancilla_bot.api import v1
from ancilla_bot.cli import health
from ancilla_bot.cli.commands import doctor
from ancilla_bot.homelab import inventory as inv

KEYS = {"id", "label", "ok", "detail", "next", "optional"}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("ANCILLA_HOMELAB_PATH", str(tmp_path / "none.yaml"))  # 無い
    monkeypatch.setattr(inv, "_cache", None)
    monkeypatch.setenv("ANCILLA_ROOT", str(tmp_path))
    monkeypatch.setenv("ANCILLA_WORKSPACE_DIR", str(tmp_path / "ws"))
    for k in ("DISCORD_BOT_TOKEN", "SLACK_BOT_TOKEN", "SLACK_APP_TOKEN", "WEB_SEARCH_PROVIDER"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    monkeypatch.setenv("OLLAMA_MODEL", "m1")
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "x")
    monkeypatch.setattr(health, "ollama_models", lambda base: ["m1"])
    monkeypatch.setattr(health, "check_health", lambda: pytest.fail("Core health は呼ばない"))


def test_features_hide_url_credentials(env, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("LLM_BASE_URL", "https://u:pw1@llm.example/v1?key=k2")
    monkeypatch.setenv("LLM_MODEL", "m1")
    _, body = v1.route("/api/v1/features", {})
    detail = {c["id"]: c for c in body}["llm"]["detail"]
    assert "pw1" not in detail and "k2" not in detail and "https://***@llm.example/v1?***" in detail


def test_features_route(env):
    status, body = v1.route("/api/v1/features", {})
    assert status == 200
    assert all(set(c) == KEYS for c in body)
    ids = [c["id"] for c in body]
    assert not {"core_process", "core_health", "root", "python", "git", "env"} & set(ids)  # 導入の検査は外す
    by = {c["id"]: c for c in body}
    assert by["discord"]["optional"] and by["slack"]["optional"]
    assert by["discord"]["ok"] and not by["slack"]["ok"]
    assert by["ollama_model"]["ok"]
    assert not any(c["optional"] for c in body if c["id"] not in ("discord", "slack", "browser", "sandbox"))


def test_cmd_doctor_output(env, monkeypatch, capsys):
    monkeypatch.setattr(health, "check_health", lambda: True)
    monkeypatch.setattr(doctor.process, "get_running_pid", lambda n: 123)
    rc = doctor.cmd_doctor(argparse.Namespace())
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "Ancilla Doctor" and lines[1] == ""
    assert "[ok] Core process: pid=123" in lines
    assert any(x.startswith("[ok] Python: ") for x in lines)  # CLI は導入の検査も出す
    assert "[ok] Discord configured: token set" in lines
    i = lines.index("[x] Slack configured: not configured")
    assert lines[i + 1] == "    -> ancilla setup keys"
    assert lines[-1].endswith("check(s) failed.") and lines[-1][0].isdigit()
    assert rc == 1
