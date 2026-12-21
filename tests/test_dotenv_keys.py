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
    settings.DOTENV_KEYS.add("TTS_PROVIDER")
    seen = {}

    class FakePopen:
        pid = 4242

        def __init__(self, cmd, **kw):
            seen.update(kw["env"])

    monkeypatch.setattr(process.subprocess, "Popen", FakePopen)
    monkeypatch.setattr(process, "write_pid", lambda *a: None)
    try:
        process.spawn_worker("core")
    finally:
        settings.DOTENV_KEYS.discard("TTS_PROVIDER")
    assert "TTS_PROVIDER" not in seen  # worker が .env を自分で読む
    assert seen["LLM_TIMEOUT"] == "30"  # 実環境の値は渡す
