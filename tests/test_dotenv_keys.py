""".env から載せた値を、実環境の値として扱わない（設定の画面と、切り離した worker）。"""

from ancilla_bot import settings
from ancilla_bot.cli import process
from ancilla_bot.cli.envfile import value_source


def test_value_loaded_from_dotenv_stays_dotenv_after_the_file_changes(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("TTS_BASE_URL=http://new\n", encoding="utf-8")
    monkeypatch.setenv("TTS_BASE_URL", "http://old")  # 起動のときに .env から載せた古い値
    settings.DOTENV_KEYS.add("TTS_BASE_URL")
    try:
        assert value_source("TTS_BASE_URL", path=env) == ".env"
    finally:
        settings.DOTENV_KEYS.discard("TTS_BASE_URL")
    assert value_source("TTS_BASE_URL", path=env) == "environment"  # 本当の実環境の値なら environment


def test_worker_does_not_inherit_values_loaded_from_dotenv(tmp_path, monkeypatch):
    monkeypatch.setenv("ANCILLA_ROOT", str(tmp_path))
    monkeypatch.setenv("TTS_PROVIDER", "irodori")
    monkeypatch.setenv("LLM_TIMEOUT", "30")
    monkeypatch.delenv("ANCILLA_LOG_FILE", raising=False)
    settings.DOTENV_KEYS.add("TTS_PROVIDER")
    seen = {}

    class FakePopen:
        pid = 4242

        def __init__(self, cmd, **kw):
            seen.update(kw["env"])
            seen["_cmd"] = cmd

    monkeypatch.setattr(process.subprocess, "Popen", FakePopen)
    monkeypatch.setattr(process, "write_pid", lambda *a: None)
    try:
        process.spawn_worker("core")
    finally:
        settings.DOTENV_KEYS.discard("TTS_PROVIDER")
    assert "TTS_PROVIDER" not in seen  # worker が .env を自分で読む
    assert seen["LLM_TIMEOUT"] == "30"  # 実環境の値は渡す
    # ログの書き手は stderr の1つだけ（loguru に同じファイルを開かせない）
    assert "--log-file" not in seen["_cmd"]
    assert "ANCILLA_LOG_FILE" not in seen


def test_worker_log_is_rotated_at_start_when_large(tmp_path, monkeypatch):
    monkeypatch.setenv("ANCILLA_ROOT", str(tmp_path))
    monkeypatch.delenv("ANCILLA_LOG_FILE", raising=False)
    monkeypatch.setattr(process, "LOG_ROTATE_BYTES", 10)
    monkeypatch.setattr(process.subprocess, "Popen", lambda cmd, **kw: type("P", (), {"pid": 1})())
    monkeypatch.setattr(process, "write_pid", lambda *a: None)
    log = process.log_path("core")
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("x" * 20, encoding="utf-8")
    process.spawn_worker("core")
    assert (log.parent / "core.log.1").read_text(encoding="utf-8") == "x" * 20
    assert log.read_text(encoding="utf-8") == ""
