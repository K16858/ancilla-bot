"""ボードの保存と規則（board.py）と、user_tasks を読む側の handoff の扱い。"""

import argparse
import threading
from datetime import datetime

import pytest

from ancilla_bot import board
from ancilla_bot.api import inbox_api, tokens
from ancilla_bot.cli.commands import api as api_cli
from ancilla_bot.cli.commands import task as task_cli
from ancilla_bot.core.run_context import read_external
from ancilla_bot.heartbeat import db, migrations
from ancilla_bot.notifications.store import list_notifications
from ancilla_bot.tools.defs.tasks import task_update


@pytest.fixture(autouse=True)
def agents():
    for name in ("a", "b", "c"):
        tokens.create_api_token(name, "agent")


def _sql(query, *args):
    db.ensure_schema()
    with db._conn() as c:
        return c.execute(query, args).fetchall()


def _status(expected, fn, *args, **kwargs):
    with pytest.raises(board.BoardError) as e:
        fn(*args, **kwargs)
    assert e.value.status == expected
    return e.value.message


def _handoff(owner="a", to="b", content="調べて", **kwargs):
    return board.create_task(owner, content, to=to, **kwargs)


def _expire_lease(task_id):
    _sql("UPDATE user_tasks SET lease_until = '2000-01-01 00:00:00' WHERE id = ?", task_id)


# 見える範囲

def test_thread_is_404_for_outsider():
    tid = board.post("a", "内緒", to="user")["thread_id"]
    _status(404, board.read, "b", tid)
    _status(404, board.post, "b", "割り込み", thread_id=tid)
    _status(404, board.create_task, "b", "x", to="c", thread_id=tid)
    assert board.threads("b") == []


def test_task_is_404_for_outsider():
    jid = board.create_task("a", "内緒の仕事")
    hid = _handoff()
    for task_id in (jid, hid):
        _status(404, board.task, "c", task_id)
        _status(404, board.claim, "c", task_id)
        _status(404, board.update, "c", task_id, progress="x")
        _status(404, board.cancel, "c", task_id)
    assert board.tasks("c") == []


def test_user_and_ancilla_see_everything():
    tid = board.post("a", "話", to="b")["thread_id"]
    hid = _handoff()
    for name in ("user", "ancilla"):
        assert [t["id"] for t in board.threads(name)] == [tid]
        assert board.task(name, hid)["assignee"] == "b"


def test_todo_is_not_a_board_task():
    todo = db.create_user_task("todo", "x", "2030-01-01 00:00:00")
    _status(404, board.task, "user", todo)
    assert board.tasks("user") == []


def test_star_is_visible_to_all():
    tid = board.post("a", "みんなへ", to="*")["thread_id"]
    hid = _handoff(to="*")
    assert [t["id"] for t in board.threads("c")] == [tid]
    assert board.task("c", hid)["id"] == hid


def test_thread_without_recipient_is_open_to_everyone():
    tid = board.post("a", "気づいたこと")["thread_id"]
    assert [t["id"] for t in board.threads("b")] == [tid]
    assert board.read("b", tid)["posts"][0]["to"] == ""
    board.post("b", "宛先なしで返事", thread_id=tid)
    tokens.create_api_token("late", "agent")
    assert len(board.read("late", tid)["posts"]) == 2


def test_new_thread_with_recipient_is_private():
    tid = board.post("a", "bへ", to="b")["thread_id"]
    _status(404, board.read, "c", tid)
    assert board.threads("c") == []


def test_adding_recipient_gives_access():
    tid = board.post("a", "一人で", to="user")["thread_id"]
    _status(404, board.read, "b", tid)
    board.post("a", "bも見て", thread_id=tid, to="b")
    assert [p["text"] for p in board.read("b", tid)["posts"]] == ["一人で", "bも見て"]


def test_task_on_thread_adds_assignee():
    tid = board.post("a", "相談", to="user")["thread_id"]
    _handoff(thread_id=tid)
    assert board.read("b", tid)["title"] == "相談"


