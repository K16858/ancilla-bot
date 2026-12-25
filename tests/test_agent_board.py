import json
import threading
from types import SimpleNamespace

import httpx
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from ancilla_bot.api import server, tokens
from ancilla_bot.autonomy import job_runner
from ancilla_bot.core.execution import AgentRuntime
from ancilla_bot.core.run_context import current_source, run_agent, run_source
from ancilla_bot.core.state import STATE
from ancilla_bot.heartbeat import db
from ancilla_bot.mcp import server as mcp_server
from ancilla_bot.memory.core import build_core_memory
from ancilla_bot.runtime import capability  # noqa: F401
from ancilla_bot.runtime.policy import ALLOW, DENY, decide
from ancilla_bot.tools import registry  # noqa: F401  ツールの登録

def _chat(msg, imgs, **kw):
    raise AssertionError("ボードは会話を呼ばない")


@pytest.fixture
def api():
    srv = server.make_server("127.0.0.1", 0, _chat)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def _h(name, role="agent"):
    return {"Authorization": "Bearer " + tokens.create_api_token(name, role)}


def test_agent_token_only_reaches_agent_api(api):
    a = _h("a")
    for method, path in [("GET", "/api/v1/me"), ("GET", "/api/v1/tasks"), ("POST", "/chat"), ("POST", "/api/v1/chat"),
                         ("GET", "/api/v1/settings"), ("PATCH", "/api/v1/settings"), ("GET", "/api/v1/memories"),
                         ("POST", "/api/v1/approvals/x/approve"), ("DELETE", "/api/v1/memories/1")]:
        r = httpx.request(method, api + path, headers=a, json={"message": "x"} if method != "GET" else None)
        assert r.status_code == 403, (method, path, r.status_code)
    assert httpx.get(api + "/api/v1/agent/jobs").status_code == 401


def test_read_and_operate_tokens_cannot_use_agent_api(api):
    for role in ("read", "operate"):
        h = _h("x-" + role, role)
        assert httpx.get(api + "/api/v1/agent/jobs", headers=h).status_code == 403
        assert httpx.post(api + "/api/v1/agent/jobs", headers=h, json={"content": "x"}).status_code == 403
        assert httpx.post(api + "/api/v1/agent/threads", headers=h, json={"text": "x"}).status_code == 403
    assert httpx.get(api + "/api/v1/me", headers=h).status_code == 200  # 従来の入口は変わらない


def test_job_lifecycle_and_isolation(api):
    a, b = _h("agent-a"), _h("agent-b")
    r = httpx.post(api + "/api/v1/agent/jobs", headers=a, json={"content": "  調べて  "})
    assert r.status_code == 201 and r.json()["status"] == "pending"
    jid = r.json()["id"]
    row = db.get_user_task(jid)
    assert row["owner"] == "agent:agent-a" and row["kind"] == "job" and row["source"] == "mcp" and row["content"] == "調べて"

    jobs = httpx.get(api + "/api/v1/agent/jobs", headers=a).json()["jobs"]
    assert [j["id"] for j in jobs] == [jid] and jobs[0]["completed"] is False and jobs[0]["artifacts"] == []
    got = httpx.get(f"{api}/api/v1/agent/jobs/{jid}", headers=a).json()
    assert got["content"] == "調べて" and got["result"] == "" and "owner" not in got

    assert httpx.get(api + "/api/v1/agent/jobs", headers=b).json() == {"jobs": []}
    assert httpx.get(f"{api}/api/v1/agent/jobs/{jid}", headers=b).status_code == 404
    assert httpx.post(f"{api}/api/v1/agent/jobs/{jid}/cancel", headers=b, json={}).status_code == 404
    assert db.get_user_task(jid)["status"] == "pending"

    assert httpx.post(f"{api}/api/v1/agent/jobs/{jid}/cancel", headers=a, json={}).status_code == 200
    assert httpx.get(f"{api}/api/v1/agent/jobs/{jid}", headers=a).json()["status"] == "cancelled"
    assert httpx.post(f"{api}/api/v1/agent/jobs/{jid}/cancel", headers=a, json={}).status_code == 409
    assert httpx.get(f"{api}/api/v1/agent/jobs/{jid + 99}", headers=a).status_code == 404


