import asyncio
import json
import sqlite3
import threading
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from loguru import logger

from ancilla_bot import discord_bot, settings
from ancilla_bot.api import server
from ancilla_bot.heartbeat import db, migrations
from ancilla_bot.api import tokens
from ancilla_bot.notifications import attention, store
from ancilla_bot.notifications.store import append_notification, append_report
from ancilla_bot.runtime.approval import approval_request_message
from ancilla_bot.runtime.capability import effect_for
from ancilla_bot.tools.notify_user import notification_digest, notify_user

AT = datetime(2026, 12, 21, 12, 0).astimezone()


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    store.clear_notification_hooks()
    attention._warned_quiet.clear()
    monkeypatch.delenv("ANCILLA_QUIET_HOURS", raising=False)
    monkeypatch.delenv("ANCILLA_NOTIFY_DEDUP_MINUTES", raising=False)
    yield
    store.clear_notification_hooks()


def d(**kw):
    a = dict(source="job", level="info", category="task", title=None, message="m")
    a.update(kw)
    return attention.decide(a.pop("source"), a.pop("level"), a.pop("category"), a.pop("title"), a.pop("message"), **a)


def row(i):
    return next(r for r in store.list_notifications(limit=200) if r["id"] == i)


def pending():
    p = store._pending_path()
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []


def test_settings_registered():
    assert settings.get("ANCILLA_NOTIFY_DEDUP_MINUTES") == 60
    assert settings.get("ANCILLA_QUIET_HOURS") == ""
    assert settings.BY_NAME["ANCILLA_QUIET_HOURS"].live and settings.BY_NAME["ANCILLA_NOTIFY_DEDUP_MINUTES"].live


def test_rule_g_default_now():
    delivery, reason = d(now=AT)
    assert delivery == "now" and reason
    assert d(level="warning", source="system", category="incident", now=AT)[0] == "now"


def test_rule_f_agent_initiated_info_goes_to_digest():
    assert d(source="report", category="report", now=AT)[0] == "digest"
    assert d(source="system", category="system", now=AT)[0] == "digest"
    assert d(source="system", category="system", level="warning", now=AT)[0] == "now"


def test_rule_b_urgent_ignores_quiet_hours(monkeypatch):
    monkeypatch.setenv("ANCILLA_QUIET_HOURS", "00:00-23:59")
    assert d(source="report", category="report", urgent=True, now=AT)[0] == "now"
    assert d(level="critical", now=AT)[0] == "now"
    assert d(level="error", now=AT)[0] == "now"
    assert d(now=AT)[0] == "digest"


def test_rule_c_timers_and_reminders_ignore_quiet_hours(monkeypatch):
    monkeypatch.setenv("ANCILLA_QUIET_HOURS", "00:00-23:59")
    assert d(source="system", category="timer", now=AT)[0] == "now"
    assert d(source="system", category="reminder", now=AT)[0] == "now"


def test_rule_e_quiet_hours_cross_midnight(monkeypatch):
    monkeypatch.setenv("ANCILLA_QUIET_HOURS", "23:00-07:00")
    at = lambda h, m=0: AT.replace(hour=h, minute=m)  # noqa: E731
    assert d(now=at(23, 30))[0] == "digest"
    assert d(now=at(3))[0] == "digest"
    assert d(now=at(6, 59))[0] == "digest"
    assert d(now=at(7))[0] == "now"
    assert d(now=at(22, 59))[0] == "now"
    monkeypatch.setenv("ANCILLA_QUIET_HOURS", "09:00-17:00")
    assert d(now=at(12))[0] == "digest" and d(now=at(18))[0] == "now"


def test_quiet_hours_invalid_is_none_and_logged_once(monkeypatch):
    msgs = []
    sink = logger.add(lambda m: msgs.append(str(m)), level="WARNING")
    try:
        for bad in ("garbage", "25:00-07:00"):
            monkeypatch.setenv("ANCILLA_QUIET_HOURS", bad)
            assert d(now=AT)[0] == "now" and d(now=AT)[0] == "now"
    finally:
        logger.remove(sink)
    assert len([m for m in msgs if "ANCILLA_QUIET_HOURS" in m]) == 2  # 値ごとに1回


