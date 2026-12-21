import os
from datetime import datetime, timedelta

from ancilla_bot.autonomy import idle, routines
from ancilla_bot.heartbeat import db
from ancilla_bot.notifications.store import list_notifications

DAILY = {"kind": "daily", "time": "08:00"}


def _goal(content: str, days: int) -> None:
    exp = (datetime.now() + timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    db.ensure_schema()
    with db._conn() as c:
        c.execute(
            "INSERT INTO memories (kind, subject, content, status, lifecycle, expires_at, source_type, created_at, updated_at) "
            "VALUES ('goal', 'short', ?, 'user', 'active', ?, 'user', ?, ?)",
            (content, exp, exp, exp),
        )


def test_empty_has_no_sections(tmp_path, monkeypatch):
    monkeypatch.setenv("ANCILLA_WORKSPACE_DIR", str(tmp_path))
    msg = idle._build_idle_reflection_message(5)
    assert "Nothing is open right now" in msg
    assert "Routines needing attention" not in msg and "Topic threads" not in msg


def test_sections_and_order():
    r = routines.create_routine("朝の要約", "p", DAILY)
    routines.record_run(r["id"], ran_at=datetime.now(), status="failed")
    routines.create_routine("下書きルーチン", "p", DAILY, draft=True)
    db.create_thread("旅行の計画")
    _goal("論文を出す", 3)
    _goal("昔の目標", -2)
    _goal("まだ先", 60)
    msg = idle._build_idle_reflection_message(5)
    assert "last run failed" in msg and "朝の要約" in msg
    assert "下書きルーチン" in msg and "approval" in msg
    assert "旅行の計画" in msg
    assert "論文を出す" in msg and "due in 3 days" in msg
    assert "overdue by 2 days" in msg and "まだ先" not in msg
    assert msg.index("YOUR COMMITMENTS") < msg.index("Step 1") < msg.index("Step 2")
    assert msg.index("Step 1") < msg.index("explore freely")


def _fake_run(run_id, steps):
    db.create_agent_run(run_id, source="idle_reflection", user_input="x")
    for i, (action, args, status) in enumerate(steps):
        sid = db.create_agent_run_step(run_id, turn_index=i, status="running", action=action, action_input=args)
        db.complete_agent_run_step(sid, status)


def test_activity_record_from_steps_only():
    _fake_run("r1", [("web_search", {"query": "x" * 200}, "completed"), ("notify_user", {"message": "hi"}, "failed")])
    idle._record_activity(set())
    (n,) = [x for x in list_notifications() if x["category"] == "activity"]
    assert n["title"] == "空き時間にしたこと" and n["delivery"] == "digest"
    lines = n["message"].splitlines()
    assert lines[0].startswith("web_search: ") and len(lines[0]) <= 12 + 80
    assert lines[1].startswith("✗ notify_user")


def test_activity_record_capped():
    _fake_run("r2", [("t", {"i": i}, "completed") for i in range(20)])
    msg = idle._build_activity_record(["r2"])
    assert len(msg.splitlines()) == 16 and msg.endswith("ほか 5 件")


def test_no_tool_calls_no_record():
    _fake_run("r3", [])
    idle._record_activity(set())
    assert not [x for x in list_notifications() if x["category"] == "activity"]


def _ws(tmp_path, monkeypatch):
    monkeypatch.setenv("ANCILLA_WORKSPACE_DIR", str(tmp_path))
    monkeypatch.setattr(idle.STATE, "last_idle_reflection_time", 1000.0)
    return tmp_path


def _touch(p, mtime):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("x")
    os.utime(p, (mtime, mtime))


def test_new_files_listed_only_when_newer_and_not_skipped(tmp_path, monkeypatch):
    ws = _ws(tmp_path, monkeypatch)
    _touch(ws / "new.md", 2000)
    _touch(ws / "old.md", 500)
    _touch(ws / "docs" / "deep.md", 3000)
    for d in (".trash", "sandbox", "pages", "skills", ".git"):
        _touch(ws / d / "skip.md", 2000)
    lines = idle._new_file_lines()
    assert sorted(x.strip() for x in lines) == ["docs/deep.md", "new.md"]
    msg = idle._build_idle_reflection_message(5)
    assert "New files in the workspace since the last idle reflection" in msg and "new.md" in msg


def test_new_files_cap_and_first_run_baseline(tmp_path, monkeypatch):
    ws = _ws(tmp_path, monkeypatch)
    for i in range(13):
        _touch(ws / f"f{i}.md", 2000)
    block = idle._cap(idle._new_file_lines())
    assert block.count(".md") == 10 and "(+3 more)" in block
    # 初回: 前回がなければ起動時刻が基準。それより古いものは並ばない
    monkeypatch.setattr(idle.STATE, "last_idle_reflection_time", 0.0)
    monkeypatch.setattr(idle, "_STARTED", 5000.0)
    assert idle._new_file_lines() == []
    _touch(ws / "after_start.md", 6000)
    assert [x.strip() for x in idle._new_file_lines()] == ["after_start.md"]


def test_new_files_scan_is_bounded(tmp_path, monkeypatch):
    ws = _ws(tmp_path, monkeypatch)
    monkeypatch.setattr(idle, "_SCAN_LIMIT", 5)
    for i in range(20):
        _touch(ws / f"f{i}.md", 2000)
    assert len(idle._new_file_lines()) == 5