def test_user_job_is_not_visible_to_agent(api):
    own = db.create_user_task("job", "利用者の仕事", "2026-01-01 00:00:00")
    a = _h("agent-a")
    assert httpx.get(f"{api}/api/v1/agent/jobs/{own}", headers=a).status_code == 404
    assert httpx.post(f"{api}/api/v1/agent/jobs/{own}/cancel", headers=a, json={}).status_code == 404


def test_job_content_limits_and_open_job_cap(api):
    a = _h("agent-a")
    for body in ({"content": ""}, {"content": "  "}, {"content": "x" * 4001}, {"content": 5}, {}):
        assert httpx.post(api + "/api/v1/agent/jobs", headers=a, json=body).status_code == 400
    assert httpx.post(api + "/api/v1/agent/jobs", headers=a, json={"content": "x" * 4000}).status_code == 201
    for i in range(19):
        assert httpx.post(api + "/api/v1/agent/jobs", headers=a, json={"content": f"y{i}"}).status_code == 201
    assert httpx.post(api + "/api/v1/agent/jobs", headers=a, json={"content": "z"}).status_code == 429
    assert httpx.post(api + "/api/v1/agent/jobs", headers=_h("agent-b"), json={"content": "z"}).status_code == 201


def _post(api, h, path, body):
    return httpx.post(api + "/api/v1/agent" + path, headers=h, json=body)


def _get(api, h, path):
    return httpx.get(api + "/api/v1/agent" + path, headers=h)


def test_handoff_between_two_agents(api):
    a, b, c = _h("agent-a"), _h("agent-b"), _h("agent-c")
    spoof = {"name": "agent-c", "from": "agent-c", "owner": "agent:agent-c"}  # 引数の名前は信じない
    r = _post(api, a, "/jobs", {"content": "直して", "to": "agent-b", **spoof})
    assert r.status_code == 201 and r.json()["status"] == "pending"
    jid = r.json()["id"]
    got = _get(api, b, f"/jobs/{jid}").json()
    assert (got["from"], got["to"], got["claimed_by"], got["thread"]) == ("agent-a", "agent-b", "", 0)
    assert "owner" not in got and "assignee" not in got

    claimed = _post(api, b, f"/jobs/{jid}/claim", {}).json()
    assert claimed["status"] == "in_progress" and claimed["claimed_by"] == "agent-b" and claimed["lease_until"]
    assert _post(api, b, f"/jobs/{jid}/update", {"progress": "半分"}).json()["progress"] == "半分"
    done = _post(api, b, f"/jobs/{jid}/update", {"status": "completed", "result": "できた"})
    assert done.status_code == 200 and done.json()["progress"] == "半分"
    seen = _get(api, a, f"/jobs/{jid}").json()
    assert (seen["status"], seen["result"], seen["completed"]) == ("completed", "できた", True)
    assert [j["id"] for j in _get(api, a, "/jobs").json()["jobs"]] == [jid]

    bare = _post(api, a, "/jobs", {"content": "試して", "to": "agent-b"}).json()["id"]
    _post(api, b, f"/jobs/{bare}/claim", {})
    _post(api, b, f"/jobs/{bare}/update", {"status": "failed"})
    seen = _get(api, a, f"/jobs/{bare}").json()
    assert (seen["status"], seen["completed"]) == ("failed", True)  # 「答えがまだ」の扱いは Ancilla の job だけ
    own = _post(api, c, "/jobs", {"content": "調べて"}).json()["id"]
    assert _get(api, c, f"/jobs/{own}").json()["to"] == "ancilla"
    db.update_user_task(own, status="cancelled")

    assert [j["id"] for j in _get(api, c, "/jobs").json()["jobs"]] == [own]
    assert _get(api, c, f"/jobs/{jid}").status_code == 404
    for action, body in (("claim", {}), ("update", {"progress": "x"}), ("cancel", {})):
        assert _post(api, c, f"/jobs/{jid}/{action}", {**body, "name": "agent-b"}).status_code == 404, action


def test_cancel_handoff_and_job(api):
    a, b = _h("agent-a"), _h("agent-b")
    stopped = []
    jid = _post(api, a, "/jobs", {"content": "直して", "to": "agent-b"}).json()["id"]
    _post(api, b, f"/jobs/{jid}/claim", {})
    assert _post(api, b, f"/jobs/{jid}/cancel", {}).status_code == 409  # 頼んだ相手だけ
    from ancilla_bot.api import agent_api

    assert agent_api.post("agent-a", f"/api/v1/agent/jobs/{jid}/cancel", {}, stop_running=lambda: stopped.append(1))[0] == 200
    assert stopped == []  # 相手の仕事では Ancilla の Run を止めない
    own = _post(api, a, "/jobs", {"content": "調べて"}).json()["id"]
    db.start_job(own)
    assert agent_api.post("agent-a", f"/api/v1/agent/jobs/{own}/cancel", {}, stop_running=lambda: stopped.append(1))[0] == 200
    assert stopped == [1]