def test_rule_a_duplicate_within_window_is_silent(monkeypatch):
    first = append_notification("same", source="job", category="task", title="t")
    again = append_notification("same", source="job", category="task", title="t")
    assert row(first)["delivery"] == "now" and row(again)["delivery"] == "silent"
    assert "重複" in row(again)["reason"]
    assert len(pending()) == 1
    assert row(append_notification("other", source="job", category="task", title="t"))["delivery"] == "now"
    assert row(append_notification("same", source="job", category="task", title="u"))["delivery"] == "now"
    assert row(append_notification("same", source="job", category="other", title="t"))["delivery"] == "now"


def test_dedup_window_expires_and_can_be_disabled(monkeypatch):
    append_notification("same", source="job", category="task")
    with store._conn() as c:
        c.execute("UPDATE notification_events SET created_at=?", ((datetime.now().astimezone() - timedelta(minutes=61)).isoformat(),))
    assert row(append_notification("same", source="job", category="task"))["delivery"] == "now"
    monkeypatch.setenv("ANCILLA_NOTIFY_DEDUP_MINUTES", "0")
    assert row(append_notification("same", source="job", category="task"))["delivery"] == "now"


def test_silent_does_not_extend_dedup_but_digest_counts():
    a = append_report("t", "body")
    assert row(a)["delivery"] == "digest"
    assert row(append_report("t", "body"))["delivery"] == "silent"


def test_rule_d_feedback_less_then_more():
    first = append_notification("a", source="job", category="task")
    assert row(append_notification("b", source="job", category="task"))["delivery"] == "now"
    assert store.set_feedback(first, "less")
    assert row(first)["feedback"] == "less"
    n = append_notification("c", source="job", category="task")
    assert row(n)["delivery"] == "digest" and "減らす" in row(n)["reason"]
    assert row(append_notification("c", source="job", category="other"))["delivery"] == "now"
    assert d(level="critical", now=AT)[0] == "now"  # 急ぎは減らしても届く
    assert store.set_feedback(n, "more")
    assert row(first)["feedback"] is None and row(n)["feedback"] == "more"
    assert row(append_notification("d", source="job", category="task"))["delivery"] == "now"


def test_feedback_older_than_90_days_is_ignored():
    i = append_notification("a", source="job", category="task")
    store.set_feedback(i, "less")
    with store._conn() as c:
        c.execute("UPDATE notification_events SET created_at=?", ((datetime.now().astimezone() - timedelta(days=91)).isoformat(),))
    assert row(append_notification("b", source="job", category="task"))["delivery"] == "now"


def test_set_feedback_unknown_id_and_bad_value():
    assert store.set_feedback(999, "less") is False
    with pytest.raises(ValueError):
        store.set_feedback(1, "x")


def test_reason_default_and_override_and_pending_and_hooks():
    seen = []
    store.subscribe_notifications(seen.append)
    now_id = append_notification("go", source="job", category="task", reason="仕事Aの結果")
    dig_id = append_report("t", "later", urgent=False, )
    sil_id = append_notification("go", source="job", category="task")
    assert [e["delivery"] for e in seen] == ["now", "digest", "silent"]
    assert seen[0]["reason"] == "仕事Aの結果" and seen[1]["reason"] and seen[2]["reason"]
    assert row(now_id)["reason"] == "仕事Aの結果"
    assert row(dig_id)["delivery"] == "digest" and row(sil_id)["delivery"] == "silent"
    p = pending()
    assert [r["id"] for r in p] == [now_id] and p[0]["reason"] == "仕事Aの結果"


def test_override_reason_never_changes_delivery():
    i = append_notification("x", source="report", category="report", reason="急ぎっぽい")
    assert row(i)["delivery"] == "digest" and row(i)["reason"] == "急ぎっぽい"
    assert pending() == []