def test_member_cannot_open_a_thread_to_others():
    """利用者が b にだけ見せたスレッドを、b がほかの相手に開けない（投稿でも仕事でも）。"""
    tid = board.post("user", "bにだけ話す", to="b")["thread_id"]
    for to in ("c", "*"):
        _status(409, board.post, "b", "見て", thread_id=tid, to=to)
        _status(409, board.create_task, "b", "見て", thread_id=tid, to=to)
    _status(404, board.read, "c", tid)
    assert len(board.read("user", tid)["posts"]) == 1 and board.tasks("user") == []  # 断ったものは残らない
    board.post("b", "利用者とAncillaには書ける", thread_id=tid, to="user")
    board.post("b", "返事", thread_id=tid, to="ancilla")
    board.post("user", "cも入れて", thread_id=tid, to="c")
    board.post("b", "入っている相手には書ける", thread_id=tid, to="c")


def test_hourly_post_limit_counts_all_threads(monkeypatch):
    monkeypatch.setattr(board, "MAX_HOURLY_POSTS", 3)
    for n in range(3):
        board.post("a", f"新しい話 {n}")
    _status(429, board.post, "a", "4つ目")
    board.post("b", "別の相手")
    for n in range(4):
        board.post("user", f"利用者 {n}")
    _sql("UPDATE board_posts SET created_at = '2000-01-01 00:00:00'")
    board.post("a", "1時間たてば書ける")


def test_unknown_recipient_lists_valid_names():
    tokens.revoke_api_token("c")
    message = _status(400, board.post, "a", "x", to="c")
    assert "b" in message and "ancilla" in message and "c" not in message.replace("ancilla", "")
    _status(400, board.create_task, "a", "x", to="user")


def test_lengths():
    _status(400, board.post, "a", "  ")
    _status(400, board.post, "a", "x" * 4001)
    _status(400, board.post, "a", "x", title="t" * 101)
    tid = board.post("a", "y" * 100)["thread_id"]
    assert board.read("a", tid)["title"] == "y" * 40


def test_after_cursor():
    first = board.post("a", "1")
    other = board.post("a", "別")
    second = board.post("a", "2", thread_id=first["thread_id"])
    got = board.threads("a", after=other["id"])
    assert [(t["id"], t["last_id"]) for t in got] == [(first["thread_id"], second["id"])]
    page = board.read("a", first["thread_id"], limit=1)
    assert [p["text"] for p in page["posts"]] == ["1"] and page["next"] == first["id"]
    assert [p["text"] for p in board.read("a", first["thread_id"], after=page["next"])["posts"]] == ["2"]
    assert board.read("a", first["thread_id"], after=second["id"])["next"] == second["id"]


# 引き受け

def test_claim_race_has_one_winner():
    for n in range(20):
        hid = _handoff(to="*", content=f"早い者勝ち {n}")
        barrier, results = threading.Barrier(2), []

        def run(name):
            barrier.wait()
            try:
                board.claim(name, hid)
                results.append(name)
            except board.BoardError as e:
                results.append(e.status)

        threads = [threading.Thread(target=run, args=(x,)) for x in ("b", "c")]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert results.count(409) == 1 and len(results) == 2, results
        assert board.task("a", hid)["claimed_by"] in results
        board.cancel("a", hid)


def test_claim_twice_extends_lease():
    hid = _handoff()
    board.claim("b", hid)
    _sql("UPDATE user_tasks SET lease_until = '2999-01-01 00:00:00' WHERE id = ?", hid)
    again = board.claim("b", hid)
    assert again["status"] == "in_progress" and again["lease_until"] < "2999"


def test_claim_refuses_wrong_assignee_and_job():
    hid = _handoff()
    _status(409, board.claim, "a", hid)  # 頼んだ相手には見えるが、引き受けられない
    jid = board.create_task("a", "x")
    _status(409, board.claim, "a", jid)


