import pytest

from ancilla_bot.heartbeat import db


def test_main_thread_exists():
    t = db.get_thread(1)
    assert t["kind"] == "main" and t["title"] == "メイン"
    assert db.get_thread(999) is None


def test_create_strips_and_lists_main_first_then_recent():
    a = db.create_thread("  A  ")
    b = db.create_thread("B")
    assert a["title"] == "A" and a["kind"] == "topic"
    assert [t["id"] for t in db.list_threads()] == [1, b["id"], a["id"]]  # 同時刻は id 新しい順
    with db._conn() as c:
        c.execute("UPDATE threads SET updated_at = '2000-01-01 00:00:00' WHERE id = ?", (b["id"],))
    assert [t["id"] for t in db.list_threads()] == [1, a["id"], b["id"]]


def test_touch_updates_updated_at():
    a = db.create_thread("A")
    with db._conn() as c:
        c.execute("UPDATE threads SET updated_at = '2000-01-01 00:00:00' WHERE id = ?", (a["id"],))
    db.touch_thread(a["id"])
    assert db.get_thread(a["id"])["updated_at"] > "2000-01-01 00:00:00"


@pytest.mark.parametrize("title", ["", "   "])
def test_empty_title_rejected(title):
    with pytest.raises(ValueError):
        db.create_thread(title)