def test_threads_between_agents(api):
    a, b, c = _h("agent-a"), _h("agent-b"), _h("agent-c")
    r = _post(api, a, "/threads", {"text": "これ分かる？", "to": "agent-b", "title": "相談"})
    assert r.status_code == 201
    post_id, tid = r.json()["id"], r.json()["thread"]
    listed = _get(api, b, "/threads").json()
    assert listed["agents"] == ["agent-a", "agent-c"]
    assert [(t["id"], t["title"], t["last_id"]) for t in listed["threads"]] == [(tid, "相談", post_id)]
    reply = _post(api, b, "/threads", {"text": "分かる", "thread": tid}).json()
    assert reply["thread"] == tid
    got = _get(api, a, f"/threads/{tid}?after={post_id}").json()
    assert [(p["author"], p["text"]) for p in got["posts"]] == [("agent-b", "分かる")] and got["next"] == reply["id"]
    assert _get(api, a, f"/threads?after={reply['id']}").json()["threads"] == []
    assert _get(api, c, "/threads").json()["threads"] == []
    assert _get(api, c, f"/threads/{tid}").status_code == 404
    assert _post(api, c, "/threads", {"text": "横から", "thread": tid}).status_code == 404
    assert _post(api, b, "/threads", {"text": "足す", "thread": tid, "to": "agent-c"}).status_code == 409


def test_open_thread_over_the_api(api):
    a, b = _h("agent-a"), _h("agent-b")
    tid = _post(api, a, "/threads", {"text": "気づいたこと"}).json()["thread"]
    assert [t["id"] for t in _get(api, b, "/threads").json()["threads"]] == [tid]
    assert _post(api, b, "/threads", {"text": "返事", "thread": tid}).status_code == 201
    late = _h("agent-late")
    assert [p["text"] for p in _get(api, late, f"/threads/{tid}").json()["posts"]] == ["気づいたこと", "返事"]


def test_same_call_twice(api):
    a = _h("agent-a")
    _h("agent-b")
    for path, body in (("/jobs", {"content": "直して", "to": "agent-b"}), ("/jobs", {"content": "調べて"}),
                       ("/threads", {"text": "やあ", "to": "agent-b"})):
        first, second = _post(api, a, path, body), _post(api, a, path, body)
        assert first.status_code == second.status_code == 201 and first.json() == second.json(), path


def test_bad_input_is_refused_without_traceback(api):
    a = _h("agent-a")
    _h("agent-b")
    jid = _post(api, a, "/jobs", {"content": "直して", "to": "agent-b"}).json()["id"]
    bad = [("/jobs", {"content": v}) for v in (None, True, 1.5, 3, "", "\ud800")]
    bad += [("/jobs", {"content": "x", k: v}) for k, v in (
        ("to", None), ("to", 1), ("to", "nobody"), ("to", "user"),
        ("thread", None), ("thread", True), ("thread", 1.0), ("thread", "1"), ("thread", -1), ("thread", 2**63))]
    bad += [("/threads", {}), ("/threads", {"text": 1})]
    bad += [("/threads", {"text": "x", k: v}) for k, v in (("to", None), ("title", None), ("title", "x" * 101), ("thread", 10**30))]
    bad += [(f"/jobs/{jid}/update", b) for b in (
        {}, {"progress": None}, {"progress": 1}, {"status": None}, {"status": "cancelled"}, {"result": "x"},
        {"progress": "x", "result": 5})]
    for path, body in bad:
        r = httpx.post(api + "/api/v1/agent" + path, headers=a, content=json.dumps(body))  # サロゲートは httpx の json= では送れない
        assert r.status_code == 400 and r.json()["error"], (path, body, r.status_code)
    for path in ("/threads?after=-1", "/threads?after=x", "/threads?after=1.5", "/threads?after=" + "9" * 30):
        assert _get(api, a, path).status_code == 400, path
    huge = "9" * 5000
    for path in (f"/jobs/{2**63 - 1}", f"/jobs/{huge}", f"/threads/{2**64}", "/jobs/-1", "/thread"):
        assert _get(api, a, path).status_code == 404, path[:40]
    assert _post(api, a, f"/jobs/{2**64}/claim", {}).status_code == 404
    assert _post(api, a, "/jobs", {"content": "x", "thread": 2**63 - 1}).status_code == 404
    assert _post(api, a, "/thread", {"text": "x"}).status_code == 404  # 以前の入口は無い


