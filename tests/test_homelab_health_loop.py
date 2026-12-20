import threading

from ancilla_bot.homelab import events, status


def test_health_loop_does_nothing_without_homelab_yaml(tmp_path, monkeypatch):
    monkeypatch.setattr(status.inv, "inventory_path", lambda: tmp_path / "homelab.yaml")
    called = []
    monkeypatch.setattr(events, "process", lambda: called.append("events"))
    monkeypatch.setattr(status, "check_all", lambda *_a: called.append("health"))
    stop = threading.Event()

    class _Stop:
        def is_set(self):
            return stop.is_set()

        def wait(self, _sec):
            stop.set()  # 1周で止める

    status.run_health_loop(interval=0, stop=_Stop())
    assert called == []