def test_notify_user_urgent_passthrough():
    assert notify_user("x", intent="inform", source="report") == "OK"
    assert notify_user("y", intent="inform", source="report", urgent=True) == "OK"
    rows = store.list_notifications(limit=5)
    assert [r["delivery"] for r in rows] == ["now", "digest"]


# --- migration v8 ---

OLD = """CREATE TABLE notification_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL, source TEXT NOT NULL,
    category TEXT NOT NULL, level TEXT NOT NULL, title TEXT, message TEXT NOT NULL, detail TEXT)"""


def _cols(conn):
    return {r[1] for r in conn.execute("PRAGMA table_info(notification_events)")}


def test_migration_v8_adds_columns_to_old_table():
    c = sqlite3.connect(":memory:")
    c.execute(OLD)
    c.execute("INSERT INTO notification_events (created_at, source, category, level, message) VALUES ('t','s','c','info','m')")
    migrations._v8_notification_attention(c)
    assert {"delivery", "reason", "digested_at", "feedback"} <= _cols(c)
    assert c.execute("SELECT delivery FROM notification_events").fetchone() == ("now",)
    migrations._v8_notification_attention(c)  # 2回目も壊れない


def test_migration_v8_creates_missing_table():
    c = sqlite3.connect(":memory:")
    migrations._v8_notification_attention(c)
    assert _cols(c) == {"id", "created_at", "source", "category", "level", "title", "message", "detail",
                        "delivery", "reason", "digested_at", "feedback"}


def test_migration_v8_runs_in_ensure_schema_on_old_db():
    with db._conn() as c:
        c.execute(OLD)
    db.ensure_schema()
    with db._conn() as c:
        assert "delivery" in _cols(c)
        assert c.execute("PRAGMA user_version").fetchone()[0] == migrations.BASELINE + len(migrations.MIGRATIONS)


# --- digest tool ---

def test_digest_tool_returns_and_marks():
    assert effect_for("notification_digest") == "local_read"
    assert "ありません" in notification_digest()
    append_report("週報", "first")
    append_notification("now one", source="job", category="task")
    append_report("日報", "second")
    out = notification_digest()
    assert "first" in out and "second" in out and "now one" not in out
    assert out.index("first") < out.index("second") and "理由" in out and "週報" in out
    assert "ありません" in notification_digest()  # 読んだ印が付いた
    with store._conn() as c:
        assert c.execute("SELECT COUNT(*) FROM notification_events WHERE digested_at IS NOT NULL").fetchone()[0] == 2


def test_digest_capped_at_50():
    for i in range(53):
        append_report("t", f"m{i}")
    assert len(notification_digest().splitlines()) == 50
    assert len(notification_digest().splitlines()) == 3


def test_morning_brief_mentions_digest():
    from ancilla_bot.autonomy.routines import TEMPLATES

    assert "notification_digest" in TEMPLATES["morning-brief"]["prompt"]


# --- Discord / Slack ---

def test_with_reason_respects_cap():
    out = attention.with_reason("x" * 100, "理由です", 50)
    assert len(out) <= 50 and out.endswith("\n理由: 理由です")
    assert attention.with_reason("hi", None, 50) == "hi"


def _interaction(user_id: int):
    return SimpleNamespace(
        user=SimpleNamespace(id=user_id),
        response=SimpleNamespace(send_message=AsyncMock(), edit_message=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock()),
    )


def _run_discord_notify(monkeypatch, recs):
    sent = []

    class Dest:
        async def send(self, msg, view=None):
            sent.append((msg, view))
            return SimpleNamespace()

    async def fake_sleep(_):
        if not hasattr(fake_sleep, "n"):
            fake_sleep.n = 0
        fake_sleep.n += 1
        if fake_sleep.n > 1:
            raise asyncio.CancelledError

    monkeypatch.setenv("DISCORD_NOTIFY_CHANNEL_ID", "5")
    monkeypatch.setenv("DISCORD_OWNER_ID", "1")
    monkeypatch.setattr(discord_bot, "take_pending_jsonl_lines", lambda _p: [json.dumps(r) for r in recs])
    monkeypatch.setattr(discord_bot.asyncio, "sleep", fake_sleep)
    client = SimpleNamespace(fetch_channel=AsyncMock(return_value=Dest()))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(discord_bot._notify_loop(client))
    return sent


