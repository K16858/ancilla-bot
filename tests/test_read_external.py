"""Run が外のもの（Web・検索・外部サービス）を読んだ印。"""

import pytest

from ancilla_bot.autonomy import job_runner
from ancilla_bot.core import agent_loop
from ancilla_bot.core.agent_loop import run_agent_loop_with_tools
from ancilla_bot.core.run_context import has_read_external, mark_read_external, read_external, run_source
from ancilla_bot.heartbeat import db, migrations
from ancilla_bot.runtime import capability
from ancilla_bot.runtime.approval import approve_run, save_pending_approval
from ancilla_bot.runtime.policy import ALLOW, REQUIRE_APPROVAL, decide
from ancilla_bot.tools import registry as registry_mod
from tests.test_agent_loop_e2e import FakeCaller, _act, _answer


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    db.ensure_schema()
    monkeypatch.setenv("ANCILLA_VERIFY_ANSWER", "false")
    monkeypatch.setattr(agent_loop, "compose_run_system", lambda *a, **k: "sys")
    monkeypatch.setitem(capability._BUILTIN, "demo_ext", ("external_read", "web"))
    monkeypatch.setitem(capability._BUILTIN, "demo_loc", ("local_read", "os"))
    monkeypatch.setitem(capability._BUILTIN, "demo_wr", ("external_write", "web"))


def _tools(monkeypatch, **funcs):
    for name, fn in funcs.items():
        monkeypatch.setitem(registry_mod.TOOL_REGISTRY, name, fn)


def _use(monkeypatch, caller):
    monkeypatch.setattr(agent_loop, "get_tool_caller", lambda: caller)


def _runs():
    return db.list_agent_runs()


def test_migration_adds_column():
    assert migrations.BASELINE + len(migrations.MIGRATIONS) >= 6
    with db._conn() as c:
        cols = {r[1] for r in c.execute("PRAGMA table_info(agent_runs)")}
    assert "read_external" in cols
    db.create_agent_run("r0", source="user", user_input="x")
    assert db.get_agent_run("r0")["read_external"] == 0


def test_external_tool_marks_run(monkeypatch):
    _tools(monkeypatch, demo_ext=lambda **kw: "page body")
    seen = []
    _use(monkeypatch, FakeCaller(_act("demo_ext"), _answer("ok")))
    run_agent_loop_with_tools("hi", source="user")
    assert [r["read_external"] for r in _runs()] == [1]
    assert not has_read_external()  # Run の外へ漏れない


def test_local_tool_does_not_mark(monkeypatch):
    _tools(monkeypatch, demo_loc=lambda **kw: "local")
    _use(monkeypatch, FakeCaller(_act("demo_loc"), _answer("ok")))
    run_agent_loop_with_tools("hi", source="user")
    assert [r["read_external"] for r in _runs()] == [0]


def test_error_result_does_not_mark(monkeypatch):
    _tools(monkeypatch, demo_ext=lambda **kw: "Error: boom")
    _use(monkeypatch, FakeCaller(_act("demo_ext"), _answer("ok")))
    run_agent_loop_with_tools("hi", source="user")
    assert [r["read_external"] for r in _runs()] == [0]


def test_mark_does_not_leak_into_next_run(monkeypatch):
    seen = []
    _tools(monkeypatch, demo_ext=lambda **kw: "body", demo_loc=lambda **kw: seen.append(has_read_external()) or "l")
    _use(monkeypatch, FakeCaller(_act("demo_ext"), _answer("a"), _act("demo_loc"), _answer("b")))
    run_agent_loop_with_tools("one", source="user")
    run_agent_loop_with_tools("two", source="user")
    assert seen == [False]
    assert sorted(r["read_external"] for r in _runs()) == [0, 1]


def test_marked_run_ending_in_approval_pending_is_recorded(monkeypatch):
    _tools(monkeypatch, demo_ext=lambda **kw: "body", demo_wr=lambda **kw: "sent")
    _use(monkeypatch, FakeCaller(_act("demo_ext"), _act("demo_wr"), _answer("never")))
    monkeypatch.setenv("ANCILLA_APPROVAL_MODE", "auto")
    out, _ = run_agent_loop_with_tools("hi", source="user")
    run = _runs()[0]
    assert run["status"] == "awaiting_approval" and run["read_external"] == 1  # auto でも外を読んだ後は承認


def test_resume_of_approved_call_restores_mark(monkeypatch):
    marks = []
    _tools(monkeypatch, demo_wr=lambda **kw: "sent", demo_loc=lambda **kw: marks.append(has_read_external()) or "l")
    db.create_agent_run("rr", source="user", user_input="x")
    db.mark_run_read_external("rr")
    sid = db.create_agent_run_step("rr", turn_index=0, status="approval_pending", action="demo_wr", action_input={})
    save_pending_approval(
        run_id="rr", tool_name="demo_wr", args={}, turn_index=0, step_id=sid,
        messages=[{"role": "user", "content": "x"}], source="user",
    )
    _use(monkeypatch, FakeCaller(_act("demo_loc"), _answer("done")))
    approve_run("rr")
    assert marks == [True]
    assert not has_read_external()


def test_resume_of_unmarked_run_stays_unmarked(monkeypatch):
    marks = []
    _tools(monkeypatch, demo_wr=lambda **kw: "sent", demo_loc=lambda **kw: marks.append(has_read_external()) or "l")
    db.create_agent_run("ru", source="user", user_input="x")
    sid = db.create_agent_run_step("ru", turn_index=0, status="approval_pending", action="demo_loc", action_input={})
    save_pending_approval(
        run_id="ru", tool_name="demo_loc", args={}, turn_index=0, step_id=sid,
        messages=[{"role": "user", "content": "x"}], source="user",
    )
    _use(monkeypatch, FakeCaller(_act("demo_loc"), _answer("done")))
    approve_run("ru")
    assert marks and set(marks) == {False}


