"""高速ハートビートの 1 イテレーションを通す特性テスト（現状の挙動を固定する）。"""

import pytest

from ancilla_bot.autonomy import heartbeat as hb
from ancilla_bot.core.agent_loop import SUSPENDED_REPLY
from ancilla_bot.core.cancel import is_cancelled, request_cancel, reset_cancel
from ancilla_bot.core.execution import AgentRuntime
from ancilla_bot.core.state import STATE
from ancilla_bot.heartbeat import db
from ancilla_bot.heartbeat import retry as heartbeat_retry
from ancilla_bot.notifications.store import list_notifications

PARSE_FAIL = "応答の解析に失敗しました。もう一度試してください。"
PAST = "2020-01-01 00:00:00"


class OneShotStop:
    """is_set() は最初だけ False。wait() は待たずに終了状態にする。"""

    def __init__(self):
        self.checks = 0
        self.done = False

    def is_set(self):
        self.checks += 1
        return self.done or self.checks > 1

    def wait(self, timeout=None):
        self.done = True
        return True


class FakeAgent:
    def __init__(self, response="了解しました。通知しました。"):
        self.response = response
        self.calls: list[dict] = []

    def __call__(self, pseudo, history, **kw):
        self.calls.append({"pseudo": pseudo, "history": history, **kw})
        return self.response, None


@pytest.fixture(autouse=True)
def _hb_env(monkeypatch):
    db.ensure_schema()
    reset_cancel()
    heartbeat_retry._fails.clear()
    heartbeat_retry._retry_at.clear()
    monkeypatch.setattr(STATE, "last_heartbeat_date", None)
    monkeypatch.setattr(STATE, "shared_history", [])
    monkeypatch.setattr(hb, "collect_context_snapshot", lambda *_: {})
    yield
    heartbeat_retry._fails.clear()
    heartbeat_retry._retry_at.clear()


def _add_reminder(content, kind="user_reminder", task_key=""):
    with db._conn() as c:
        cur = c.execute(
            "INSERT INTO reminders (scheduled_at, content, completed, owner, source, kind, task_key, created_at) "
            "VALUES (?, ?, 0, 'user', 'user', ?, ?, ?)",
            (PAST, content, kind, task_key, PAST),
        )
        return cur.lastrowid


def _completed(rid):
    with db._conn() as c:
        return c.execute("SELECT completed FROM reminders WHERE id = ?", (rid,)).fetchone()[0]


def _iterate(monkeypatch, agent, runtime=None):
    monkeypatch.setattr(hb, "run_agent_loop_with_tools", agent)
    hb.fast_heartbeat_loop(runtime or AgentRuntime(), OneShotStop())


def test_due_reminder_success_completes_and_notifies(monkeypatch):
    rid = _add_reminder("牛乳を買う")
    agent = FakeAgent("牛乳の時間です。")
    _iterate(monkeypatch, agent)

    assert len(agent.calls) == 1
    call = agent.calls[0]
    assert call["source"] == "heartbeat"
    assert f"リマインダーID #{rid}: 牛乳を買う" in call["pseudo"]
    assert call["pseudo"].startswith("[SYSTEM_EVENT]")
    assert _completed(rid) == 1
    notes = list_notifications()
    assert len(notes) == 1
    n = notes[0]
    assert (n["message"], n["source"], n["level"], n["category"]) == ("牛乳の時間です。", "system", "info", "reminder")
    assert n["detail"] == "tasks=0, reminders=1"


def test_failed_reply_not_completed_then_poisoned_after_max_fails(monkeypatch):
    rid = _add_reminder("失敗するやつ")
    agent = FakeAgent(PARSE_FAIL)
    key = f"reminders:{rid}"

    for i in range(heartbeat_retry.MAX_FAILS - 1):
        _iterate(monkeypatch, agent)
        assert _completed(rid) == 0
        assert heartbeat_retry._fails[key] == i + 1
        assert key in heartbeat_retry._retry_at
        assert list_notifications() == []
        heartbeat_retry._retry_at.clear()  # バックオフを飛ばす

    _iterate(monkeypatch, agent)

    assert len(agent.calls) == heartbeat_retry.MAX_FAILS
    assert _completed(rid) == 1
    assert key not in heartbeat_retry._fails and key not in heartbeat_retry._retry_at
    notes = list_notifications()
    assert len(notes) == 1
    assert notes[0]["level"] == "warning"
    assert notes[0]["message"] == f"ハートビートが繰り返し失敗したため、もう試しません: [{rid}]"
    assert notes[0]["detail"] == PARSE_FAIL


