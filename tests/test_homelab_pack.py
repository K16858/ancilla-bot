import threading

from ancilla_bot.homelab import pack


def test_no_homelab_yaml_starts_no_listener_or_monitoring(tmp_path, monkeypatch):
    monkeypatch.setenv("ANCILLA_HOMELAB_PATH", str(tmp_path / "homelab.yaml"))
    started = threading.Event()
    monkeypatch.setattr(pack, "_start_now", lambda: started.set() or [])
    monkeypatch.setattr(pack, "_WAIT_SEC", 0.05)
    stop = threading.Event()
    (t,) = pack.PACK.start_services(None, stop)  # 見張りだけ。Node の受け口も監視も起動しない
    assert t.name == "homelab-wait" and not started.wait(0.3)
    assert pack.PACK.bind_hosts() == {}
    (tmp_path / "homelab.yaml").write_text("hosts: []\n", encoding="utf-8")
    assert started.wait(5)  # ファイルができたら、再起動しなくても始まる
    t.join(5)
    assert not t.is_alive()
    assert "NODE" in pack.PACK.bind_hosts()  # 設定すれば受け口の確かめに戻る


def test_waiter_applies_the_bind_guard(tmp_path, monkeypatch):
    monkeypatch.setenv("ANCILLA_HOMELAB_PATH", str(tmp_path / "homelab.yaml"))
    monkeypatch.setenv("ANCILLA_NODE_HOST", "0.0.0.0")  # 平文でループバック外
    monkeypatch.delenv("ANCILLA_INSECURE_BIND", raising=False)
    started = threading.Event()
    monkeypatch.setattr(pack, "_start_now", lambda: started.set() or [])
    monkeypatch.setattr(pack, "_WAIT_SEC", 0.05)
    (t,) = pack.PACK.start_services(None, threading.Event())
    (tmp_path / "homelab.yaml").write_text("hosts: []\n", encoding="utf-8")
    t.join(5)
    assert not t.is_alive() and not started.is_set()  # 起動のときと同じく、受け口を開かない