def test_discord_push_has_reason_and_feedback_button(monkeypatch):
    sent = _run_discord_notify(monkeypatch, [{"id": 7, "message": "done", "source": "job", "reason": "仕事の結果のため"}])
    msg, view = sent[0]
    assert msg.endswith("\n理由: 仕事の結果のため")
    assert [b.label for b in view.children] == ["この種類は減らす"]
    assert view.notification_id == 7


def test_discord_approval_message_has_no_feedback_button(monkeypatch):
    text = approval_request_message("abc123", "shell_run", {"cmd": "ls"})
    sent = _run_discord_notify(monkeypatch, [{"id": 8, "message": text, "source": "system", "reason": "r"}])
    msg, view = sent[0]
    assert "理由: r" in msg
    assert [b.label for b in view.children] == ["承認", "却下"]


def test_feedback_button_owner_only(monkeypatch):
    calls = MagicMock(return_value="ok")
    monkeypatch.setattr(discord_bot, "request_core_feedback", calls)

    async def run():
        view = discord_bot.FeedbackView(7, "1")
        bad = _interaction(2)
        await view.children[0].callback(bad)
        calls.assert_not_called()
        bad.response.send_message.assert_awaited_once_with("この操作はできません", ephemeral=True)
        good = _interaction(1)
        await view.children[0].callback(good)
        calls.assert_called_once_with(7, "less")
        assert all(b.disabled for b in view.children)
        good.followup.send.assert_awaited_once_with("ok")

    asyncio.run(run())


def test_slack_push_has_reason(monkeypatch):
    from ancilla_bot import slack_bot

    out = attention.with_reason("[システム] hi", "理由X", slack_bot.NOTIFY_MAX_MESSAGE_CHARS)
    assert out.endswith("理由: 理由X")


# --- API ---

@pytest.fixture
def api():
    srv = server.make_server("127.0.0.1", 0, lambda m, i, **kw: f"echo:{m}")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def H(t):
    return {"Authorization": f"Bearer {t}"}


def test_feedback_api(api):
    op, rd = tokens.create_api_token("op", "operate"), tokens.create_api_token("rd", "read")
    nid = append_notification("a", source="job", category="task")
    url = f"{api}/api/v1/notifications/{nid}/feedback"
    assert httpx.post(url, json={"value": "less"}).status_code == 401
    assert httpx.post(url, json={"value": "less"}, headers=H(rd)).status_code == 403
    assert httpx.post(url, json={"value": "bad"}, headers=H(op)).status_code == 400
    assert httpx.post(url, json={}, headers=H(op)).status_code == 400
    assert httpx.post(f"{api}/api/v1/notifications/999/feedback", json={"value": "less"}, headers=H(op)).status_code == 404
    assert httpx.post(url, json={"value": "less"}, headers=H(op)).status_code == 200
    assert row(nid)["feedback"] == "less"
    assert row(append_notification("b", source="job", category="task"))["delivery"] == "digest"
    assert httpx.post(url, json={"value": "more"}, headers=H(op)).status_code == 200
    assert row(nid)["feedback"] == "more"
    with db._conn() as c:
        logs = [r[0] for r in c.execute("SELECT args_summary FROM audit_log WHERE tool_name='notifications'")]
    assert logs == [f"feedback id={nid} value=less", f"feedback id={nid} value=more"]


def test_feedback_legacy_path_needs_local_token(api):  # Discord のボタンが使う従来パス
    from ancilla_bot.api import tokens

    nid = append_notification("a", source="job", category="task")
    url = f"{api}/notifications/{nid}/feedback"
    assert httpx.post(url, json={"value": "less"}).status_code == 401
    h = {"Authorization": f"Bearer {tokens.read_local_token()}"}
    assert httpx.post(url, json={"value": "less"}, headers=h).status_code == 200
    assert row(nid)["feedback"] == "less"