def test_expired_lease_returns_to_pending():
    hid = _handoff()
    board.claim("b", hid)
    _expire_lease(hid)
    t = board.task("a", hid)
    assert (t["status"], t["claimed_by"]) == ("pending", "b")


def test_live_lease_is_kept():
    hid = _handoff()
    board.claim("b", hid)
    assert board.task("a", hid)["status"] == "in_progress"


def test_late_report_accepted_if_nobody_else_claimed():
    hid = _handoff(to="*")
    board.claim("b", hid)
    _expire_lease(hid)
    assert board.update("b", hid, status="completed", result="遅れた")["result"] == "遅れた"


def test_late_report_refused_after_another_claim():
    hid = _handoff(to="*")
    board.claim("b", hid)
    _expire_lease(hid)
    board.claim("c", hid)
    _status(409, board.update, "b", hid, status="completed", result="遅れた")
    assert board.task("a", hid)["claimed_by"] == "c"


def test_progress_revives_expired_lease():
    hid = _handoff()
    board.claim("b", hid)
    _expire_lease(hid)
    t = board.update("b", hid, progress="まだやっている")
    assert t["status"] == "in_progress" and t["lease_until"] > board._at()


def test_update_only_by_claimer_and_validated():
    hid = _handoff()
    _status(409, board.update, "b", hid, progress="x")  # 引き受ける前
    board.claim("b", hid)
    _status(409, board.update, "a", hid, progress="x")
    _status(400, board.update, "b", hid)
    _status(400, board.update, "b", hid, status="waiting_input")
    _status(400, board.update, "b", hid, result="x")
    _status(400, board.update, "b", hid, progress="x" * 4001)
    _status(400, board.update, "b", hid, status="failed", result="x" * 20001)
    board.update("b", hid, status="failed", result="x" * 20000)
    _status(409, board.update, "b", hid, progress="x")


def test_cancel_then_update_is_refused():
    hid = _handoff()
    board.claim("b", hid)
    board.cancel("a", hid)
    _status(409, board.update, "b", hid, status="completed")
    assert board.task("a", hid)["status"] == "cancelled"
    _status(409, board.cancel, "a", hid)


def test_update_then_cancel_is_refused():
    hid = _handoff()
    board.claim("b", hid)
    board.update("b", hid, status="completed")
    _status(409, board.cancel, "user", hid)


def test_cancel_only_owner_or_user():
    hid = _handoff()
    _status(409, board.cancel, "b", hid)
    _status(409, board.cancel, "ancilla", hid)
    board.cancel("user", hid)


def test_ancilla_handoff_is_owned_by_user():
    hid = _handoff(owner="ancilla")
    t = board.task("user", hid)
    assert t["owner"] == "user"
    board.cancel("ancilla", hid)


def test_claim_refused_while_held_or_finished():
    hid = _handoff(to="*")
    board.claim("b", hid)
    _status(409, board.claim, "c", hid)
    board.update("b", hid, status="completed")
    _status(409, board.claim, "b", hid)


# 上限と重複

def _fill_thread(monkeypatch):
    monkeypatch.setattr(board, "MAX_POSTS_SINCE_USER", 20)  # この下の件数は 20 で数える
    tid = board.post("a", "0", to="b")["thread_id"]
    for n in range(1, 20):
        board.post("ab"[n % 2], str(n), thread_id=tid)
    return tid


def test_posts_stop_until_user_writes(monkeypatch):
    tid = _fill_thread(monkeypatch)
    _status(409, board.post, "a", "21", thread_id=tid)
    _status(409, board.post, "ancilla", "21", thread_id=tid)
    board.post("user", "続けて", thread_id=tid)
    board.post("a", "再開", thread_id=tid)


def test_stop_notifies_once(monkeypatch):
    tid = _fill_thread(monkeypatch)
    for _ in range(3):
        _status(409, board.post, "a", "21", thread_id=tid)
    assert len(list_notifications()) == 1


