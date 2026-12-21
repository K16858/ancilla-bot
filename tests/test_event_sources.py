import json
import threading
import time
from datetime import datetime, timedelta

from ancilla_bot.assistant import timers
from ancilla_bot.autonomy import routines
from ancilla_bot.core import events
from ancilla_bot.homelab import pack
from ancilla_bot.heartbeat import db

NOW = datetime(2030, 1, 1, 12, 0, 0)


def _ts(sec):
    return (NOW + timedelta(seconds=sec)).strftime("%Y-%m-%d %H:%M:%S")


def _reminder(sec, completed=0):
    with db._conn() as c:
        c.execute(
            "INSERT INTO reminders (scheduled_at, content, completed, created_at) VALUES (?, 'x', ?, ?)",
            (_ts(sec), completed, _ts(-100)),
        )


def test_wait_timeout_clamps():
    assert events.wait_timeout(None, 60, NOW) == 60
    assert events.wait_timeout(NOW + timedelta(seconds=10), 60, NOW) == 10
    assert events.wait_timeout(NOW + timedelta(seconds=0.1), 60, NOW) == 0.5
    assert events.wait_timeout(NOW + timedelta(seconds=500), 60, NOW) == 60
    assert events.wait_timeout(NOW - timedelta(seconds=5), 60, NOW) == 0.5


def test_next_future_due_skips_overdue_and_completed():
    db.ensure_schema()
    assert db.next_future_due(NOW) is None
    _reminder(-30)  # 期限切れ
    _reminder(20, completed=1)  # 完了済み
    assert db.next_future_due(NOW) is None
    _reminder(90)
    _reminder(40)
    assert db.next_future_due(NOW) == NOW + timedelta(seconds=40)


def test_next_future_due_user_task_filters():
    db.create_user_task("todo", "a", _ts(30))
    db.create_user_task("job", "j", _ts(10))  # job は heartbeat の対象外
    assert db.next_future_due(NOW) == NOW + timedelta(seconds=30)


def test_next_future_job():
    db.ensure_schema()
    db.create_user_task("job", "overdue", _ts(-5))
    db.create_user_task("todo", "t", _ts(5))
    done = db.create_user_task("job", "done", _ts(10))
    db.set_user_task_status([done], "completed")
    assert db.next_future_job(NOW) is None
    db.create_user_task("job", "late", _ts(300))
    db.create_user_task("job", "soon", _ts(60))
    assert db.next_future_job(NOW) == NOW + timedelta(seconds=60)


def test_next_future_run_skips_overdue_and_disabled():
    a = routines.create_routine("a", "p", {"kind": "interval", "every_min": 10}, now=NOW)
    b = routines.create_routine("b", "p", {"kind": "interval", "every_min": 5}, now=NOW)
    assert routines.next_future_run(NOW) == NOW + timedelta(minutes=5)
    routines.set_enabled(b["id"], False)
    assert routines.next_future_run(NOW) == NOW + timedelta(minutes=10)
    assert routines.next_future_run(NOW + timedelta(minutes=11)) is None  # 過ぎたものは対象外
    _ = a


def _waits_wake(action):
    stop = threading.Event()
    done = threading.Event()
    t0 = time.monotonic()

    def waiter():
        events.wait(stop, 20)
        done.set()

    th = threading.Thread(target=waiter)
    th.start()
    time.sleep(0.2)
    action()
    assert done.wait(5)
    th.join()
    assert time.monotonic() - t0 < 10


def test_manage_state_reminder_insert_wakes():
    at = (datetime.now() + timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")
    _waits_wake(lambda: db.manage_state("reminders", "insert", {"scheduled_at": at, "content": "x"}))


def test_create_user_task_and_routine_wake():
    _waits_wake(lambda: db.create_user_task("todo", "x", _ts(0)))
    _waits_wake(lambda: routines.create_routine("a", "p", {"kind": "interval", "every_min": 5}))


def test_manage_state_select_does_not_wake():
    stop = threading.Event()
    th = threading.Timer(0.3, lambda: db.manage_state("reminders", "select", {}))
    th.start()
    t0 = time.monotonic()
    events.wait(stop, 1.0)
    th.join()
    assert time.monotonic() - t0 >= 0.9


def test_firing_timer_records_event():
    t = timers.create_timer(1)
    later = datetime.now().astimezone() + timedelta(seconds=5)
    assert len(timers.process_due_timers(now=later)) == 1
    rows = [e for e in events.pending("timer.fired") if e["subject"] == str(timers.parse_id(t["id"]))]
    assert len(rows) == 1 and rows[0]["source"] == "timer"


def test_homelab_hook_records_event():
    pack.record_incident_event("INC-0001", True)
    (e,) = [e for e in events.pending("homelab.incident") if e["subject"] == "INC-0001"]
    assert e["source"] == "homelab" and json.loads(e["payload"]) == {"reopened": True}


def test_wake_during_the_iteration_is_not_lost():
    """ループは1回の始めに generation() を取る。処理や期限の問い合わせの間の wake でも、待たずに次の回へ進む。"""
    import threading
    import time

    from ancilla_bot.core import events

    stop = threading.Event()
    gen = events.generation()
    events.wake()  # 処理中に仕事が足された
    t0 = time.monotonic()
    events.wait_next(stop, lambda: None, 30.0, since=gen, label="test")
    assert time.monotonic() - t0 < 5.0
