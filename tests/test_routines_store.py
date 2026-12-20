from datetime import datetime

import pytest

from ancilla_bot.autonomy import routines
from ancilla_bot.core.run_context import run_source
from ancilla_bot.heartbeat import db, migrations

DAILY = {"kind": "daily", "time": "08:00"}
T0 = datetime(2026, 12, 19, 7, 0)


def test_v1_db_upgrades_to_v2(monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(migrations, "MIGRATIONS", [])  # v1（BASELINE）のまま止める
        db.ensure_schema()
    db.ensure_schema()
    with db._conn() as c:
        assert c.execute("PRAGMA user_version").fetchone()[0] == migrations.BASELINE + len(migrations.MIGRATIONS)
        assert c.execute("SELECT COUNT(*) FROM routines").fetchone()[0] == 0


def test_create_list_get_delete():
    r = routines.create_routine("  朝  ", " 要約して ", DAILY, now=T0)
    assert r["title"] == "朝" and r["prompt"] == "要約して"
    assert r["schedule"] == DAILY and r["enabled"] is True
    assert r["next_run_at"] == "2026-12-19 08:00:00"
    assert r["owner"] == "user" and r["source"] == "user"
    assert [x["id"] for x in routines.list_routines()] == [r["id"]]
    assert routines.list_routines()[0]["schedule_text"] == "毎日 08:00"
    assert routines.get_routine(r["id"])["title"] == "朝"
    assert routines.delete_routine(r["id"]) is True
    assert routines.delete_routine(r["id"]) is False
    assert routines.get_routine(r["id"]) is None


@pytest.mark.parametrize(
    "args",
    [
        ("", "p", DAILY),
        ("  ", "p", DAILY),
        ("t" * 101, "p", DAILY),
        ("t", "", DAILY),
        ("t", "p" * 4001, DAILY),
        ("t", "p", {"kind": "daily", "time": "99:00"}),
    ],
)
def test_validation_errors(args):
    with pytest.raises(ValueError):
        routines.create_routine(*args, now=T0)
    assert routines.list_routines() == []


def test_bad_owner_and_source():
    with pytest.raises(ValueError):
        routines.create_routine("t", "p", DAILY, owner="root")
    with pytest.raises(ValueError):
        routines.create_routine("t", "p", DAILY, source="x")


def test_due_routines():
    a = routines.create_routine("a", "p", DAILY, now=T0)  # 08:00
    b = routines.create_routine("b", "p", {"kind": "daily", "time": "07:30"}, now=T0)
    c = routines.create_routine("c", "p", DAILY, now=T0)
    routines.set_enabled(c["id"], False)
    assert routines.due_routines(datetime(2026, 12, 19, 7, 29)) == []
    assert [r["id"] for r in routines.due_routines(datetime(2026, 12, 19, 8, 0))] == [b["id"], a["id"]]


def test_record_run_collapses_long_gap():
    r = routines.create_routine("a", "p", DAILY, now=T0)
    ran = datetime(2026, 12, 22, 10, 0)  # 3日分取りこぼし
    out = routines.record_run(r["id"], ran_at=ran, status="ok")
    assert out["last_run_at"] == "2026-12-22 10:00:00" and out["last_status"] == "ok"
    assert out["next_run_at"] == "2026-12-23 08:00:00"
    assert routines.due_routines(ran) == []
    assert routines.record_run(999, ran_at=ran, status="ok") is None


def test_set_enabled_recomputes():
    r = routines.create_routine("a", "p", DAILY, now=T0)
    routines.set_enabled(r["id"], False)
    out = routines.set_enabled(r["id"], True, now=datetime(2026, 12, 25, 9, 0))
    assert out["enabled"] is True and out["next_run_at"] == "2026-12-26 08:00:00"
    assert routines.set_enabled(999, True) is None


def test_autonomous_forces_agent_owner():
    token = run_source.set("heartbeat")
    try:
        r = routines.create_routine("a", "p", DAILY, owner="user", now=T0)
    finally:
        run_source.reset(token)
    assert r["owner"] == "agent"


def test_autonomous_routine_cap():
    tok = run_source.set("idle_reflection")
    try:
        made = [routines.create_routine(f"r{i}", "p", DAILY, now=T0) for i in range(routines.MAX_AGENT_ROUTINES)]
        with pytest.raises(ValueError, match="件まで"):
            routines.create_routine("over", "p", DAILY, now=T0)
        routines.set_enabled(made[0]["id"], False)  # 無効なものは数えない
        routines.create_routine("again", "p", DAILY, now=T0)
    finally:
        run_source.reset(tok)
    # 会話（ユーザー）からは上限なし
    routines.create_routine("user's", "p", DAILY, now=T0)
