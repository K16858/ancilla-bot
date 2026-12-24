import json
from datetime import datetime

import pytest

from ancilla_bot.autonomy import job_runner
from ancilla_bot.core import agent_loop
from ancilla_bot.core.agent_loop import SUSPENDED_REPLY
from ancilla_bot.core.execution import AgentRuntime
from ancilla_bot.core.run_context import is_autonomous, run_source
from ancilla_bot.heartbeat import db
from ancilla_bot.notifications.store import list_notifications
from ancilla_bot.runtime import approval, capability
from ancilla_bot.tools import registry as registry_mod
from tests.test_agent_loop_e2e import FakeCaller, _act, _answer

NOW = datetime(2026, 12, 20, 12, 0)


def _job(content="調べて", at="2026-12-20 11:00:00") -> int:
    return db.create_user_task("job", content, at)


def _notes():
    return [n for n in list_notifications() if n["category"] == "task"]


def test_job_source_is_autonomous():
    token = run_source.set("job")
    try:
        assert is_autonomous()
    finally:
        run_source.reset(token)


@pytest.mark.parametrize(
    "status,level",
    [("completed", "info"), ("failed", "warning"), ("waiting_input", "notice")],
)
def test_settle_notifies_by_status(status, level):
    j = _job()
    db.start_job(j)
    db.update_user_task(j, status=status, progress="質問です", artifacts=["out/a.md"])
    job_runner.settle_job(j, "最終報告")
    n = _notes()
    assert len(n) == 1 and n[0]["level"] == level
    if status == "completed":
        assert n[0]["message"] == "最終報告" and "out/a.md" in n[0]["detail"]
    if status == "waiting_input":
        assert n[0]["message"] == "質問です"


def test_settle_cancelled_is_silent():
    j = _job()
    db.start_job(j)
    db.set_user_task_status([j], "cancelled")
    job_runner.settle_job(j, "何か")
    assert _notes() == [] and db.get_user_task(j)["status"] == "cancelled"


@pytest.mark.parametrize("reply", [SUSPENDED_REPLY, "処理をキャンセルしました。"])
def test_settle_suspended_or_cancelled_goes_back_to_pending(reply):
    j = _job()
    db.start_job(j)
    job_runner.settle_job(j, reply)
    assert db.get_user_task(j)["status"] == "pending" and _notes() == []


def test_settle_without_report_waits_for_input_and_keeps_progress():
    j = _job()
    db.start_job(j)
    db.update_user_task(j, progress="半分まで")
    job_runner.settle_job(j, "エラー: LLM 失敗")
    t = db.get_user_task(j)
    assert t["status"] == "waiting_input" and t["progress"].startswith("半分まで\n報告なしで終了")
    assert len(_notes()) == 1 and _notes()[0]["level"] == "warning"


def test_settle_without_report_delivers_the_answer():
    j = _job()
    db.start_job(j)
    answer = "調べた結果をまとめました。メモは notes/a.md にあります。要点は三つです。"
    job_runner.settle_job(j, answer)
    assert db.get_user_task(j)["status"] == "waiting_input"
    note = _notes()[0]
    assert note["message"] == answer and "完了の記録が無い" in (note.get("detail") or "")


@pytest.fixture
def calls(monkeypatch):
    calls = []

    def fake(msg, history, on_turn=None, source="user", **kw):
        calls.append((msg, source, kw))
        return "報告", None

    monkeypatch.setattr(job_runner, "run_agent_loop_with_tools", fake)
    monkeypatch.setattr(job_runner, "load_active_history", lambda: [])
    return calls