def test_reserved_token_name_is_refused_at_the_entrance(api, monkeypatch):
    monkeypatch.setattr(mcp_server, "core_url", lambda: api)
    secret = db.create_user_task("job", "利用者の仕事", "2026-01-01 00:00:00")
    for name in ("user", "Ancilla", "board"):
        with tokens._conn() as c:  # 予約より前に作られたトークン
            c.execute("INSERT INTO api_tokens (name, role, token_hash, created_at) VALUES (?, 'agent', ?, ?)",
                      (name, tokens._hash("old-" + name), "2026-01-01 00:00:00"))
        h = {"Authorization": "Bearer old-" + name}
        for r in (_get(api, h, "/jobs"), _get(api, h, f"/jobs/{secret}"), _get(api, h, "/threads"),
                  _post(api, h, "/jobs", {"content": "x"}), _post(api, h, f"/jobs/{secret}/cancel", {})):
            assert r.status_code == 403 and "別の名前" in r.json()["error"], (name, r.status_code)
    assert db.get_user_task(secret)["status"] == "pending"
    monkeypatch.setenv("ANCILLA_TOKEN", "old-user")
    with pytest.raises(ToolError, match="別の名前"):
        _tool("job_list")(_ctx())


def _agent_job(owner):
    return db.create_user_task("job", "仕事", "2026-12-20 11:00:00", owner=owner, source="mcp" if owner != "user" else "user")


@pytest.fixture
def loop_calls(monkeypatch):
    calls = []

    def fake(msg, history, on_turn=None, source="user", **kw):
        calls.append({"history": list(history), "source": source, "agent": run_agent.get(), **kw})
        return "報告", None

    monkeypatch.setattr(job_runner, "run_agent_loop_with_tools", fake)
    monkeypatch.setattr(STATE, "shared_history", [{"role": "user", "content": "メインの会話"}])
    return calls


def test_agent_job_runs_without_main_history(loop_calls):
    from datetime import datetime

    now = datetime(2026, 12, 20, 12, 0)
    _agent_job("agent:claude-code")
    assert job_runner.run_next_job(AgentRuntime(), now) is True
    c = loop_calls[-1]
    assert c["history"] == [] and c["read_external"] is True and c["agent"] == "claude-code" and c["source"] == "job"
    assert run_agent.get() == ""
    _agent_job("user")
    assert job_runner.run_next_job(AgentRuntime(), now) is True
    c = loop_calls[-1]
    assert c["history"] == [{"role": "user", "content": "メインの会話"}] and c["read_external"] is False and c["agent"] == ""


def test_agent_job_result_is_stored():
    j = _agent_job("agent:claude-code")
    db.start_job(j)
    db.update_user_task(j, status="completed", progress="済", artifacts=["agent/a.md"])
    from ancilla_bot.api import agent_api

    assert agent_api.get("claude-code", f"/api/v1/agent/jobs/{j}", {})[1]["status"] == "in_progress"  # 完了の記録の後、答えを書くまで
    job_runner.settle_job(j, "最終報告")
    row = db.get_user_task(j)
    assert row["result"] == "最終報告"
    assert agent_api.get("claude-code", f"/api/v1/agent/jobs/{j}", {})[1]["status"] == "completed"
    k = _agent_job("agent:claude-code")
    db.start_job(k)
    db.update_user_task(k, status="completed", progress="済")
    job_runner.settle_job(k, "")  # 答えが空でも、結果は空にしない
    assert db.get_user_task(k)["result"] == "済"


def test_core_memory_leaves_out_user_md_for_agent(tmp_path, monkeypatch, character_prompts):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "USER.md").write_text("# ユーザー\nCANARY-SECRET-123\n", encoding="utf-8")
    monkeypatch.setenv("ANCILLA_WORKSPACE_DIR", str(ws))
    assert "CANARY-SECRET-123" in build_core_memory()
    token = run_agent.set("claude-code")
    try:
        assert "CANARY-SECRET-123" not in build_core_memory()
    finally:
        run_agent.reset(token)