def test_child_run_inherits_parent_mark(monkeypatch):
    marks = []
    _tools(monkeypatch, demo_loc=lambda **kw: marks.append(has_read_external()) or "l")
    db.create_agent_run("p", source="user", user_input="x")
    db.mark_run_read_external("p")
    _use(monkeypatch, FakeCaller(_act("demo_loc"), _answer("a")))
    run_agent_loop_with_tools("resume", source="user", parent_run_id="p")
    assert marks == [True]
    assert [r["read_external"] for r in _runs() if r["id"] != "p"] == [1]


def test_job_starts_marked_when_previous_run_read_external(monkeypatch):
    from datetime import datetime

    from ancilla_bot.core.execution import AgentRuntime

    marks = []
    _tools(monkeypatch, demo_loc=lambda **kw: marks.append(has_read_external()) or "l")
    j = db.create_user_task("job", "調べて", "2026-12-20 11:00:00")
    assert db.task_read_external(j) is False
    db.create_agent_run("old", source="job", user_input="x")
    db.mark_run_read_external("old")
    with db._conn() as c:
        c.execute("UPDATE agent_runs SET task_id = ? WHERE id = 'old'", (j,))
    assert db.task_read_external(j) is True
    _use(monkeypatch, FakeCaller(_act("demo_loc"), _answer("ok")))
    assert job_runner.run_next_job(AgentRuntime(), datetime(2026, 12, 20, 12, 0)) is True
    assert marks == [True]


def _job(owner="user"):
    return db.create_user_task("job", "MARKER", "2026-12-20 11:00:00", owner=owner)


def _job_that_read_the_web():
    db.create_agent_run("web", source="job", user_input="x")
    db.mark_run_read_external("web")
    db.link_run_to_task("web", _job())


@pytest.mark.parametrize(
    "make,marked",
    [
        (lambda: _job("agent:other"), 1),
        (lambda: _job("mail"), 1),
        (_job_that_read_the_web, 1),
        (_job, 0),
        (lambda: db.create_user_task("todo", "MARKER", "2026-12-20 11:00:00"), 0),
    ],
)
def test_reading_the_task_list_marks_run_only_for_outside_text(monkeypatch, make, marked):
    """仕事の一覧には、ほかのエージェントやメールの差出人の文、Web を読んだ Run の途中経過が入る。"""
    from ancilla_bot.tools.defs.memory_state import manage_state

    make()
    seen = []
    _tools(monkeypatch, demo_loc=lambda **kw: seen.append(out := manage_state("user_tasks", "select", {})) or out)
    _use(monkeypatch, FakeCaller(_act("demo_loc"), _answer("ok")))
    run_agent_loop_with_tools("hi", source="user")
    assert "MARKER" in seen[0]
    assert [r["read_external"] for r in _runs() if r["id"] != "web"] == [marked]


@pytest.mark.parametrize("path,marked", [("agent/a.md", 1), ("mine/a.md", 0), ("agent-notes/a.md", 0)])
def test_reading_a_file_written_for_other_agents_marks_run(monkeypatch, tmp_path, path, marked):
    """agent/ には、ほかのエージェントの頼みで書いた文が入る。"""
    from ancilla_bot.tools.workspace_io import read_file

    monkeypatch.setenv("ANCILLA_WORKSPACE_DIR", str(tmp_path))
    (tmp_path / path).parent.mkdir()
    (tmp_path / path).write_text("MARKER", encoding="utf-8")
    _tools(monkeypatch, demo_loc=lambda **kw: read_file(path))
    _use(monkeypatch, FakeCaller(_act("demo_loc"), _answer("ok")))
    run_agent_loop_with_tools("hi", source="user")
    assert [r["read_external"] for r in _runs()] == [marked]


def test_reading_the_digest_marks_run(monkeypatch):
    from ancilla_bot.notifications import store
    from ancilla_bot.tools.notify_user import notification_digest

    rows = []
    monkeypatch.setattr(store, "take_digest", lambda n: rows)
    _tools(monkeypatch, demo_loc=lambda **kw: notification_digest())
    for expected in (0, 1):
        _use(monkeypatch, FakeCaller(_act("demo_loc"), _answer("ok")))
        run_agent_loop_with_tools("hi", source="routine")
        assert sorted(r["read_external"] for r in _runs())[-1] == expected
        rows.append({"title": "", "source": "job", "created_at": "2026-12-20T11:00:00", "message": "m", "reason": ""})


@pytest.mark.parametrize(
    "mode,marked,expected",
    [
        ("auto", True, REQUIRE_APPROVAL),
        ("auto", False, ALLOW),
        ("standard", False, REQUIRE_APPROVAL),
        ("standard", True, REQUIRE_APPROVAL),
    ],
)
def test_policy_external_write(monkeypatch, mode, marked, expected):
    monkeypatch.setenv("ANCILLA_APPROVAL_MODE", mode)
    _tools(monkeypatch, demo_wr=lambda **kw: "x")
    tok = run_source.set("user")
    ext = read_external.set(False)
    try:
        if marked:
            mark_read_external()
        assert decide("demo_wr").verdict == expected
    finally:
        read_external.reset(ext)
        run_source.reset(tok)
