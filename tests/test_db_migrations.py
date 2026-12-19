import sqlite3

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


def test_legacy_db_is_marked_baseline_with_data_intact():
    db.ensure_schema()
    with db._conn() as c:
        c.execute("INSERT INTO user_tasks (scheduled_at, content, created_at) VALUES ('2026-01-01', 'keep', '2026-01-01')")
        c.execute("DROP TABLE routines")  # 版管理より前の DB には存在しない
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