def test_compose_run_system_skips_memory_recall_for_agent(monkeypatch):
    from ancilla_bot.core import agent_loop

    monkeypatch.setattr(agent_loop, "build_tools_system_prompt", lambda: "SYSTEM")
    monkeypatch.setattr(agent_loop, "retrieve_context", lambda *a, **k: "## Relevant Memory\nCANARY")
    assert "CANARY" in agent_loop.compose_run_system("q")
    token = run_agent.set("claude-code")
    try:
        assert agent_loop.compose_run_system("q") == "SYSTEM"
    finally:
        run_agent.reset(token)


def test_workspace_outside_agent_dir_is_closed_to_agent(tmp_path, monkeypatch):
    from ancilla_bot.tools import workspace_io
    from ancilla_bot.tools.defs.tasks import _artifact_paths

    monkeypatch.setenv("ANCILLA_WORKSPACE_DIR", str(tmp_path))
    closed = ["USER.md", "sub/canary.txt", "agent-private/canary.txt"]
    for rel in closed:
        (tmp_path / rel).parent.mkdir(exist_ok=True)
        (tmp_path / rel).write_text("CANARY", encoding="utf-8")
    assert "CANARY" in workspace_io.read_file("sub/canary.txt")
    token = run_agent.set("agent-a")
    try:
        denied = "Error: 使えるのは agent/ 以下だけです。"
        # agent/ がまだ無い: 一覧は空。"agent" という名前のファイルは作らせない
        assert workspace_io.list_workspace() == workspace_io.list_workspace(".") == "(空)"
        assert workspace_io.list_workspace("agent") == workspace_io.list_workspace("agent/") == "(空)"
        assert workspace_io.write_file("agent", "x") == denied and not (tmp_path / "agent").exists()
        assert workspace_io.write_file("agent/a.md", "ok").startswith("書き込み完了")
        assert workspace_io.read_file("agent/a.md") == "ok"
        for rel in closed + ["agent/../sub/canary.txt", str(tmp_path / "sub" / "canary.txt")]:
            for result in (
                workspace_io.read_file(rel),
                workspace_io.list_workspace(rel),
                workspace_io.edit_file_safe(rel, "append", content="x"),
                workspace_io.write_file(rel, "x"),
                workspace_io.move_file(rel, "agent/stolen.txt"),
                workspace_io.move_file("agent/a.md", rel),
                _artifact_paths([rel]),
            ):
                assert result == denied, (rel, result)
        assert all((tmp_path / rel).read_text(encoding="utf-8") == "CANARY" for rel in closed)
        assert workspace_io.list_workspace("sub") == denied
        for path in ("", ".", "./", "agent/..", "agent"):
            assert workspace_io.list_workspace(path).replace("\\", "/") == "agent/a.md", path
        assert _artifact_paths(["agent/a.md"]) == ["agent/a.md"]
        assert workspace_io.move_file("agent/a.md", "agent/b.md").startswith("Moved")
        # agent/ の中から外へ出るリンクは、名前も中身も見せない
        try:
            (tmp_path / "agent" / "link").symlink_to(tmp_path / "sub", target_is_directory=True)
        except OSError:  # Windows で権限が無いときはジャンクションにする
            import _winapi

            _winapi.CreateJunction(str(tmp_path / "sub"), str(tmp_path / "agent" / "link"))
        assert workspace_io.list_workspace().replace("\\", "/") == "agent/b.md"
        assert workspace_io.read_file("agent/link/canary.txt") == denied
    finally:
        run_agent.reset(token)
    assert "CANARY" in workspace_io.read_file("USER.md")
    assert "sub" in workspace_io.list_workspace()


@pytest.mark.parametrize("tool", ["search_memory", "manage_state", "notes_read", "notes_search", "notes_append", "calendar_events",
                                  "gmail__list_messages", "timer_list", "sandbox_run", "page_publish", "trash_file", "some_future_tool"])
def test_policy_denies_private_tools_for_agent(tool):
    st = run_source.set("job")
    try:
        token = run_agent.set("claude-code")
        try:
            assert decide(tool, {}).verdict == DENY
            assert "other agents" in decide(tool, {}).message
        finally:
            run_agent.reset(token)
    finally:
        run_source.reset(st)


