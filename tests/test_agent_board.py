import json
import threading
from types import SimpleNamespace

import httpx
import pytest

from ancilla_bot.api import server, tokens
from ancilla_bot.autonomy import job_runner
from ancilla_bot.core.execution import AgentRuntime, ConversationBusy
from ancilla_bot.core.run_context import current_source, run_agent, run_source
from ancilla_bot.core.state import STATE
from ancilla_bot.heartbeat import db
from ancilla_bot.mcp import server as mcp_server
from ancilla_bot.memory.core import build_core_memory
from ancilla_bot.runtime import capability  # noqa: F401
from ancilla_bot.runtime.policy import ALLOW, DENY, decide
from ancilla_bot.tools import registry  # noqa: F401  ツールの登録

CHAT_CALLS: list[tuple] = []


def _chat(msg, imgs, **kw):
    CHAT_CALLS.append((msg, kw, run_agent.get()))
    if msg == "busy":
        raise ConversationBusy
    return "返事"


@pytest.fixture
def api():
    CHAT_CALLS.clear()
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
        assert httpx.post(api + "/api/v1/agent/thread", headers=h, json={"text": "x"}).status_code == 403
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
    for _ in range(19):
        assert httpx.post(api + "/api/v1/agent/jobs", headers=a, json={"content": "y"}).status_code == 201
    assert httpx.post(api + "/api/v1/agent/jobs", headers=a, json={"content": "z"}).status_code == 429
    assert httpx.post(api + "/api/v1/agent/jobs", headers=_h("agent-b"), json={"content": "z"}).status_code == 201


def test_thread_post_and_read(api):
    a = _h("agent-a")
    r = httpx.post(api + "/api/v1/agent/thread", headers=a, json={"text": "こんにちは"})
    assert r.status_code == 200 and r.json()["reply"] == "返事"
    tid = r.json()["thread_id"]
    msg, kw, who = CHAT_CALLS[-1]
    assert (msg, kw, who) == ("こんにちは", {"channel": "mcp", "thread_id": tid}, "agent-a")
    assert db.thread_for_external("mcp", "agent-a", "x")[0]["id"] == tid
    assert httpx.post(api + "/api/v1/agent/thread", headers=a, json={"text": "もう一度"}).json()["thread_id"] == tid
    b = httpx.post(api + "/api/v1/agent/thread", headers=_h("agent-b"), json={"text": "hi"}).json()
    assert b["thread_id"] != tid
    assert httpx.post(api + "/api/v1/agent/thread", headers=a, json={"text": ""}).status_code == 400
    assert httpx.post(api + "/api/v1/agent/thread", headers=a, json={"text": "busy"}).status_code == 409
    r = httpx.get(api + "/api/v1/agent/thread?after=0", headers=a).json()
    assert r == {"messages": [], "next": 0}
    assert httpx.get(api + "/api/v1/agent/thread?after=-1", headers=a).status_code == 400
    assert run_agent.get() == ""  # 依頼元はリクエストの外に漏れない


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


def test_workspace_top_level_is_closed_to_agent(tmp_path, monkeypatch):
    from ancilla_bot.tools import workspace_io

    monkeypatch.setenv("ANCILLA_WORKSPACE_DIR", str(tmp_path))
    (tmp_path / "USER.md").write_text("CANARY", encoding="utf-8")
    (tmp_path / "agent").mkdir()
    assert "CANARY" in workspace_io.read_file("USER.md")
    token = run_agent.set("claude-code")
    try:
        assert workspace_io.read_file("USER.md").startswith("Error")
        assert workspace_io.write_file("agent/a.md", "ok") and (tmp_path / "agent" / "a.md").read_text(encoding="utf-8") == "ok"
        assert workspace_io.read_file("agent/a.md") == "ok"
    finally:
        run_agent.reset(token)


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


def test_mcp_channel_is_autonomous_agent():
    from ancilla_bot.core.conversation import CHANNELS
    from ancilla_bot.core.run_context import is_autonomous

    assert CHANNELS["mcp"].approval_commands is False and CHANNELS["mcp"].detach is False
    st = run_source.set("mcp")
    try:
        assert is_autonomous() and current_source() == "agent"
    finally:
        run_source.reset(st)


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
    assert '"reply": "返事"' in _tool("thread_post")("やあ", _ctx())
    assert '"next": 0' in _tool("thread_read")(_ctx())
    with pytest.raises(ValueError, match="見つかりません|not found"):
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
    with pytest.raises(ValueError, match="ancilla api token create"):
        _tool("job_list", use_env=False)(_ctx())  # Core の環境変数のトークンを、認証なしの要求に使わない


def test_mcp_missing_or_bad_token(api, monkeypatch):
    monkeypatch.setattr(mcp_server, "core_url", lambda: api)
    monkeypatch.delenv("ANCILLA_TOKEN", raising=False)
    with pytest.raises(ValueError, match=r"ancilla api token create <名前> --role agent"):
        _tool("job_list")(_ctx())
    monkeypatch.setenv("ANCILLA_TOKEN", "nope")
    with pytest.raises(ValueError, match="agent ロール"):
        _tool("job_list")(_ctx())
    monkeypatch.setenv("ANCILLA_TOKEN", tokens.create_api_token("op", "operate"))
    with pytest.raises(ValueError, match="agent ロール"):
        _tool("job_list")(_ctx())


def test_mcp_tools_listed():
    names = [t.name for t in mcp_server.create_ancilla_mcp_server()._tool_manager.list_tools()]
    assert names == ["job_create", "job_list", "job_get", "job_cancel", "thread_post", "thread_read"]
