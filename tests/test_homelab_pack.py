import threading

from ancilla_bot.homelab import pack


def test_no_homelab_yaml_starts_no_listener_or_monitoring(tmp_path, monkeypatch):
    monkeypatch.setenv("ANCILLA_HOMELAB_PATH", str(tmp_path / "homelab.yaml"))
    assert pack.PACK.start_services(None, threading.Event()) == []  # Node の受け口も監視も起動しない
    assert pack.PACK.bind_hosts() == {}
    (tmp_path / "homelab.yaml").write_text("hosts: []\n", encoding="utf-8")
    assert "NODE" in pack.PACK.bind_hosts()  # 設定すれば受け口の確かめに戻る
