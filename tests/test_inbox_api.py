import threading
from datetime import datetime, timedelta

import httpx
import pytest

from ancilla_bot.api import server
from ancilla_bot.autonomy import routines
from ancilla_bot.heartbeat import db
from ancilla_bot.homelab import store

DAILY = {"kind": "daily", "time": "08:00"}


@pytest.fixture
def api():
    srv = server.make_server("127.0.0.1", 0, lambda m, i, **kw: "x")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    h = lambda role: {"Authorization": f"Bearer {store.create_api_token(role, role)}"}  # noqa: E731
    yield base, h("read"), h("operate")
    srv.shutdown()
    srv.server_close()


def job(status="pending", progress="", kind="job", scheduled="2020-01-01 00:00:00"):
    i = db.create_user_task(kind, "c", scheduled)
    db.update_user_task(i, status=status, progress=progress)
    return i


def audit():
    with db._conn() as c:
        return [r[0] for r in c.execute("SELECT args_summary FROM audit_log WHERE tool_name='inbox' ORDER BY id")]


def test_list_shape_and_all_filter(api):
    base, r, _ = api
    a, b = job("waiting_input", "q?"), job("completed")
    t = job(kind="todo")
    old = job("completed")
    with db._conn() as c:
        c.execute("UPDATE user_tasks SET created_at = ? WHERE id = ?", ((datetime.now() - timedelta(days=9)).strftime("%Y-%m-%d %H:%M:%S"), old))
    db.get_user_task(a)
    with db._conn() as c:
        c.execute("INSERT INTO agent_tasks (scheduled_at, content, source, created_at) VALUES ('2020-01-01 00:00:00', 'mine', 'self', '2020-01-01 00:00:00')")
        c.execute("INSERT INTO agent_tasks (scheduled_at, content, source, created_at) VALUES ('2020-01-01 00:00:00', 'hb', 'heartbeat', '2020-01-01 00:00:00')")
    d = httpx.get(base + "/api/v1/tasks", headers=r).json()
    assert [x["id"] for x in d["jobs"]] == [a] and [x["id"] for x in d["todos"]] == [t]
    assert d["jobs"][0]["progress"] == "q?" and d["jobs"][0]["artifacts"] == []
    assert [x["content"] for x in d["agent_tasks"]] == ["mine"]
    d = httpx.get(base + "/api/v1/tasks?all=1", headers=r).json()
    assert [x["id"] for x in d["jobs"]] == [a, b]  # 9日前に作られた終了済みは出ない


def test_reply(api):
    base, _, o = api
    j = job("waiting_input", "どれ？")
    for bad in ("", "  ", "x" * 2001, 5):
        assert httpx.post(f"{base}/api/v1/tasks/{j}/reply", headers=o, json={"text": bad}).status_code == 400
    assert httpx.post(f"{base}/api/v1/tasks/999/reply", headers=o, json={"text": "a"}).status_code == 404
    assert httpx.post(f"{base}/api/v1/tasks/{j}/reply", headers=o, json={"text": "A"}).status_code == 200
    t = db.get_user_task(j)
    assert t["status"] == "pending" and t["progress"] == "どれ？\n利用者の答え: A"
    assert httpx.post(f"{base}/api/v1/tasks/{j}/reply", headers=o, json={"text": "B"}).status_code == 409
    assert httpx.post(f"{base}/api/v1/tasks/{job(kind='todo')}/reply", headers=o, json={"text": "B"}).status_code == 409
    assert audit() == [f"reply task {j}"]


def test_cancel(api):
    base, _, o = api
    j, t, done = job("in_progress"), job(kind="todo"), job("completed")
    assert httpx.post(f"{base}/api/v1/tasks/{j}/cancel", headers=o).status_code == 200
    assert httpx.post(f"{base}/api/v1/tasks/{t}/cancel", headers=o).status_code == 200
    assert db.get_user_task(j)["status"] == "cancelled" and db.get_user_task(t)["completed"] == 1
    assert httpx.post(f"{base}/api/v1/tasks/{done}/cancel", headers=o).status_code == 409
    assert httpx.post(f"{base}/api/v1/tasks/{j}/cancel", headers=o).status_code == 409
    assert httpx.post(f"{base}/api/v1/tasks/999/cancel", headers=o).status_code == 404
    assert audit() == [f"cancel job {j}", f"cancel todo {t}"]


def test_routines(api):
    base, r, o = api
    a = routines.create_routine("a", "p", DAILY)["id"]
    d = routines.create_routine("d", "p", DAILY, draft=True)["id"]
    rows = httpx.get(base + "/api/v1/routines", headers=r).json()
    assert [x["id"] for x in rows] == [a, d] and rows[0]["schedule_text"] and rows[1]["draft"]
    assert httpx.post(f"{base}/api/v1/routines/{a}/disable", headers=o).json()["enabled"] is False
    assert httpx.post(f"{base}/api/v1/routines/{a}/enable", headers=o).json()["enabled"] is True
    assert httpx.post(f"{base}/api/v1/routines/{d}/enable", headers=o).status_code == 409
    assert httpx.post(f"{base}/api/v1/routines/999/enable", headers=o).status_code == 404
    assert httpx.delete(f"{base}/api/v1/routines/{a}", headers=o).status_code == 200
    assert httpx.delete(f"{base}/api/v1/routines/{a}", headers=o).status_code == 404
    assert audit() == [f"disable routine {a}", f"enable routine {a}", f"delete routine {a}"]


def test_read_token_forbidden(api):
    base, r, _ = api
    j = job("waiting_input")
    rid = routines.create_routine("a", "p", DAILY)["id"]
    for method, path in [
        ("POST", f"/tasks/{j}/reply"), ("POST", f"/tasks/{j}/cancel"), ("POST", f"/routines/{rid}/enable"),
        ("POST", f"/routines/{rid}/disable"), ("DELETE", f"/routines/{rid}"),
    ]:
        assert httpx.request(method, base + "/api/v1" + path, headers=r, json={"text": "a"}).status_code == 403
    assert db.get_user_task(j)["status"] == "waiting_input" and routines.get_routine(rid) is not None
    assert audit() == []


def test_cancel_running_job_stops_its_run():
    """進行中の job をやめると、動いている Run にも取り消しを立てる（待っている job では立てない）。"""
    from ancilla_bot.api import inbox_api

    calls = []
    j, p = job("in_progress"), job("pending")
    assert inbox_api.cancel(p, stop_running=lambda: calls.append(1) or True)[0] == 200
    assert calls == []
    assert inbox_api.cancel(j, stop_running=lambda: calls.append(1) or True)[0] == 200
    assert calls == [1]
