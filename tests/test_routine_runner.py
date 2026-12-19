import threading
from datetime import datetime

import pytest

from ancilla_bot.autonomy import routine_runner, routines
from ancilla_bot.core.agent_loop import SUSPENDED_REPLY
from ancilla_bot.core.execution import AgentRuntime
from ancilla_bot.core.run_context import is_autonomous, run_source
from ancilla_bot.notifications.store import list_notifications

DAILY = {"kind": "daily", "time": "08:00"}
T0 = datetime(2026, 12, 19, 7, 0)
DUE = datetime(2026, 12, 19, 8, 0)  # 初回の予定時刻ちょうど


class _Calls(list):
    box: dict
    kw: dict


@pytest.fixture
def calls(monkeypatch):
    calls = _Calls()
    box = {"reply": "おはようございます。今日の予定です。"}

    def fake(msg, history, on_turn=None, source="user", **kw):
        calls.append((msg, source))
        calls.kw = kw
        r = box["reply"]
        if isinstance(r, Exception):
            raise r
        return r, None

    monkeypatch.setattr(routine_runner, "run_agent_loop_with_tools", fake)
    monkeypatch.setattr(routine_runner, "is_edge_session", lambda: False)
    monkeypatch.setattr(routine_runner, "load_active_history", lambda: [])
    calls.box = box
    return calls


def _make(**kw):
    return routines.create_routine("朝の報告", "天気を教えて", DAILY, now=T0, **kw)


def test_routine_source_is_autonomous():
    token = run_source.set("routine")
    try:
        assert is_autonomous()
    finally:
        run_source.reset(token)


def test_due_routine_runs_once(calls):
    r = _make()
    assert routine_runner.run_due_routines(AgentRuntime(), DUE) == 1
    msg, source = calls[0]
    assert calls.kw["max_turns"] == routine_runner.ROUTINE_MAX_TOOL_TURNS == 12
    assert source == "routine" and "朝の報告" in msg and "天気を教えて" in msg and "遅れて" not in msg
    assert "notify_user は使わない" in msg
    got = routines.get_routine(r["id"])
    assert got["last_status"] == "ok" and got["next_run_at"] == "2026-12-20 08:00:00"
    n = [x for x in list_notifications() if x["category"] == "routine"]
    assert len(n) == 1 and n[0]["level"] == "info" and n[0]["detail"] == "朝の報告"
    assert routine_runner.run_due_routines(AgentRuntime(), DUE) == 0
    assert len(calls) == 1


def test_late_run(calls):
    r = _make()
    now = datetime(2026, 12, 19, 8, 11)
    assert routine_runner.run_due_routines(AgentRuntime(), now) == 1
    assert "遅れて実行" in calls[0][0] and "2026-12-19 08:00:00" in calls[0][0]
    assert routines.get_routine(r["id"])["last_status"] == "late"
    assert "遅れて実行" in [x for x in list_notifications() if x["category"] == "routine"][0]["detail"]


def test_failure_records_and_warns(calls):
    r = _make()
    calls.box["reply"] = "内部エラー: boom"
    assert routine_runner.run_due_routines(AgentRuntime(), DUE) == 1
    got = routines.get_routine(r["id"])
    assert got["last_status"] == "failed" and got["next_run_at"] == "2026-12-20 08:00:00"
    n = [x for x in list_notifications() if x["category"] == "routine"]
    assert n[0]["level"] == "warning" and "朝の報告" in n[0]["message"] and "boom" in n[0]["detail"]


def test_exception_is_failure(calls):
    r = _make()
    calls.box["reply"] = RuntimeError("kaboom")
    assert routine_runner.run_due_routines(AgentRuntime(), DUE) == 1
    assert routines.get_routine(r["id"])["last_status"] == "failed"


def test_interrupted_stays_due(calls):
    r = _make()
    calls.box["reply"] = SUSPENDED_REPLY
    assert routine_runner.run_due_routines(AgentRuntime(), DUE) == 0
    got = routines.get_routine(r["id"])
    assert got["last_status"] == "" and got["next_run_at"] == "2026-12-19 08:00:00"
    assert [x for x in list_notifications() if x["category"] == "routine"] == []


def test_user_cancel_skips_this_slot(calls):
    r = _make()
    calls.box["reply"] = "処理をキャンセルしました。"
    assert routine_runner.run_due_routines(AgentRuntime(), DUE) == 1
    got = routines.get_routine(r["id"])
    assert got["last_status"] == "cancelled" and got["next_run_at"] == "2026-12-20 08:00:00"
    assert [x for x in list_notifications() if x["category"] == "routine"] == []


def test_stale_cancel_flag_does_not_block(calls):
    from ancilla_bot.core import cancel

    _make()
    cancel._cancel_event.set()  # 夜に取り消して、そのまま会話が無かった
    try:
        assert routine_runner.run_due_routines(AgentRuntime(), DUE) == 1
        assert not cancel.is_cancelled()
    finally:
        cancel.reset_cancel()


def test_busy_runtime_runs_nothing(calls):
    r = _make()
    rt = AgentRuntime()
    assert rt.try_begin("interactive")
    assert routine_runner.run_due_routines(rt, DUE) == 0
    assert calls == [] and [x["id"] for x in routines.due_routines(DUE)] == [r["id"]]


def test_not_due_and_disabled_untouched(calls):
    _make()
    off = routines.create_routine("off", "p", DAILY, now=T0)
    routines.set_enabled(off["id"], False)
    assert routine_runner.run_due_routines(AgentRuntime(), datetime(2026, 12, 19, 7, 59)) == 0
    assert routine_runner.run_due_routines(AgentRuntime(), DUE) == 1  # 無効の分は動かない
    assert len(calls) == 1 and "off" not in calls[0][0].split("\n")[0]


def test_routine_loop_one_tick(calls, monkeypatch):
    routines.create_routine("朝の報告", "天気を教えて", DAILY, now=datetime(2020, 1, 1))  # 実時刻でもう期限切れ
    stop = threading.Event()
    monkeypatch.setattr(stop, "wait", lambda t: stop.set())
    routine_runner.routine_loop(AgentRuntime(), stop)
    assert len(calls) == 1