def test_one_job_per_call_oldest_first(calls):
    a, b = _job("古い", "2026-12-20 09:00:00"), _job("新しい", "2026-12-20 10:00:00")
    _job("まだ先", "2026-12-21 09:00:00")
    rt = AgentRuntime()
    assert job_runner.run_next_job(rt, NOW) is True
    assert len(calls) == 1 and "古い" in calls[0][0] and calls[0][1:] == ("job", {"max_turns": job_runner.JOB_MAX_TOOL_TURNS, "read_external": False})
    assert db.get_user_task(a)["status"] == "waiting_input"  # 報告なしで終了（偽の Run は task_update しない）
    assert db.get_user_task(b)["status"] == "pending"
    assert job_runner.run_next_job(rt, NOW) is True and "新しい" in calls[1][0]
    assert job_runner.run_next_job(rt, NOW) is False and len(calls) == 2


def test_busy_runtime_does_not_claim(calls):
    j = _job()
    rt = AgentRuntime()
    assert rt.try_begin("interactive")
    assert job_runner.run_next_job(rt, NOW) is False
    assert db.get_user_task(j)["status"] == "pending" and calls == []


def test_exception_goes_through_settle(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("x")

    monkeypatch.setattr(job_runner, "run_agent_loop_with_tools", boom)
    monkeypatch.setattr(job_runner, "load_active_history", lambda: [])
    j = _job()
    rt = AgentRuntime()
    assert job_runner.run_next_job(rt, NOW) is True
    assert db.get_user_task(j)["status"] == "waiting_input" and rt.current_kind() is None


def test_restart_recovery_requeues_in_progress():
    j, k = _job(), _job()
    db.start_job(j)
    db.update_user_task(k, status="waiting_input")
    assert db.requeue_running_jobs() == 1
    assert db.get_user_task(j)["status"] == "pending" and db.get_user_task(k)["status"] == "waiting_input"


def test_real_loop_job_completes_with_task_update(monkeypatch, tmp_path):
    monkeypatch.setenv("ANCILLA_WORKSPACE_DIR", str(tmp_path))
    monkeypatch.setenv("ANCILLA_VERIFY_ANSWER", "false")
    monkeypatch.setattr(agent_loop, "compose_run_system", lambda *a, **k: "sys")
    monkeypatch.setattr(job_runner, "load_active_history", lambda: [])
    j = _job()
    seen = []
    for name in ("task_update", "task_create"):  # 結果を覚えておく
        real = registry_mod.TOOL_REGISTRY[name]
        monkeypatch.setitem(
            registry_mod.TOOL_REGISTRY, name, lambda _r=real, _n=name, **kw: seen.append((_n, _r(**kw))) or seen[-1][1]
        )
    caller = FakeCaller(
        _act("task_create", {"kind": "job", "content": "増やす"}),
        _act("task_update", {"id": j, "progress": "調べた", "artifacts": ["out/a.md"]}),
        _act("task_update", {"id": j, "status": "completed"}),
        _answer("まとめです"),
    )
    monkeypatch.setattr(agent_loop, "get_tool_caller", lambda: caller)
    assert job_runner.run_next_job(AgentRuntime(), NOW) is True
    assert seen[0][1].startswith("Error") and "autonomous" in seen[0][1]
    assert seen[1][1].startswith("Updated") and seen[2][1].startswith("Updated")
    t = db.get_user_task(j)
    assert t["status"] == "completed" and json.loads(t["artifacts"]) == ["out/a.md"]
    runs = [r for r in db.list_agent_runs() if r["source"] == "job"]
    assert len(runs) == 1 and t["last_run_id"] == runs[0]["id"]
    with db._conn() as c:
        assert c.execute("SELECT task_id FROM agent_runs WHERE id=?", (runs[0]["id"],)).fetchone()[0] == j
    n = _notes()
    assert len(n) == 1 and n[0]["message"] == "まとめです" and "out/a.md" in n[0]["detail"]
    assert db.get_user_task(j + 1) is None  # task_create は拒否された


@pytest.fixture
def real_loop(monkeypatch, tmp_path):
    from ancilla_bot.core.cancel import clear_suspend, reset_cancel
    from ancilla_bot.core.execution import get_runtime

    monkeypatch.setenv("ANCILLA_WORKSPACE_DIR", str(tmp_path))
    monkeypatch.setenv("ANCILLA_VERIFY_ANSWER", "false")
    monkeypatch.setattr(agent_loop, "compose_run_system", lambda *a, **k: "sys")
    monkeypatch.setattr(job_runner, "load_active_history", lambda: [])
    monkeypatch.setitem(capability._BUILTIN, "demo_a", ("local_read", "os"))
    reset_cancel()
    clear_suspend()
    yield
    clear_suspend()
    rt = get_runtime()  # 中断した Run が全体の Runtime に残した印を消す
    rt._resume_ids.clear()
    rt.current.state = "ready"


def test_suspended_job_resumes_with_recorded_steps(monkeypatch, real_loop):
    from ancilla_bot.core.cancel import clear_suspend, request_suspend

    j = _job()
    monkeypatch.setitem(registry_mod.TOOL_REGISTRY, "demo_a", lambda **kw: request_suspend() or "調査結果A")
    first = FakeCaller(_act("demo_a"), _answer("到達しない"))
    monkeypatch.setattr(agent_loop, "get_tool_caller", lambda: first)
    rt = AgentRuntime()
    assert job_runner.run_next_job(rt, NOW) is True
    assert db.get_user_task(j)["status"] == "pending" and _notes() == []  # 静かに待ちへ戻る
    assert [r["status"] for r in db.list_agent_runs() if r["source"] == "job"] == ["suspended"]
    clear_suspend()

    second = FakeCaller(
        _act("task_update", {"id": j, "status": "completed"}),
        _answer("続きの報告"),
    )
    monkeypatch.setattr(agent_loop, "get_tool_caller", lambda: second)
    assert job_runner.run_next_job(rt, NOW) is True
    sent = second.seen[0][-1]["content"]
    assert "前の Run の記録" in sent and "action=demo_a" in sent and "調査結果A" in sent
    assert db.get_user_task(j)["status"] == "completed"
    assert [n["message"] for n in _notes()] == ["続きの報告"]
    runs = [r for r in db.list_agent_runs() if r["source"] == "job"]
    assert sorted(r["status"] for r in runs) == ["completed", "suspended"]


def _run(task_id, run_id, status, notes):
    db.create_agent_run(run_id, source="job", user_input="入力")
    db.update_agent_run_status(run_id, status)
    with db._conn() as c:
        c.execute("UPDATE agent_runs SET task_id = ? WHERE id = ?", (task_id, run_id))
    for i, note in enumerate(notes):
        sid = db.create_agent_run_step(run_id, turn_index=i, status="running", action="demo_a")
        db.complete_agent_run_step(sid, "completed", observation=note)


def test_message_carries_steps_of_all_runs_without_nesting():
    j = _job("固有の調べもの")
    _run(j, "r1", "suspended", ["一回目の結果"])
    _run(j, "r2", "suspended", ["二回目の結果"])
    _run(j, "r3", "running", ["落ちた時の結果"])
    msg = job_runner._build_message(db.get_user_task(j))
    assert msg.count("固有の調べもの") == 1 and msg.count(job_runner.JOB_RULES) == 1
    assert "[RESUME_AGENT_RUN]" not in msg
    assert msg.index("一回目の結果") < msg.index("二回目の結果") < msg.index("落ちた時の結果")


def test_message_caps_steps_to_max_turns():
    j = _job()
    n = job_runner.JOB_MAX_TOOL_TURNS
    _run(j, "r1", "suspended", [f"結果{i:03d}" for i in range(n + 3)])
    msg = job_runner._build_message(db.get_user_task(j))
    assert "古い 3 件は省略" in msg and "結果002" not in msg and "結果003" in msg and f"結果{n + 2:03d}" in msg


def test_requeue_cancels_orphaned_runs_only():
    j, other = _job(), _job()
    db.start_job(j)
    _run(j, "orphan", "running", [])
    _run(j, "done", "completed", [])
    _run(other, "other", "running", [])  # in_progress ではない job の Run は触らない
    assert db.requeue_running_jobs() == 1
    assert db.get_agent_run("orphan")["status"] == "cancelled"
    assert db.get_agent_run("orphan")["last_error"] == "Core が止まって中断した"
    assert db.get_agent_run("orphan")["completed_at"]
    assert db.get_agent_run("done")["status"] == "completed" and db.get_agent_run("other")["status"] == "running"


def test_chat_preempts_running_job_and_job_never_runs_twice(monkeypatch, real_loop):
    import threading

    from ancilla_bot.core.cancel import clear_suspend

    j = _job()
    rt = AgentRuntime()
    rt.set_resume_handler(None)
    started, active, peak = threading.Event(), [0], [0]

    class Slow:
        def call(self, messages, images=None):
            active[0] += 1
            peak[0] = max(peak[0], active[0])
            started.set()
            threading.Event().wait(0.3)  # 中断の旗が立つまでの間に居座る
            active[0] -= 1
            return _answer("終わり")

    monkeypatch.setattr(agent_loop, "get_tool_caller", lambda: Slow())
    monkeypatch.setattr("ancilla_bot.core.execution.get_runtime", lambda: rt)
    t = threading.Thread(target=job_runner.run_next_job, args=(rt, NOW))
    t.start()
    assert started.wait(5)
    assert job_runner.run_next_job(rt, NOW) is False  # 実行中は2つ目を取らない
    from ancilla_bot.core.cancel import request_suspend

    request_suspend()
    rt.preempt_for_interactive()  # 会話は待たされず始まる
    assert rt.current_kind() == "interactive"
    t.join(5)
    rt.end()
    clear_suspend()
    assert peak[0] == 1 and db.get_user_task(j)["status"] in ("pending", "waiting_input")


def test_resume_suspended_ignores_background_sources():
    from ancilla_bot.core import daemon

    for src in ("job", "routine", "heartbeat", "event"):
        assert not daemon._resumable({"source": src})
    assert daemon._resumable({"source": "api"}) and not daemon._resumable(None)


def test_notify_title_is_the_first_sentence_of_the_request(monkeypatch):
    seen = {}
    monkeypatch.setattr(job_runner, "append_notification", lambda message, **kw: seen.update(kw))
    job_runner._notify("晴れです。", "info", "d", "明日の東京の天気を調べる。成果: 最高と最低の気温を短く")
    assert seen["title"] == "明日の東京の天気を調べる"
    assert seen["source"] == "job"


def _awaiting_job(monkeypatch, tool, owner="user") -> tuple[int, str]:
    """demo_a の承認待ちで止まった job を作る。"""
    monkeypatch.setattr("ancilla_bot.runtime.persona.tool_requires_approval_by_persona", lambda n: n == "demo_a")
    monkeypatch.setitem(registry_mod.TOOL_REGISTRY, "demo_a", tool)
    monkeypatch.setattr(agent_loop, "get_tool_caller", lambda: FakeCaller(_act("demo_a", {"x": 1})))
    j = db.create_user_task("job", "調べて", "2026-12-20 11:00:00", owner=owner)
    assert job_runner.run_next_job(AgentRuntime(), NOW) is True
    return j, db.latest_task_run(j)["id"]


@pytest.mark.parametrize("owner", ["user", "agent:other"])
def test_approved_job_runs_only_the_tool_and_job_continues(monkeypatch, real_loop, owner):
    from ancilla_bot.core.run_context import has_read_external, run_agent, run_task_id
    from ancilla_bot.runtime import policy

    monkeypatch.setattr(policy, "_AGENT_ALLOWED", policy._AGENT_ALLOWED | {"demo_a"})
    seen = []
    result = "調査結果" + "あ" * 600 + "末尾"
    j, run_id = _awaiting_job(
        monkeypatch, lambda **kw: seen.append((run_source.get(), run_task_id.get(), run_agent.get(), has_read_external())) or result, owner
    )
    t = db.get_user_task(j)
    assert t["status"] == "waiting_input" and "demo_a の承認待ち" in t["progress"] and "報告なし" not in t["progress"]
    assert "demo_a の承認待ち" in _notes()[0]["message"]

    idle = FakeCaller()
    monkeypatch.setattr(agent_loop, "get_tool_caller", lambda: idle)
    out = approval.approve_run(run_id)
    assert "実行しました" in out and idle.seen == []  # 続きの LLM はここでは動かさない
    agent = owner.startswith("agent:")
    assert seen == [("job", j, "other" if agent else "", agent)]
    assert run_task_id.get() is None and run_agent.get() == ""
    t = db.get_user_task(j)
    assert t["status"] == "pending" and "承認待ち" not in t["progress"]
    assert db.get_agent_run(run_id)["status"] == "completed"

    second = FakeCaller(_act("task_update", {"id": j, "status": "completed"}), _answer("続きの報告"))
    monkeypatch.setattr(agent_loop, "get_tool_caller", lambda: second)
    assert job_runner.run_next_job(AgentRuntime(), NOW) is True
    sent = second.seen[0][-1]["content"]
    assert "承認済み" in sent and '"x": 1' in sent and "末尾" in sent
    assert db.get_user_task(j)["status"] == "completed"


def test_approved_tool_failure_requeues_job(monkeypatch, real_loop):
    def boom(**kw):
        raise RuntimeError("壊れた")

    j, run_id = _awaiting_job(monkeypatch, boom)
    out = approval.approve_run(run_id)
    assert "失敗" in out and "壊れた" in out
    assert db.get_user_task(j)["status"] == "pending"
    assert "壊れた" in db.list_task_run_steps(j)[-1]["error"]


def test_approval_for_cancelled_job_does_not_run_tool(monkeypatch, real_loop):
    called = []
    j, run_id = _awaiting_job(monkeypatch, lambda **kw: called.append(1) or "ok")
    db.set_user_task_status([j], "cancelled")
    assert "実行しませんでした" in approval.approve_run(run_id)
    assert called == [] and db.get_user_task(j)["status"] == "cancelled"
    assert db.get_agent_run(run_id)["status"] == "cancelled" and db.get_pending_approval(run_id) is None


def test_agent_job_approval_keeps_the_allow_list(monkeypatch, real_loop):
    called = []
    _j, run_id = _awaiting_job(monkeypatch, lambda **kw: called.append(1) or "ok")
    with db._conn() as c:  # 依頼元が外のエージェントなら、許可の一覧に無いツールは承認しても動かない
        c.execute("UPDATE user_tasks SET owner = 'agent:other'")
    assert "other agents" in approval.approve_run(run_id) and called == []


@pytest.mark.parametrize("ttl,handle,word", [("24", "reject_run", "拒否"), ("-1", "approve_run", "期限切れ")])
def test_rejected_or_expired_job_approval_leaves_note(monkeypatch, real_loop, ttl, handle, word):
    j, run_id = _awaiting_job(monkeypatch, lambda **kw: "ok")
    monkeypatch.setenv("ANCILLA_APPROVAL_TTL_HOURS", ttl)
    getattr(approval, handle)(run_id)
    t = db.get_user_task(j)
    assert t["status"] == "waiting_input" and word in t["progress"] and "承認待ち" not in t["progress"]


def test_reject_before_settle_does_not_report_a_missing_report():
    j = _job()
    db.start_job(j)
    _run(j, "r1", "running", [])
    sid = db.create_agent_run_step("r1", turn_index=0, status="approval_pending", action="demo_a")
    approval.save_pending_approval(run_id="r1", tool_name="demo_a", args={}, turn_index=0, step_id=sid, messages=[])
    approval.reject_run("r1")
    job_runner.settle_job(j, "承認が必要です")
    t = db.get_user_task(j)
    assert t["status"] == "waiting_input" and "拒否" in t["progress"] and "報告なし" not in t["progress"]
    assert _notes() == []
