import threading
import time

from ancilla_bot.core import events
from ancilla_bot.core.execution import AgentRuntime
from ancilla_bot.heartbeat import db


def _later(fn, delay=0.2):
    t = threading.Timer(delay, fn)
    t.start()
    return t


def test_migration_creates_core_events():
    db.ensure_schema()
    with db._conn() as c:
        names = {r[0] for r in c.execute("SELECT name FROM sqlite_master")}
    assert "core_events" in names and "idx_core_events_handled" in names


def test_emit_records_row_and_returns_id():
    a = events.emit("timer.fired", source="timers", subject="T1", payload={"x": 1})
    b = events.emit("other", source="t")
    assert a > 0 and b == a + 1
    with db._conn() as c:
        row = c.execute("SELECT kind, source, subject, payload, handled_at FROM core_events WHERE id = ?", (a,)).fetchone()
    assert row == ("timer.fired", "timers", "T1", '{"x": 1}', "")


def test_emit_survives_db_failure(monkeypatch):
    monkeypatch.setattr(db, "ensure_schema", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    assert events.emit("k", source="s") == 0


def test_pending_and_mark_handled():
    a = events.emit("a", source="s")
    b = events.emit("b", source="s")
    c = events.emit("a", source="s")
    assert [e["id"] for e in events.pending()] == [a, b, c]
    assert [e["id"] for e in events.pending("a")] == [a, c]
    assert len(events.pending(limit=2)) == 2
    events.mark_handled(a)
    assert [e["id"] for e in events.pending()] == [b, c]


def test_wait_returns_early_on_emit():
    stop = threading.Event()
    t = _later(lambda: events.emit("k", source="s"))
    t0 = time.monotonic()
    events.wait(stop, 5)
    t.join()
    assert time.monotonic() - t0 < 3


def test_wait_wakes_all_waiters():
    stop = threading.Event()
    done = []
    ts = [threading.Thread(target=lambda: (events.wait(stop, 5), done.append(1))) for _ in range(3)]
    for t in ts:
        t.start()
    time.sleep(0.3)
    events.wake()
    for t in ts:
        t.join(3)
    assert len(done) == 3


def test_wait_returns_early_on_stop():
    stop = threading.Event()
    t = _later(lambda: (stop.set(), events.wake()))  # Event.set だけでは起きない。daemon と同じく wake() も呼ぶ
    t0 = time.monotonic()
    events.wait(stop, 5)
    t.join()
    assert time.monotonic() - t0 < 3
    t0 = time.monotonic()
    events.wait(stop, 5)  # すでに stop 済みなら即戻る
    assert time.monotonic() - t0 < 1


def test_wait_times_out_when_nothing_happens():
    t0 = time.monotonic()
    events.wait(threading.Event(), 0.1)
    assert 0.05 <= time.monotonic() - t0 < 3


def test_earlier_wake_does_not_cut_next_wait():
    events.wake()
    t0 = time.monotonic()
    events.wait(threading.Event(), 0.3)
    assert time.monotonic() - t0 >= 0.25


def test_runtime_end_wakes_waiter():
    rt = AgentRuntime()
    rt.begin("autonomous")
    t = _later(rt.end)
    t0 = time.monotonic()
    events.wait(threading.Event(), 5)
    t.join()
    assert time.monotonic() - t0 < 3
