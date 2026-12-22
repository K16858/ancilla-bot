import json
import threading

import httpx
import pytest

from ancilla_bot import settings
from ancilla_bot.api import server
from ancilla_bot.heartbeat import db
from ancilla_bot.api import tokens
from ancilla_bot.homelab import store
from ancilla_bot.mcp.config import load_mcp_config


@pytest.fixture
def api():
    srv = server.make_server("127.0.0.1", 0, lambda m, i, **kw: "x")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    h = lambda n, role: {"Authorization": f"Bearer {tokens.create_api_token(n, role)}"}  # noqa: E731
    yield base, h("reader", "read"), h("op", "operate")
    srv.shutdown()
    srv.server_close()


@pytest.fixture
def mcp_file(tmp_path, monkeypatch):
    p = tmp_path / "mcp.json"
    p.write_text(json.dumps({"keep": 1, "mcpServers": {
        "a": {"command": "x", "args": ["1"], "env": {"K": "v"}},
        "b": {"url": "http://localhost:1/mcp"},
    }}), encoding="utf-8")
    monkeypatch.setenv("ANCILLA_MCP_CONFIG", str(p))
    return p


def audit():
    db.ensure_schema()
    with db._conn() as c:
        return [r[0] for r in c.execute("SELECT args_summary FROM audit_log WHERE tool_name='connections' ORDER BY id")]


def seed():
    db.ensure_schema()
    with db._conn() as c:
        c.execute("INSERT INTO agent_runs (id, status, source, user_input, created_at, updated_at) VALUES ('r1','done','heartbeat','x','2026-01-01 00:00:00','2026-01-01 00:00:00')")
        c.execute("INSERT INTO agent_run_steps (run_id, turn_index, status, action, action_input_json, created_at) VALUES ('r1',0,'ok','web_fetch',?,'2026-01-01 10:00:00')", (json.dumps({"q": "あ" * 300}, ensure_ascii=False),))
        c.execute("INSERT INTO agent_run_steps (run_id, turn_index, status, action, created_at) VALUES ('r1',1,'ok',NULL,'2026-01-01 11:00:00')")
        c.execute("INSERT INTO pending_approvals (run_id, tool_name, args_json, status, turn_index, step_id, messages_json, created_at, resolved_at, resolved_by) VALUES ('r1','bash','{}','approved',0,1,'[]','2026-01-01 08:00:00','2026-01-01 12:00:00','webui:op')")
        c.execute("INSERT INTO audit_log (tool_name, args_summary, created_at) VALUES ('api.settings','NAME','2026-01-01 13:00:00')")
    store.list_nodes()  # action_log を作る
    with db._conn() as c:
        c.execute("INSERT INTO action_log (requested_by, decision, action, target, started_at) VALUES ('autoheal','auto','restart','svc','2026-01-01 14:00:00')")


def test_activity_merge_filter_order_limit(api):
    base, r, _ = api
    seed()
    d = httpx.get(base + "/api/v1/activity", headers=r).json()
    assert [x["kind"] for x in d] == ["homelab", "change", "approval", "tool"]  # 新しい順。ツールの無い step は出ない
    tool = d[3]
    assert tool["source"] == "heartbeat" and tool["name"] == "web_fetch" and tool["status"] == "ok" and len(tool["summary"]) == 200
    assert d[2]["summary"] == "webui:op" and d[2]["status"] == "approved" and d[2]["at"] == "2026-01-01T12:00:00"
    assert d[1]["name"] == "api.settings" and d[0]["name"] == "restart" and d[0]["status"] == "auto"
    for k in ("tool", "approval", "change", "homelab"):
        assert [x["kind"] for x in httpx.get(f"{base}/api/v1/activity?kind={k}", headers=r).json()] == [k]
    assert len(httpx.get(base + "/api/v1/activity?limit=2", headers=r).json()) == 2
    assert len(httpx.get(base + "/api/v1/activity?limit=99999", headers=r).json()) == 4  # 上限 500 に丸める
    assert httpx.get(base + "/api/v1/activity?kind=zz", headers=r).status_code == 400


def test_mcp_disable_enable(api, mcp_file):
    base, _, o = api
    assert {s.name for s in load_mcp_config()} == {"a", "b"}
    d = httpx.post(base + "/api/v1/connections/mcp/a/disable", headers=o).json()
    assert d["restart_required"] is True
    j = json.loads(mcp_file.read_text(encoding="utf-8"))
    assert j["keep"] == 1 and j["mcpServers"]["a"] == {"command": "x", "args": ["1"], "env": {"K": "v"}, "disabled": True}
    assert j["mcpServers"]["b"] == {"url": "http://localhost:1/mcp"}
    assert [s.name for s in load_mcp_config()] == ["b"]
    assert httpx.post(base + "/api/v1/connections/mcp/a/enable", headers=o).status_code == 200
    assert "disabled" not in json.loads(mcp_file.read_text(encoding="utf-8"))["mcpServers"]["a"]
    assert httpx.post(base + "/api/v1/connections/mcp/zz/disable", headers=o).status_code == 404
    assert audit() == ["disable mcp a", "enable mcp a"]


def test_node_revoke(api):
    base, _, o = api
    store.issue_token("h1")
    assert httpx.post(base + "/api/v1/connections/nodes/h1/revoke", headers=o).status_code == 200
    assert store.verify_token("x") is None and not store.is_active("h1")
    assert httpx.post(base + "/api/v1/connections/nodes/h1/revoke", headers=o).status_code == 404
    assert audit() == ["revoke node h1"]


def test_connections_list_hides_secrets(api, mcp_file):
    base, r, o = api
    store.issue_token("h1")
    d = httpx.get(base + "/api/v1/connections", headers=o).json()
    assert d["mcp"] == [
        {"name": "a", "transport": "stdio", "disabled": False, "access": "write", "secret_keys": ["K"]},
        {"name": "b", "transport": "http", "disabled": False, "access": "write", "secret_keys": []}]
    assert [n["host_id"] for n in d["nodes"]] == ["h1"]
    assert {t["name"] for t in d["tokens"]} == {"reader", "op"}
    assert "token_hash" not in json.dumps(d)
    assert "tokens" not in httpx.get(base + "/api/v1/connections", headers=r).json()


def test_token_revoke(api):
    base, _, o = api
    tokens.create_api_token("other", "read")
    assert httpx.delete(base + "/api/v1/connections/tokens/op", headers=o).status_code == 409
    assert httpx.delete(base + "/api/v1/connections/tokens/other", headers=o).status_code == 200
    assert httpx.delete(base + "/api/v1/connections/tokens/other", headers=o).status_code == 404
    assert audit() == ["revoke token other"]


def test_read_token_forbidden(api):
    base, r, _ = api
    for method, path in [("POST", "/connections/mcp/a/disable"), ("POST", "/connections/mcp/a/enable"),
                         ("POST", "/connections/mcp"), ("DELETE", "/connections/mcp/a"),
                         ("POST", "/connections/nodes/h1/revoke"), ("DELETE", "/connections/tokens/op")]:
        assert httpx.request(method, base + "/api/v1" + path, headers=r).status_code == 403
        assert httpx.request(method, base + "/api/v1" + path).status_code == 401
    assert audit() == []
