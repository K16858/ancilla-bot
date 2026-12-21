import re
from pathlib import Path

import pytest

from ancilla_bot import settings
from ancilla_bot.cli import envfile
from ancilla_bot.settings import BY_NAME, SETTINGS

SRC = Path(settings.__file__).parent
OS_VARS = {"EDITOR", "VISUAL", "USERDOMAIN"}
# getenv("X") / environ.get("X") / environ["X"] / env_bool("X") / _need("X") / _csv("X") / get_value("X")
_CALL = re.compile(r"""(?:getenv|environ\.get|environ\[|env_bool|_need|_csv|get_value)\(?\s*["']([A-Z][A-Z0-9_]*)["']""")
_NODE_TUPLE = re.compile(r'"(ANCILLA_NODE_[A-Z_]+)"')  # node/daemon.py は名前をタプルで渡す


def _sources():
    return [(p, p.read_text(encoding="utf-8")) for p in SRC.rglob("*.py") if p.name != "settings.py"]


def test_every_name_read_is_registered():
    used = set()
    for p, text in _sources():
        used |= set(_CALL.findall(text))
        if p.name == "daemon.py" and p.parent.name == "node":
            used |= set(_NODE_TUPLE.findall(text))
    used -= OS_VARS
    assert used
    assert used - set(BY_NAME) == set()


def test_no_dead_entries():
    text = "\n".join(t for _, t in _sources())
    assert [n for n in BY_NAME if n not in text] == []


def test_names_unique_and_groups_valid():
    assert len(BY_NAME) == len(SETTINGS)
    assert {s.group for s in SETTINGS} <= set(settings.GROUPS)
    assert all(s.help for s in SETTINGS)


def test_default_has_declared_type():
    for s in SETTINGS:
        assert s.type in (str, int, float, bool)
        assert s.default is None or type(s.default) is s.type, s.name


def test_secrets_in_envfile():
    secrets = {s.name for s in SETTINGS if s.secret}
    assert secrets == envfile.SECRET_KEYS
    assert {"LLM_API_KEY", "ANCILLA_NODE_TOKEN", "WAZUH_API_PASSWORD", "SLACK_APP_TOKEN"} <= secrets


def test_unknown_name_raises():
    with pytest.raises(KeyError):
        settings.get("NO_SUCH_SETTING")


def test_get_conversion(monkeypatch):
    monkeypatch.setenv("ANCILLA_API_PORT", " 9000 ")
    assert settings.get("ANCILLA_API_PORT") == 9000
    monkeypatch.setenv("OLLAMA_TIMEOUT", "2.5")
    assert settings.get("OLLAMA_TIMEOUT") == 2.5
    for raw, want in (("1", True), ("Yes", True), ("ON", True), ("0", False), ("False", False), ("off", False)):
        monkeypatch.setenv("OLLAMA_VISION_ENABLED", raw)
        assert settings.get("OLLAMA_VISION_ENABLED") is want


def test_blank_and_missing_give_default(monkeypatch):
    monkeypatch.delenv("ANCILLA_API_PORT", raising=False)
    assert settings.get("ANCILLA_API_PORT") == 8765
    monkeypatch.setenv("ANCILLA_API_PORT", "  ")
    assert settings.get("ANCILLA_API_PORT") == 8765


def test_bad_value_gives_default(monkeypatch):
    monkeypatch.setenv("ANCILLA_API_PORT", "abc")
    assert settings.get("ANCILLA_API_PORT") == 8765
    monkeypatch.setenv("OLLAMA_VISION_ENABLED", "maybe")
    assert settings.get("OLLAMA_VISION_ENABLED") is True


_IMPORT_ALL = """
import importlib, pkgutil
import ancilla_bot
from ancilla_bot import settings
read = []
orig = settings.get
settings.get = lambda name: read.append(name) or orig(name)
for m in pkgutil.walk_packages(ancilla_bot.__path__, "ancilla_bot."):
    if not m.name.endswith("__main__"):
        importlib.import_module(m.name)
print(",".join(read))
"""


def test_no_setting_is_read_at_import():
    """.env は main() の最初に読む。import のときに設定を読むと、.env の値を取りこぼす。"""
    import subprocess
    import sys

    out = subprocess.run([sys.executable, "-c", _IMPORT_ALL], capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-2000:]
    assert out.stdout.strip() == "", f"import のときに読んでいる設定: {out.stdout.strip()}"


_COMPOSE_ONLY = {"ANCILLA_API_BIND_ADDRESS", "ANCILLA_API_PUBLISHED_PORT", "ANCILLA_MCP_BIND_ADDRESS", "ANCILLA_MCP_PUBLISHED_PORT"}


def test_docker_files_use_registered_names():
    """compose の environment: と .env.docker.example の名前は、一覧にあるか compose だけが使う公開ポートの名前。"""
    root = SRC.parent
    compose = (root / "compose.yaml").read_text(encoding="utf-8")
    env_block = compose.split("environment:", 1)[1].split("extra_hosts:", 1)[0]
    names = set(re.findall(r"^\s+([A-Z][A-Z0-9_]*):", env_block, re.M))
    names |= set(re.findall(r"\$\{([A-Z][A-Z0-9_]*)", compose))
    example = (root / ".env.docker.example").read_text(encoding="utf-8")
    names |= set(re.findall(r"^#?\s*([A-Z][A-Z0-9_]*)=", example, re.M))
    assert names, "名前を拾えていない"
    assert names - set(BY_NAME) - _COMPOSE_ONLY == set()