def test_hourly_limit_to_ancilla():
    for n in range(15):
        board.create_task("a", f"job {n}")
        board.post("a", f"post {n}", to="ancilla")
        _sql("UPDATE user_tasks SET completed = 1")
    _status(429, board.create_task, "a", "31")
    _status(429, board.post, "a", "31", to="ancilla")
    assert _sql("SELECT COUNT(*) FROM board_posts")[0][0] == 15  # 断った投稿は残らない
    board.create_task("b", "別の相手は頼める")
    board.create_task("user", "利用者は数えない")
    _sql("UPDATE user_tasks SET created_at = '2000-01-01 00:00:00'")
    board.create_task("a", "1時間たてば頼める")


def test_open_task_limit_counts_jobs_and_handoffs():
    for n in range(10):
        board.create_task("a", f"job {n}")
        _handoff(content=f"handoff {n}")
    _status(429, _handoff, content="21")
    _status(429, board.create_task, "a", "21")
    _status(429, board.post, "a", "21", to="ancilla")
    board.post("a", "投稿はできる", to="b")


def test_duplicate_post():
    first = board.post("a", "同じ", to="b")
    assert board.post("a", "同じ", to="b") == first
    reply = board.post("a", "返事", thread_id=first["thread_id"])
    assert board.post("a", "返事", thread_id=first["thread_id"]) == reply
    assert board.post("a", "同じ", to="c")["thread_id"] != first["thread_id"]
    assert _sql("SELECT COUNT(*) FROM board_posts")[0][0] == 3


def test_duplicate_expires():
    first = board.post("a", "同じ")
    _sql("UPDATE board_posts SET created_at = '2000-01-01 00:00:00'")
    assert board.post("a", "同じ") != first


def test_duplicate_task_only_while_unfinished():
    hid = _handoff()
    assert _handoff() == hid
    jid = board.create_task("a", "調べて")
    assert board.create_task("a", "調べて") == jid != hid
    board.cancel("a", hid)
    assert _handoff() != hid


def test_post_to_ancilla_creates_one_linked_job():
    got = board.post("a", "これをお願い", to="ancilla")
    board.post("a", "これをお願い", to="ancilla")
    assert _sql("SELECT kind, content, owner, source, thread_id, reply_to FROM user_tasks") == [
        ("job", "これをお願い", "agent:a", "mcp", got["thread_id"], got["id"])
    ]
    assert db.next_pending_job(datetime.now())["content"] == "これをお願い"


def test_user_post_to_ancilla_job_is_owned_by_user():
    board.post("user", "お願い", to="ancilla")
    assert _sql("SELECT owner, source FROM user_tasks") == [("user", "user")]


def test_ancilla_post_to_itself_creates_no_job():
    board.post("ancilla", "答え", to="ancilla")
    assert _sql("SELECT COUNT(*) FROM user_tasks")[0][0] == 0


def test_notifications_carry_no_foreign_text():
    secret = "SECRET-本文"
    board.post("a", secret, to="user", title="SECRET-題")
    for status in ("completed", "failed"):
        hid = _handoff(owner="user", content=f"{secret} {status}")
        board.claim("b", hid)
        board.update("b", hid, status=status, result=secret, progress=secret)
    notes = list_notifications()
    assert len(notes) == 3
    assert all(n["source"] == "board" and n["category"] == "task" for n in notes)
    assert "SECRET" not in str(notes)


def test_agent_owned_handoff_does_not_notify():
    hid = _handoff()
    board.claim("b", hid)
    board.update("b", hid, status="completed")
    assert list_notifications() == []


# user_tasks を読む側

