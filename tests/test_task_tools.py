import json

import pytest

from ancilla_bot.core.run_context import current_run_id, run_source, run_task_id
from ancilla_bot.heartbeat import db
from ancilla_bot.tools.defs.tasks import task_create, task_update


@pytest.fixture(autouse=True)
def _chat(monkeypatch, tmp_path):
    monkeypatch.setenv("ANCILLA_WORKSPACE_DIR", str(tmp_path))
    t = run_source.set("cli")
    yield
    run_source.reset(t)


def _job() -> int:
    return int(task_create("job", "調べて").split("id=")[1].rstrip("."))


def _status(i):
    return db.get_user_task(i)["status"]


def test_create_rules():
    assert task_create("todo", "x").startswith("Error")  # 期限が要る
    assert task_create("todo", "x", "2000-01-01 00:00:00").startswith("Error")  # 過去
    assert task_create("todo", "x", "2999-01-01 09:00:00") == "Created todo id=1."
    t = db.get_user_task(_job())
    assert t["kind"] == "job" and t["status"] == "pending" and t["scheduled_at"]
    assert task_create("memo", "x").startswith("Error")
    tok = run_source.set("heartbeat")
    try:
        assert task_create("job", "x").startswith("Error")
    finally:
        run_source.reset(tok)


def test_todo_transitions_and_terminal():
    task_create("todo", "x", "2999-01-01 09:00:00")
    assert task_update(1, status="pending").startswith("Error")
    assert task_update(1, progress="p").startswith("Error")
    tok = run_source.set("routine")
    try:
        assert task_update(1, status="completed").startswith("Error")  # 自律は触れない
    finally:
        run_source.reset(tok)
    assert task_update(1, status="completed").startswith("Updated")
    assert db.get_user_task(1)["completed"] == 1
    assert task_update(1, status="cancelled").startswith("Error")  # 終端


def test_job_from_chat():
    j = _job()
    assert task_update(j, status="completed").startswith("Error")
    assert task_update(j, status="pending").startswith("Error")  # waiting_input でない
    assert task_update(j, status="in_progress").startswith("Error")
    assert task_update(j, artifacts=["a.md"]).startswith("Error")
    assert task_update(j, status="cancelled").startswith("Updated")
    k = _job()
    assert db.start_job(k) and _status(k) == "in_progress"
    assert not db.start_job(k)
    db.update_user_task(k, status="waiting_input")
    assert task_update(k, status="pending", progress="答え").startswith("Updated")
    t = db.get_user_task(k)
    assert (t["status"], t["progress"], t["completed"]) == ("pending", "答え", 0)


def test_job_own_run(tmp_path):
    j = _job()
    tok = run_task_id.set(j)
    try:
        assert task_update(j, progress="x").startswith("Error")  # まだ pending
        db.start_job(j)
        assert task_update(j, status="pending").startswith("Error")
        assert task_update(j, progress="半分", artifacts=["out/a.md"]).startswith("Updated")
        assert task_update(j, artifacts=["out/a.md", "b.md"]).startswith("Updated")
        t = db.get_user_task(j)
        assert t["progress"] == "半分" and json.loads(t["artifacts"]) == ["out/a.md", "b.md"]
        assert task_update(j, artifacts=["../evil.md"]).startswith("Error")
        assert task_update(j, artifacts=[str(tmp_path.parent / "x.md")]).startswith("Error")
        assert task_update(j, status="completed").startswith("Updated")
        assert db.get_user_task(j)["completed"] == 1
    finally:
        run_task_id.reset(tok)


def test_job_own_run_works_when_autonomous_but_other_jobs_do_not():
    j, other = _job(), _job()
    db.start_job(j)
    db.start_job(other)
    src, tok = run_source.set("heartbeat"), run_task_id.set(j)
    try:
        assert task_update(j, progress="途中").startswith("Updated")
        assert task_update(other, status="cancelled").startswith("Error")
    finally:
        run_task_id.reset(tok)
        run_source.reset(src)


def test_job_scheduled_at_format_checked_and_past_allowed():
    t = run_source.set("cli")
    try:
        assert task_create("job", "x", "あした").startswith("Error")
        assert task_create("job", "x", "2000-01-01 09:00:00").startswith("Created")
    finally:
        run_source.reset(t)

def test_last_run_id_recorded():
    task_create("todo", "x", "2999-01-01 09:00:00")
    tok = current_run_id.set("run-abc")
    try:
        task_update(1, status="cancelled")
    finally:
        current_run_id.reset(tok)
    assert db.get_user_task(1)["last_run_id"] == "run-abc"


def test_link_run_to_task():
    db.ensure_schema()
    db.create_agent_run("r9", source="job", user_input="u")
    j = _job()
    assert db.start_job(j)
    db.link_run_to_task("r9", j)
    assert db.get_user_task(j)["last_run_id"] == "r9"
    with db._conn() as c:
        assert c.execute("SELECT task_id FROM agent_runs WHERE id='r9'").fetchone()[0] == j


def _ms(op, payload):
    return db.manage_state("user_tasks", op, payload)


def test_manage_state_refuses_task_state_writes():
    assert "task_create" in _ms("insert", {"content": "x", "scheduled_at": "2999-01-01 09:00:00"})
    task_create("todo", "t", "2999-01-01 09:00:00")  # id=1
    j = _job()
    assert "task_update" in _ms("update", {"id": j, "content": "y"})
    assert "task_update" in _ms("delete", {"id": j})
    assert "task_update" in _ms("update", {"id": 1, "completed": True})
    assert db.get_user_task(1)["completed"] == 0 and db.get_user_task(j)["content"] == "調べて"
    assert "task_update" not in _ms("update", {"id": 1, "content": "new"})
    assert db.get_user_task(1)["content"] == "new"


def test_select_shows_state_and_new_schedule_clears_notified():
    task_create("todo", "t", "2999-01-01 09:00:00")
    db.mark_user_tasks_notified([1])
    rows = _ms("select", {})
    assert all(k in rows for k in ("kind", "status", "notified_at", "progress"))
    _ms("update", {"id": 1, "scheduled_at": "2999-02-01 09:00:00"})
    assert db.get_user_task(1)["notified_at"] == ""