def test_failed_reply_is_backed_off_within_interval(monkeypatch):
    rid = _add_reminder("バックオフ")
    agent = FakeAgent(PARSE_FAIL)
    _iterate(monkeypatch, agent)
    _iterate(monkeypatch, agent)  # _retry_at を消さない: actionable で除外される

    assert len(agent.calls) == 1
    assert _completed(rid) == 0


@pytest.mark.parametrize("reply", [SUSPENDED_REPLY, "処理をキャンセルしました。"])
def test_interrupted_reply_changes_nothing(monkeypatch, reply):
    rid = _add_reminder("中断される")
    agent = FakeAgent(reply)
    _iterate(monkeypatch, agent)

    assert len(agent.calls) == 1
    assert _completed(rid) == 0
    assert heartbeat_retry._fails == {} and heartbeat_retry._retry_at == {}
    assert list_notifications() == []


def test_agent_wakeup_uses_own_message_and_completes(monkeypatch):
    rid = _add_reminder("調査を再開", kind="agent_wakeup")
    agent = FakeAgent("再開して完了しました。")
    _iterate(monkeypatch, agent)

    assert len(agent.calls) == 1
    pseudo = agent.calls[0]["pseudo"]
    assert pseudo.startswith("[SYSTEM_EVENT: AGENT_WAKEUP]")
    assert f"wakeup #{rid}: 調査を再開" in pseudo
    assert "リマインダーID" not in pseudo
    assert agent.calls[0]["source"] == "heartbeat"
    assert _completed(rid) == 1
    assert list_notifications() == []  # wakeup 成功では通知しない


def test_nothing_due_does_not_call_agent(monkeypatch):
    agent = FakeAgent()
    _iterate(monkeypatch, agent)

    assert agent.calls == []
    assert list_notifications() == []


def test_busy_runtime_skips_and_rows_stay_due(monkeypatch):
    rid = _add_reminder("忙しい")
    runtime = AgentRuntime()
    assert runtime.try_begin("interactive")
    agent = FakeAgent()
    _iterate(monkeypatch, agent, runtime)

    assert agent.calls == []
    assert _completed(rid) == 0
    assert [r["id"] for r in db.get_due_reminders()] == [rid]
    assert runtime.current.state == "running"  # 会話側の保持を奪っていない


def test_stale_cancel_flag_does_not_block_due_reminder(monkeypatch):
    # 夜にチャットを取り消したあと何も動いていない: 残った取り消しで期限切れを止めない
    rid = _add_reminder("取り消しの残り")
    request_cancel()
    agent = FakeAgent("お知らせです。")
    _iterate(monkeypatch, agent)

    assert len(agent.calls) == 1
    assert _completed(rid) == 1
    assert not is_cancelled()


def _add_todo():
    with db._conn() as c:
        return c.execute(
            "INSERT INTO user_tasks (scheduled_at, content, completed, owner, source, created_at) "
            "VALUES (?, '提出する', 0, 'user', 'user', ?)",
            (PAST, PAST),
        ).lastrowid


def _todo(tid):
    with db._conn() as c:
        return c.execute("SELECT completed, status, notified_at FROM user_tasks WHERE id = ?", (tid,)).fetchone()


def test_todo_is_notified_not_completed_and_not_repeated(monkeypatch):
    tid = _add_todo()
    agent = FakeAgent("提出の時間です。")
    _iterate(monkeypatch, agent)
    completed, status, notified = _todo(tid)
    assert (completed, status) == (0, "pending") and notified
    assert "完了にしないでください" in agent.calls[0]["pseudo"]
    _iterate(monkeypatch, agent)
    assert len(agent.calls) == 1  # 次の周では拾われない


def test_poisoned_todo_stays_pending_but_stops_retrying(monkeypatch):
    tid = _add_todo()
    agent = FakeAgent(PARSE_FAIL)
    for _ in range(heartbeat_retry.MAX_FAILS):
        _iterate(monkeypatch, agent)
        heartbeat_retry._retry_at.clear()
    completed, status, notified = _todo(tid)
    assert (completed, status) == (0, "pending") and notified
    assert list_notifications()[0]["level"] == "warning"
    _iterate(monkeypatch, agent)
    assert len(agent.calls) == heartbeat_retry.MAX_FAILS


def test_due_user_todo_notifies_now(monkeypatch):
    """利用者が時刻を決めた ToDo の結果はまとめに回さず、今すぐ知らせる。"""
    db.create_user_task("todo", "書類を出す", "2000-01-01 00:00:00")
    _iterate(monkeypatch, FakeAgent("書類の時間です。"))
    [n] = list_notifications()
    assert (n["category"], n["delivery"]) == ("reminder", "now")
