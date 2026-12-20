import pytest

from ancilla_bot.tools.registry import TOOL_REGISTRY

MSG = "HomeLab は設定されていません"


@pytest.mark.parametrize("name", ["homelab_list_incidents", "homelab_get_status"])
def test_unconfigured_and_configured(name, tmp_path, monkeypatch):
    monkeypatch.setenv("ANCILLA_HOMELAB_PATH", str(tmp_path / "nope.yaml"))
    assert MSG in TOOL_REGISTRY[name]()
    inv = tmp_path / "homelab.yaml"
    inv.write_text("hosts: {}\n", encoding="utf-8")
    monkeypatch.setenv("ANCILLA_HOMELAB_PATH", str(inv))
    assert MSG not in TOOL_REGISTRY[name]()