def test_policy_keeps_job_tools_for_agent():
    st = run_source.set("job")
    token = run_agent.set("claude-code")
    try:
        for tool in ("finish", "task_update", "write_file", "read_file"):
            assert decide(tool, {}).verdict == ALLOW, tool
        assert decide("bash", {"command": "ls"}).verdict == DENY  # 自律と同じく、ホストでの実行は拒否
    finally:
        run_agent.reset(token)
        run_source.reset(st)


def test_old_mcp_runs_stay_restricted():
    from ancilla_bot.core import daemon
    from ancilla_bot.core.conversation import CHANNELS
    from ancilla_bot.core.run_context import is_autonomous

    assert "mcp" not in CHANNELS
    assert not daemon._resumable({"source": "mcp"})  # 依頼元を復元できない Run は再開しない
    st = run_source.set("mcp")
    try:
        assert is_autonomous() and current_source() == "agent"
    finally:
        run_source.reset(st)


TOOLS = ["job_create", "job_list", "job_get", "job_claim", "job_update", "job_cancel", "thread_list", "thread_read", "thread_post"]


def _tool(name, use_env=True):
    return mcp_server.create_ancilla_mcp_server(use_env=use_env)._tool_manager.get_tool(name).fn


def _ctx(headers=None):
    return SimpleNamespace(headers=headers or {})


def test_mcp_stdio_sends_env_token(api, monkeypatch):
    monkeypatch.setattr(mcp_server, "core_url", lambda: api)
    monkeypatch.setenv("ANCILLA_TOKEN", tokens.create_api_token("claude-code", "agent"))
    out = _tool("job_create")("調べて", _ctx())
    jid = json.loads(out)["id"]
    assert db.get_user_task(jid)["owner"] == "agent:claude-code"
    assert '"調べて"' in _tool("job_list")(_ctx()) and '"調べて"' in _tool("job_get")(jid, _ctx())
    assert '"ok": true' in _tool("job_cancel")(jid, _ctx())
    tid = json.loads(_tool("thread_post")("やあ", _ctx()))["thread"]
    assert '"やあ"' in _tool("thread_read")(tid, _ctx()) and f'"id": {tid}' in _tool("thread_list")(_ctx())
    with pytest.raises(ToolError, match="仕事がありません"):
        _tool("job_get")(jid + 50, _ctx())


def test_mcp_stdio_authorization_header(monkeypatch):
    seen = {}

    def fake(method, url, headers=None, json=None, timeout=None):
        seen.update(method=method, url=url, headers=headers, json=json)
        return httpx.Response(200, json={"jobs": []})

    monkeypatch.setattr(mcp_server.httpx, "request", fake)
    monkeypatch.setattr(mcp_server, "core_url", lambda: "http://core")
    monkeypatch.setenv("ANCILLA_TOKEN", "tok123")
    _tool("job_list")(_ctx())
    assert seen["headers"] == {"Authorization": "Bearer tok123"} and seen["url"] == "http://core/api/v1/agent/jobs"


def test_mcp_http_forwards_incoming_header_and_ignores_env(monkeypatch):
    seen = []
    monkeypatch.setattr(mcp_server.httpx, "request", lambda *a, **k: seen.append(k["headers"]) or httpx.Response(200, json={}))
    monkeypatch.setattr(mcp_server, "core_url", lambda: "http://core")
    monkeypatch.setenv("ANCILLA_TOKEN", "from-env")
    _tool("job_list", use_env=False)(_ctx({"authorization": "Bearer from-header"}))
    assert seen == [{"Authorization": "Bearer from-header"}]
    with pytest.raises(ToolError, match="ancilla api token create"):
        _tool("job_list", use_env=False)(_ctx())  # Core の環境変数のトークンを、認証なしの要求に使わない


def test_mcp_missing_or_bad_token(api, monkeypatch):
    monkeypatch.setattr(mcp_server, "core_url", lambda: api)
    monkeypatch.delenv("ANCILLA_TOKEN", raising=False)
    with pytest.raises(ToolError, match=r"ancilla api token create <名前> --role agent"):
        _tool("job_list")(_ctx())
    monkeypatch.setenv("ANCILLA_TOKEN", "nope")
    with pytest.raises(ToolError, match="agent ロール"):
        _tool("job_list")(_ctx())
    monkeypatch.setenv("ANCILLA_TOKEN", tokens.create_api_token("op", "operate"))
    with pytest.raises(ToolError, match="agent ロール"):
        _tool("job_list")(_ctx())


