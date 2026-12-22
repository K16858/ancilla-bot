import threading
import time
from datetime import datetime, timedelta

import pytest

from ancilla_bot.autonomy import routine_runner, routines
from ancilla_bot.autonomy.schedule import validate
from ancilla_bot.core import events
from ancilla_bot.core.execution import AgentRuntime

NOW = datetime(2026, 12, 19, 12, 0)
EV = {"kind": "event", "event": "homelab.incident"}


@pytest.fixture(autouse=True)
def homelab_configured(monkeypatch, tmp_path):
    (tmp_path / "homelab.yaml").write_text("", encoding="utf-8")
    monkeypatch.setenv("ANCILLA_HOMELAB_PATH", str(tmp_path / "homelab.yaml"))


@pytest.fixture
def calls(monkeypatch):
    calls = []

    def fake(msg, history, on_turn=None, source="user", **kw):
        calls.append((msg, source))
        return "確認しました。", None

    monkeypatch.setattr(routine_runner, "run_agent_loop_with_tools", fake)
    monkeypatch.setattr(routine_runner, "load_active_history", lambda: [])
    return calls


def _make(schedule=EV, **kw):
    return routines.create_routine("障害", "状況を調べる", schedule, now=NOW, **kw)


def _run(now=NOW):
    return routine_runner.run_due_routines(AgentRuntime(), now)


def _inc(subject="nas-1"):
    return events.emit("homelab.incident", source="homelab", subject=subject, payload={"reopened": False})


def test_validate():
    assert validate({**EV, "match": " nas "}) == {**EV, "match": "nas"}
    assert validate({**EV, "match": ""}) == EV
    with pytest.raises(ValueError):
        validate({"kind": "event", "event": "nope"})
    with pytest.raises(ValueError):
        validate({"kind": "event"})
    assert routines.tool_routine_create("t", "p", "event", event="nope").startswith("Error")
    assert routines.tool_routine_create("t", "p", "event", event="timer.fired").startswith("{")


def test_unconfigured_pack_events_not_offered(monkeypatch, tmp_path):
    assert "homelab.incident" in events.routine_events()
    monkeypatch.setenv("ANCILLA_HOMELAB_PATH", str(tmp_path / "none.yaml"))
    assert "homelab.incident" not in events.routine_events()
    assert "homelab.incident" in events.routine_events(all_known=True)
    assert routines.tool_routine_create("t", "p", "event", event="homelab.incident").startswith("Error")
    with pytest.raises(ValueError, match="未設定"):
        _make()
    (tmp_path / "none.yaml").write_text("", encoding="utf-8")  # 設定したら出る
    assert _make()["schedule"]["event"] == "homelab.incident"
    (tmp_path / "none.yaml").unlink()  # 保存済みは設定が外れても読める
    assert routines.list_routines()[0]["schedule_text"].startswith("homelab.incident")


def test_creation_sets_cursor_and_old_events_ignored(calls):
    _inc()
    r = _make()
    assert r["next_run_at"] == "" and r["last_event_id"] > 0
    assert _run() == 0 and not calls


def test_new_event_triggers_one_run_with_events(calls):
    _make()
    _inc("disk-full")
    assert _run() == 1
    msg, source = calls[0]
    assert "disk-full" in msg and "起きたイベント" in msg and source == "routine"
    assert _run() == 0  # カーソルが進んだ
    assert routines.list_routines()[0]["last_status"] == "ok"


def test_events_coalesce(calls):
    _make()
    for i in range(3):
        _inc(f"inc-{i}")
    assert _run() == 1 and len(calls) == 1
    assert all(f"inc-{i}" in calls[0][0] for i in range(3))


def test_match_filters_and_cursor_advances(calls):
    r = _make({**EV, "match": "nas"})
    _inc("web-1")
    assert _run() == 0 and not calls
    assert routines.get_routine(r["id"])["last_event_id"] > r["last_event_id"]
    _inc("nas-2")
    assert _run() == 1 and "nas-2" in calls[0][0] and "web-1" not in calls[0][0]


def test_other_kinds_ignored(calls):
    _make()
    events.emit("timer.fired", source="timer", subject="1")
    assert _run() == 0


def test_draft_and_disabled_never_run(calls):
    d = _make(draft=True)
    e = _make()
    routines.set_enabled(e["id"], False)
    _inc()
    assert _run() == 0 and not calls
    routines.clear_draft(d["id"])
    assert _run() == 1


def test_reenable_ignores_events_while_stopped(calls):
    e = _make()
    routines.set_enabled(e["id"], False)
    _inc()
    routines.set_enabled(e["id"], True)
    assert _run() == 0


def test_cooldown_blocks_and_keeps_cursor(calls):
    r = _make()
    _inc("a")
    assert _run() == 1
    _inc("b")
    cur = routines.get_routine(r["id"])["last_event_id"]
    assert _run(NOW + timedelta(minutes=5)) == 0
    assert routines.get_routine(r["id"])["last_event_id"] == cur
    assert routines.next_future_run(NOW + timedelta(minutes=5)) == NOW + routines.EVENT_COOLDOWN
    assert _run(NOW + timedelta(minutes=11)) == 1 and "b" in calls[1][0]


def test_time_routines_unaffected(calls):
    t = routines.create_routine("朝", "p", {"kind": "daily", "time": "13:00"}, now=NOW)
    _make()
    _inc()
    assert [x["id"] for x in routines.due_routines(datetime(2026, 12, 19, 13, 0))] == [t["id"]]
    assert routines.next_future_run(NOW) == datetime(2026, 12, 19, 13, 0)
    assert _run(datetime(2026, 12, 19, 13, 0)) == 2


def test_emit_wakes_loop():
    gen = events.generation()
    stop = threading.Event()
    t0 = time.monotonic()
    threading.Timer(0.1, _inc).start()
    events.wait(stop, 5, since=gen)
    assert time.monotonic() - t0 < 2
