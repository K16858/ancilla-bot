import sqlite3
from types import SimpleNamespace

import pytest

from ancilla_bot.heartbeat import db, migrations


LATEST = migrations.BASELINE + len(migrations.MIGRATIONS)


def _version() -> int:
    with db._conn() as c:
        return c.execute("PRAGMA user_version").fetchone()[0]


def _tables() -> set[str]:
    with db._conn() as c:
        return {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def test_fresh_db_is_baseline():
    db.ensure_schema()
    assert _version() == LATEST


def test_first_start_race_does_not_roll_the_version_back(monkeypatch):
    """版が無いと読んだ直後に、別のスレッドが最後まで適用しても、版を 1 に戻さない（戻すと以後ずっと失敗する）。"""
    with monkeypatch.context() as m:
        m.setattr(migrations, "MIGRATIONS", [])
        db.ensure_schema()
    with db._conn() as c:
        c.execute("PRAGMA user_version = 0")
        path = c.execute("PRAGMA database_list").fetchone()[2]

    class Raced(sqlite3.Connection):
        done = False

        def execute(self, sql, *args):
            got = super().execute(sql, *args)
            if sql == "PRAGMA user_version" and not self.done:
                self.done = True
                row = got.fetchone()
                db.ensure_schema()  # 先を越される
                return SimpleNamespace(fetchone=lambda: row)
            return got

    conn = sqlite3.connect(path, factory=Raced)
    try:
        assert migrations.apply(conn) == LATEST
    finally:
        conn.close()
    assert _version() == LATEST


def test_legacy_db_is_marked_baseline_with_data_intact(monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(migrations, "MIGRATIONS", [])  # 版管理より前の DB は baseline のスキーマ
        db.ensure_schema()
    with db._conn() as c:
        c.execute("INSERT INTO user_tasks (scheduled_at, content, created_at) VALUES ('2026-01-01', 'keep', '2026-01-01')")
        c.execute("PRAGMA user_version = 0")
    db.ensure_schema()
    assert _version() == LATEST
    with db._conn() as c:
        assert c.execute("SELECT content FROM user_tasks").fetchall() == [("keep",)]


def test_ensure_schema_twice_is_stable():
    db.ensure_schema()
    with db._conn() as c:
        c.execute("INSERT INTO user_tasks (scheduled_at, content, created_at) VALUES ('2026-01-01', 'x', '2026-01-01')")
    db.ensure_schema()
    assert _version() == LATEST
    with db._conn() as c:
        assert c.execute("SELECT COUNT(*) FROM user_tasks").fetchone()[0] == 1


def test_migrations_run_once_each(monkeypatch):
    calls: list[int] = []

    def m2(c):
        calls.append(2)
        c.execute("CREATE TABLE m2_t (id INTEGER)")

    def m3(c):
        calls.append(3)
        c.execute("ALTER TABLE m2_t ADD COLUMN extra TEXT")

    monkeypatch.setattr(migrations, "MIGRATIONS", [m2, m3])
    db.ensure_schema()
    db.ensure_schema()
    assert _version() == 3
    assert calls == [2, 3]
    assert "m2_t" in _tables()


def test_failing_migration_stops_at_last_good_version(monkeypatch):
    def m2(c):
        c.execute("CREATE TABLE m2_t (id INTEGER)")

    def m3(c):
        c.execute("CREATE TABLE m3_t (id INTEGER)")
        raise ValueError("boom")

    monkeypatch.setattr(migrations, "MIGRATIONS", [m2, m3])
    with pytest.raises(ValueError):
        db.ensure_schema()
    assert _version() == 2
    assert "m2_t" in _tables()
    assert "m3_t" not in _tables()  # 失敗した migration の途中の変更は巻き戻る


def test_newer_db_raises():
    db.ensure_schema()
    with db._conn() as c:
        c.execute("PRAGMA user_version = 99")
    with pytest.raises(RuntimeError):
        db.ensure_schema()


def _task_cols() -> set[str]:
    with db._conn() as c:
        return {r[1] for r in c.execute("PRAGMA table_info(user_tasks)")}


def test_v3_columns_on_fresh_db():
    db.ensure_schema()
    assert {"kind", "status", "notified_at", "progress", "artifacts", "last_run_id"} <= _task_cols()
    with db._conn() as c:
        assert "task_id" in {r[1] for r in c.execute("PRAGMA table_info(agent_runs)")}


def test_v3_backfills_v2_db_and_is_idempotent(monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(migrations, "MIGRATIONS", migrations.MIGRATIONS[:1])  # v2 まで
        db.ensure_schema()
    assert _version() == 2 and "kind" not in _task_cols()
    with db._conn() as c:
        c.execute("INSERT INTO user_tasks (scheduled_at, content, completed, created_at) VALUES ('2026-01-01', 'open', 0, 'x')")
        c.execute("INSERT INTO user_tasks (scheduled_at, content, completed, created_at) VALUES ('2026-01-01', 'done', 1, 'x')")
    db.ensure_schema()
    db.ensure_schema()
    assert _version() == LATEST
    with db._conn() as c:
        rows = c.execute("SELECT content, kind, status, artifacts FROM user_tasks ORDER BY id").fetchall()
    assert rows == [("open", "todo", "pending", "[]"), ("done", "todo", "completed", "[]")]


def test_job_is_not_due_and_status_keeps_completed_in_step():
    from datetime import datetime

    db.ensure_schema()
    with db._conn() as c:
        c.execute("INSERT INTO user_tasks (scheduled_at, content, kind, created_at) VALUES ('2000-01-01 00:00:00', 'j', 'job', 'x')")
        c.execute("INSERT INTO user_tasks (scheduled_at, content, created_at) VALUES ('2000-01-01 00:00:00', 't', 'x')")
    assert [r["content"] for r in db.get_due_tasks(at=datetime(2030, 1, 1))] == ["t"]
    db.set_user_task_status([1, 2], "failed")
    with db._conn() as c:
        assert c.execute("SELECT status, completed FROM user_tasks").fetchall() == [("failed", 1)] * 2
    db.set_user_task_status([1], "waiting_input")
    with db._conn() as c:
        assert c.execute("SELECT status, completed FROM user_tasks WHERE id=1").fetchone() == ("waiting_input", 0)
    with pytest.raises(ValueError):
        db.set_user_task_status([1], "bogus")


def test_v4_main_thread_on_fresh_db():
    db.ensure_schema()
    with db._conn() as c:
        assert c.execute("SELECT id, kind, title FROM threads").fetchall() == [(1, "main", "メイン")]


def test_v4_upgrades_v3_db_keeping_data(monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(migrations, "MIGRATIONS", migrations.MIGRATIONS[:2])  # v3 まで
        db.ensure_schema()
    assert _version() == 3 and "threads" not in _tables()
    with db._conn() as c:
        c.execute("INSERT INTO user_tasks (scheduled_at, content, created_at) VALUES ('2026-01-01', 'keep', 'x')")
    db.ensure_schema()
    db.ensure_schema()
    assert _version() == LATEST
    with db._conn() as c:
        assert c.execute("SELECT id, kind FROM threads").fetchall() == [(1, "main")]
        assert c.execute("SELECT content FROM user_tasks").fetchall() == [("keep",)]


def test_channel_threads_migration_on_existing_db(monkeypatch):
    with monkeypatch.context() as m:
        cut = migrations.MIGRATIONS.index(migrations._v14_channel_threads)
        m.setattr(migrations, "MIGRATIONS", migrations.MIGRATIONS[:cut])  # v14 の前の版の DB
        db.ensure_schema()
    assert "channel_threads" not in _tables()
    keep = db.create_thread("既存")
    db.ensure_schema()
    assert _version() == LATEST and "channel_threads" in _tables()
    t, created = db.thread_for_external("discord", "9", "新")
    assert created and t["id"] != keep["id"]
    assert db.thread_for_external("discord", "9", "別")[0]["id"] == t["id"]


def test_v15_updates_only_untouched_morning_brief_prompts(monkeypatch):
    from ancilla_bot.autonomy import routines

    with monkeypatch.context() as m:
        cut = migrations.MIGRATIONS.index(migrations._v15_morning_brief_prompt)
        m.setattr(migrations, "MIGRATIONS", migrations.MIGRATIONS[:cut])  # v15 の前の版の DB
        db.ensure_schema()
        sched = {"kind": "daily", "time": "08:00"}
        old1 = routines.create_routine("朝のまとめ", migrations._MORNING_BRIEF_V1, sched, source="template")
        old2 = routines.create_routine("朝のまとめ", migrations._MORNING_BRIEF_V2, sched, source="template")
        mine = routines.create_routine("朝のまとめ", migrations._MORNING_BRIEF_V1 + "天気も入れる。", sched)
    db.ensure_schema()
    assert _version() == LATEST
    new = routines.TEMPLATES["morning-brief"]["prompt"]
    with db._conn() as c:
        got = {r[0]: r[1] for r in c.execute("SELECT id, prompt FROM routines")}
    assert got[old1["id"]] == new and got[old2["id"]] == new
    assert got[mine["id"]].endswith("天気も入れる。")  # 利用者が直した文はそのまま