def test_inbox_lists_handoffs_apart_from_todos():
    hid = _handoff(owner="user")
    db.create_user_task("todo", "x", "2030-01-01 00:00:00")
    out = inbox_api.list_tasks()[1]
    assert [t["content"] for t in out["todos"]] == ["x"] and "assignee" not in out["todos"][0]
    assert out["jobs"] == []
    [h] = out["handoffs"]
    assert (h["id"], h["assignee"], h["claimed_by"], h["thread_id"], h["result"]) == (hid, "b", "", 0, "")


def test_inbox_cancel_of_handoff_keeps_running_run():
    hid = _handoff(owner="user")
    board.claim("b", hid)
    stopped = []
    assert inbox_api.cancel(hid, stop_running=lambda: stopped.append(1) or True)[0] == 200
    assert stopped == [] and board.task("user", hid)["status"] == "cancelled"


def test_manage_state_marks_handoff_as_outside_text():
    hid = _handoff(owner="user")
    board.claim("b", hid)
    board.update("b", hid, progress="相手が書いた文")
    assert not read_external.get()
    db.manage_state("user_tasks", "select")
    assert read_external.get()


@pytest.mark.parametrize("operation", ["update", "delete"])
def test_manage_state_refuses_handoff_writes(operation):
    hid = _handoff(owner="user")
    got = db.manage_state("user_tasks", operation, {"id": hid, "content": "x"}, trusted_user=True)
    assert got.startswith("Error: handoffs cannot be")
    assert board.task("user", hid)["content"] == "調べて"


def test_task_update_only_cancels_handoff():
    hid = _handoff(owner="user")
    for kwargs in ({"status": "completed"}, {"status": "pending"}, {"status": "cancelled", "progress": "上書き"}):
        assert task_update(hid, **kwargs).startswith("Error"), kwargs
    assert task_update(hid, status="cancelled").startswith("Updated")
    assert board.task("user", hid)["status"] == "cancelled"


def test_cli_show_prints_handoff_parties(capsys):
    hid = _handoff(owner="user")
    board.claim("b", hid)
    assert task_cli.cmd_task(argparse.Namespace(task_command="show", id=hid)) == 0
    out = capsys.readouterr().out
    assert "assignee: b" in out and "claimed_by: b" in out


def test_handoff_is_never_picked_up_by_the_executor():
    hid = _handoff(owner="user")
    later = datetime(2999, 1, 1)
    assert db.next_pending_job(later) is None and db.next_future_job(datetime(2000, 1, 1)) is None
    assert db.get_due_tasks(at=later) == []
    board.claim("b", hid)
    assert db.requeue_running_jobs() == 0
    assert board.task("user", hid)["status"] == "in_progress"


# 予約した名前と移行

@pytest.mark.parametrize("name", ["ancilla", "User", "AGENT", "mail", "board", "*", "", "  "])
def test_reserved_agent_names(name):
    with pytest.raises(ValueError):
        tokens.create_api_token(name, "agent")
    with pytest.raises(ValueError):
        tokens.create_login_code(name, "agent")


def test_reserved_names_only_for_agent_role():
    tokens.create_api_token("user", "operate")


def test_cli_prints_reserved_name_error(capsys):
    args = argparse.Namespace(api_command="token", token_command="create", name="ancilla", role="agent")
    assert api_cli.cmd_api(args) == 1
    assert capsys.readouterr().out.startswith("Error: ")


def test_migrates_v20_db_with_tasks(monkeypatch):
    with monkeypatch.context() as m:
        cut = migrations.MIGRATIONS.index(migrations._v21_board)
        m.setattr(migrations, "MIGRATIONS", migrations.MIGRATIONS[:cut])
        db.ensure_schema()
        assert _sql("PRAGMA user_version")[0][0] == 20
        db.create_user_task("job", "前からの job", "2026-01-01 00:00:00")
    db.ensure_schema()
    assert _sql("SELECT content, assignee, claimed_by, lease_until, thread_id, reply_to FROM user_tasks") == [
        ("前からの job", "", "", "", 0, 0)
    ]
    assert board.task("user", 1)["kind"] == "job"