def test_mcp_tools_listed():
    names = [t.name for t in mcp_server.create_ancilla_mcp_server()._tool_manager.list_tools()]
    assert names == TOOLS


def test_mcp_client_end_to_end(api, monkeypatch):
    """本物の mcp クライアント2つが Streamable HTTP で、自分のトークンを使って仕事を渡し合う。"""
    import asyncio
    import socket

    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    monkeypatch.setattr(mcp_server, "core_url", lambda: api)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    tok = {n: tokens.create_api_token(n, "agent") for n in ("agent-a", "agent-b")}

    async def run():
        import uvicorn

        app = mcp_server.create_ancilla_mcp_server().streamable_http_app(**mcp_server.http_options("127.0.0.1"))
        srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
        serving = asyncio.create_task(srv.serve())
        while not srv.started:
            assert not serving.done()
            await asyncio.sleep(0.01)

        async def call(who, tool, **args):
            async with httpx.AsyncClient(headers={"Authorization": "Bearer " + tok[who]}) as http:
                async with streamable_http_client(f"http://127.0.0.1:{port}/mcp", http_client=http) as streams:
                    async with ClientSession(streams[0], streams[1]) as session:
                        await session.initialize()
                        if not tool:
                            return [t.name for t in (await session.list_tools()).tools]
                        res = await session.call_tool(tool, args)
                        assert not res.is_error, res.content
                        return json.loads(res.content[0].text)

        try:
            assert await call("agent-a", "") == TOOLS
            jid = (await call("agent-a", "job_create", content="直して", to="agent-b"))["id"]
            assert [j["id"] for j in (await call("agent-b", "job_list"))["jobs"]] == [jid]
            assert (await call("agent-b", "job_claim", id=jid))["claimed_by"] == "agent-b"
            await call("agent-b", "job_update", id=jid, progress="半分")
            await call("agent-b", "job_update", id=jid, status="completed", result="できた")
            got = await call("agent-a", "job_get", id=jid)
            assert (got["status"], got["progress"], got["result"]) == ("completed", "半分", "できた")
        finally:
            srv.should_exit = True
            await serving

    asyncio.run(asyncio.wait_for(run(), 30))


@pytest.mark.parametrize("public", ["", " HTTPS://Board.Example.com:443/mcp/ , other.example.com"])
def test_mcp_http_hosts_and_stateless_tool_call(api, monkeypatch, public):
    """run_http と同じ組み立てで: 公開名の確かめと、initialize なしの呼び出しと、トークン必須。"""
    from starlette.testclient import TestClient

    monkeypatch.setattr(mcp_server, "core_url", lambda: api)
    monkeypatch.setenv("ANCILLA_MCP_PUBLIC_HOST", public)
    env_token = tokens.create_api_token("core-env", "agent")
    monkeypatch.setenv("ANCILLA_TOKEN", env_token)
    token = tokens.create_api_token("agent-a", "agent")
    app = mcp_server.create_ancilla_mcp_server().streamable_http_app(**mcp_server.http_options("127.0.0.1"))

    with TestClient(app) as client:

        def call(host, tool="job_list", auth=token, origin="", **args):
            headers = {"Host": host, "Accept": "application/json, text/event-stream"}
            if auth:
                headers["Authorization"] = "Bearer " + auth
            if origin:
                headers["Origin"] = origin
            body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}}
            return client.post("/mcp", json=body, headers=headers)

        ok = call("127.0.0.1:8767")
        assert ok.status_code == 200 and ok.headers["content-type"].startswith("application/json")
        assert not ok.json()["result"].get("isError"), ok.text
        assert "mcp-session-id" not in ok.headers
        assert call("localhost:8767").status_code == 200
        assert call("other-name.example.com").status_code == 421
        for host in ("board.example.com", "board.example.com:443", "other.example.com"):
            assert call(host).status_code == (200 if public else 421), host
        origin = call("board.example.com", origin="https://board.example.com")
        assert origin.status_code == (200 if public else 421)
        assert call("127.0.0.1:8767", origin="https://other-name.example.com").status_code == 403

        no_token = call("127.0.0.1:8767", "job_create", auth="", content="x").json()["result"]
        assert no_token["isError"] and "トークンがありません" in no_token["content"][0]["text"]
        listed = call("127.0.0.1:8767", auth=env_token).json()["result"]["content"][0]["text"]
        assert json.loads(listed)["jobs"] == []  # Core のトークンでは何も作られていない
