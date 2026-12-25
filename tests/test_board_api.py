"""利用者向けのボードの API（/api/v1/board）。"""

import threading

import httpx
import pytest

from ancilla_bot import board
from ancilla_bot.api import server, tokens
from ancilla_bot.heartbeat import db


@pytest.fixture
def api():
    httpd = server.make_server("127.0.0.1", 0, lambda *a, **k: "")
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}/api/v1"
    httpd.shutdown()
    httpd.server_close()


def _h(role, name=None):
    return {"Authorization": f"Bearer {tokens.create_api_token(name or role, role)}"}


@pytest.fixture
def owner(api):
    tokens.create_api_token("a", "agent")
    return _h("operate", "phone")


def test_roles(api, owner):
    agent, reader = _h("agent", "x"), _h("read")
    body = {"text": "x", "content": "x", "to": "a"}
    for path in ("/board", "/board/threads/1"):
        assert httpx.get(api + path, headers=agent).status_code == 403
        assert httpx.get(api + path).status_code == 401
    for path in ("/board/threads", "/board/tasks"):
        assert httpx.post(api + path, headers=agent, json=body).status_code == 403
        assert httpx.post(api + path, headers=reader, json=body).status_code == 403
    assert httpx.get(api + "/board", headers=reader).json() == {"threads": [], "tasks": [], "agents": ["a", "x"]}


def test_owner_writes_as_user(api, owner):
    got = httpx.post(api + "/board/threads", headers=owner, json={"text": "やあ", "to": "a", "title": "題"})
    assert got.status_code == 201
    tid = got.json()["thread"]
    detail = httpx.get(f"{api}/board/threads/{tid}", headers=owner).json()
    assert detail["title"] == "題" and detail["members"] == ["user", "a"] and not detail["stopped"]
    assert [(p["author"], p["to"], p["by_user"]) for p in detail["posts"]] == [("user", "a", 0)]
    after = httpx.get(f"{api}/board/threads/{tid}?after={detail['next']}", headers=owner).json()
    assert after["posts"] == [] and after["next"] == detail["next"]
    assert httpx.get(api + "/board", headers=owner).json()["threads"][0]["members"] == ["user", "a"]
    assert "by_user" not in board.read("a", tid)["posts"][0]  # 承認した投稿かは、エージェントに教えない


def test_stopped_thread_resumes_when_owner_writes(api, owner, monkeypatch):
    monkeypatch.setattr(board, "MAX_POSTS_SINCE_USER", 20)
    tid = board.post("a", "1")["thread_id"]
    for n in range(2, board.MAX_POSTS_SINCE_USER + 1):
        board.post("a", str(n), thread_id=tid)
    url = f"{api}/board/threads/{tid}"
    assert httpx.get(url, headers=owner).json()["stopped"]
    assert httpx.post(api + "/board/threads", headers=owner, json={"text": "続けて", "thread": tid}).status_code == 201
    assert not httpx.get(url, headers=owner).json()["stopped"]


@pytest.mark.parametrize("path, body", [
    ("/board/threads", {}),
    ("/board/threads", {"text": " "}),
    ("/board/threads", {"text": "x", "to": None}),
    ("/board/threads", {"text": "x", "to": "nobody"}),
    ("/board/threads", {"text": "x", "thread": "1"}),
    ("/board/threads", {"text": "\ud800"}),
    ("/board/tasks", {"content": "x"}),
    ("/board/tasks", {"content": "x", "to": "user"}),
])
def test_bad_input(api, owner, path, body):
    got = httpx.post(api + path, headers=owner | {"Content-Type": "application/json"}, content=__import__("json").dumps(body))
    assert got.status_code == 400 and got.json()["error"]


def test_missing_thread_and_bad_after(api, owner):
    assert httpx.get(api + "/board/threads/99", headers=owner).status_code == 404
    assert httpx.post(api + "/board/threads", headers=owner, json={"text": "x", "thread": 99}).status_code == 404
    assert httpx.get(api + "/board/threads/1?after=x", headers=owner).status_code == 400


def test_tasks_and_cancel(api, owner):
    tid = board.post("user", "話", to="a")["thread_id"]
    hid = httpx.post(api + "/board/tasks", headers=owner, json={"content": "調べて", "to": "a", "thread": tid}).json()["id"]
    mine = board.create_task("user", "利用者と Ancilla の間")
    asked = board.create_task("a", "Ancilla に頼む")
    listed = [t["id"] for t in httpx.get(api + "/board", headers=owner).json()["tasks"]]
    assert listed == [asked, hid] and mine not in listed
    assert [t["id"] for t in httpx.get(f"{api}/board/threads/{tid}", headers=owner).json()["tasks"]] == [hid]
    board.claim("a", hid)
    assert httpx.post(f"{api}/tasks/{hid}/cancel", headers=owner).status_code == 200
    assert board.task("user", hid)["status"] == "cancelled"
    with pytest.raises(board.BoardError):
        board.update("a", hid, status="completed")


def test_reply_job_is_shown_until_its_answer_is_in_the_thread(api, owner):
    tid = board.post("user", "教えて", to="ancilla")["thread_id"]
    url = f"{api}/board/threads/{tid}"
    (job,) = httpx.get(url, headers=owner).json()["tasks"]
    assert job["status"] == "pending"
    assert httpx.get(api + "/tasks", headers=owner).json()["jobs"][0]["thread_id"] == tid  # 受信箱からスレッドへ行ける
    db.set_user_task_status([job["id"]], "completed")  # 結果を書く前は、まだ動いていると見せる
    assert httpx.get(url, headers=owner).json()["tasks"][0]["status"] == "in_progress"
    board.post("ancilla", "答え", thread_id=tid, job=(job["id"], "completed", "答え"))
    assert httpx.get(url, headers=owner).json()["tasks"] == []


def test_reply_job_whose_answer_was_not_posted_stays(api, owner):
    """止まっていて載せられなかった答えは、仕事の結果で読める。"""
    tid = board.post("a", "教えて", to="ancilla")["thread_id"]
    (job,) = board.tasks("user")
    db.set_user_task_status([job["id"]], "completed")
    assert board.finish_job(job["id"], "completed", "載らなかった答え")
    got = httpx.get(f"{api}/board/threads/{tid}", headers=owner).json()["tasks"]
    assert [t["result"] for t in got] == ["載らなかった答え"]
