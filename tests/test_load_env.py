from pathlib import Path

import pytest

from ancilla_bot import settings

PKG = Path(__file__).resolve().parents[1] / "ancilla_bot"


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    """load_env が足した変数は monkeypatch の外なので、終わったら消す。"""
    import os

    monkeypatch.setattr(settings, "_env_loaded", False)
    for k in ("LOAD_ENV_A", "LOAD_ENV_B"):
        monkeypatch.delenv(k, raising=False)
    yield
    for k in ("LOAD_ENV_A", "LOAD_ENV_B"):
        os.environ.pop(k, None)


def test_loads_root_env(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("LOAD_ENV_A=from_file\n", encoding="utf-8")
    assert settings.load_env(tmp_path) == tmp_path / ".env"
    import os

    assert os.environ["LOAD_ENV_A"] == "from_file"


def test_root_from_ancilla_root_env(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("LOAD_ENV_A=x\n", encoding="utf-8")
    monkeypatch.setenv("ANCILLA_ROOT", str(tmp_path))
    assert settings.load_env() == tmp_path / ".env"


def test_does_not_override_real_env(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("LOAD_ENV_A=from_file\n", encoding="utf-8")
    monkeypatch.setenv("LOAD_ENV_A", "real")
    settings.load_env(tmp_path)
    import os

    assert os.environ["LOAD_ENV_A"] == "real"


def test_missing_env_returns_none(tmp_path):
    assert settings.load_env(tmp_path) is None


def test_second_call_is_noop(tmp_path, monkeypatch):
    import os

    (tmp_path / ".env").write_text("LOAD_ENV_A=1\n", encoding="utf-8")
    assert settings.load_env(tmp_path) is not None
    monkeypatch.delenv("LOAD_ENV_A")
    assert settings.load_env(tmp_path) is None
    assert "LOAD_ENV_A" not in os.environ


def test_blank_real_env_does_not_hide_file_value(tmp_path, monkeypatch):
    """compose は未設定の値を空で渡す。空は未設定とみなして .env の値を使う。"""
    import os

    (tmp_path / ".env").write_text("LOAD_ENV_A=from_file\n", encoding="utf-8")
    monkeypatch.setenv("LOAD_ENV_A", "")
    settings.load_env(tmp_path)
    assert os.environ["LOAD_ENV_A"] == "from_file"


def test_no_module_loads_dotenv_by_itself():
    hits = [p.relative_to(PKG).as_posix() for p in PKG.rglob("*.py") if "load_dotenv" in p.read_text(encoding="utf-8")]
    assert hits == [], hits  # .env を読むのは settings.load_env だけ
