"""コネクタ（MCP サーバー）の追加・削除・読み直し・読むだけモード。本物のサーバーは起動せず、_serve を差し替える。"""

import asyncio
import json
import threading
from types import SimpleNamespace

import httpx
import pytest
from mcp import types

from ancilla_bot import vault
from ancilla_bot.api import connections_api, server, tokens
from ancilla_bot.core.run_context import run_source
from ancilla_bot.heartbeat import db
from ancilla_bot.mcp import bridge
from ancilla_bot.mcp.config import HttpServerConfig, StdioServerConfig, load_mcp_config
from ancilla_bot.mcp.manager import McpManager
from ancilla_bot.runtime.policy import DENY, REQUIRE_APPROVAL, decide
from ancilla_bot.tools.spec import TOOL_EFFECTS, TOOL_REGISTRY


def _tool(name, read_only=None):
    ann = types.ToolAnnotations(readOnlyHint=read_only) if read_only is not None else None
    return types.Tool(name=name, inputSchema={"type": "object"}, annotations=ann)


TOOLS = [_tool("search", True), _tool("post"), _tool("peek", False)]


@pytest.fixture
def mgr(monkeypatch, tmp_path):
    """本物の McpManager（ループ・reload も本物）。接続だけ偽物で、起動と停止を記録する。"""
    log = {"start": [], "stop": []}

    async def fake_serve(self, cfg, done):
        if cfg.name == "broken":
            self._errors[cfg.name] = "boom"
            done.set()
            return
        rt = SimpleNamespace(name=cfg.name, tools=TOOLS, instructions=None, stop=asyncio.Event())
        with self._lock:
            self._servers[cfg.name] = rt
        log["start"].append(cfg.name)
        bridge.sync_registry_from_manager(self)
        done.set()
        try:
            await rt.stop.wait()
        finally:
            with self._lock:
                self._servers.pop(cfg.name, None)
            log["stop"].append(cfg.name)
            bridge.sync_registry_from_manager(self)

    monkeypatch.setattr(McpManager, "_serve", fake_serve)
    m = McpManager()
    m.log = log
    monkeypatch.setattr(connections_api, "get_manager", lambda: m)
    monkeypatch.setattr(bridge, "get_manager", lambda: m)
    p = tmp_path / "mcp.json"
    monkeypatch.setenv("ANCILLA_MCP_CONFIG", str(p))
    yield m
    m.shutdown()
    bridge.sync_registry_from_manager(m)  # 残ったツールを消す


def _names(prefix):
    return sorted(n for n in TOOL_REGISTRY if n.startswith(prefix + "__"))


def test_concurrent_reload_starts_each_server_once(mgr):
    cfgs = [StdioServerConfig("a", "x")]
    ts = [threading.Thread(target=mgr.reload, args=(cfgs,)) for _ in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(10)
    assert mgr.log["start"] == ["a"] and mgr.list_server_names() == ["a"]


def test_reload_touches_only_what_changed(mgr):
    a, b = StdioServerConfig("a", "x"), HttpServerConfig("b", "http://h/mcp")
    mgr.start([a, b])
    assert _names("a") == ["a__peek", "a__post", "a__search"]
    assert _names("b")
    mgr.log["start"].clear()
    mgr.reload([a, HttpServerConfig("b", "http://h/other"), StdioServerConfig("c", "y")])
    assert sorted(mgr.log["start"]) == ["b", "c"]  # a はそのまま
    assert mgr.log["stop"] == ["b"]
    assert _names("c")
    mgr.reload([StdioServerConfig("c", "y")])
    assert mgr.log["stop"] == ["b", "a", "b"]  # 変えた b（1回目）→ 外した a, b
    assert _names("a") == [] and _names("b") == [] and _names("c")  # 外したサーバーの道具は消える
    assert mgr.reload([StdioServerConfig("broken", "z")]) == {"broken": "boom"}


def test_read_access_hides_non_read_only(mgr):
    mgr.reload([StdioServerConfig("ro", "x", access="read"), StdioServerConfig("rw", "x")])
    assert _names("ro") == ["ro__search"]  # 注釈なし・readOnlyHint=False は出さない
    assert TOOL_EFFECTS["ro__search"][0] == "external_read"
    assert _names("rw") == ["rw__peek", "rw__post", "rw__search"]
    assert TOOL_EFFECTS["rw__post"][0] == "external_write"
    mgr.reload([StdioServerConfig("ro", "x", access="read", tool_risks={"post": "external_read"}), StdioServerConfig("rw", "x")])
    assert "ro__post" in TOOL_REGISTRY and "ro__peek" not in TOOL_REGISTRY


def test_access_config_default_and_invalid(tmp_path):
    p = tmp_path / "m.json"
    p.write_text(json.dumps({"mcpServers": {
        "a": {"command": "x"}, "b": {"command": "x", "access": "read"}, "c": {"url": "http://h/", "access": "oops"}}}), encoding="utf-8")
    assert {s.name: s.access for s in load_mcp_config(p)} == {"a": "write", "b": "read", "c": "read"}


@pytest.fixture
def api():
    srv = server.make_server("127.0.0.1", 0, lambda m, i, **kw: "x")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    yield base, {"Authorization": f"Bearer {tokens.create_api_token('op', 'operate')}"}
    srv.shutdown()
    srv.server_close()


def _audit():
    db.ensure_schema()
    with db._conn() as c:
        return [r[0] for r in c.execute("SELECT args_summary FROM audit_log WHERE tool_name='connections' ORDER BY id")]


def _file(tmp_path):
    return json.loads((tmp_path / "mcp.json").read_text(encoding="utf-8"))


def test_add_remove_via_api(api, mgr, tmp_path):
    base, o = api
    mgr.start([])  # 起動済み = live で反映される
    (tmp_path / "mcp.json").write_text(json.dumps({"keep": 1, "mcpServers": {"old": {"command": "q"}}}), encoding="utf-8")
    mgr.reload()
    r = httpx.post(base + "/api/v1/connections/mcp", headers=o, json={
        "name": "gh", "transport": "stdio", "command": "npx", "args": ["-y", "srv"], "access": "read",
        "env": {"TOKEN": "s3cret"}})
    d = r.json()
    assert r.status_code == 200 and d["tools"] == ["gh__search"] and d["restart_required"] is False
    assert "s3cret" not in r.text
    f = _file(tmp_path)
    assert f["keep"] == 1 and f["mcpServers"]["old"] == {"command": "q"}
    assert f["mcpServers"]["gh"] == {"command": "npx", "args": ["-y", "srv"], "access": "read", "env": {"TOKEN": "vault:mcp-gh-token"}}  # 平文は mcp.json に置かない
    assert "s3cret" not in (tmp_path / "mcp.json").read_text(encoding="utf-8")
    assert vault.resolve("mcp-gh-token", "mcp:gh") == "s3cret" and vault.resolve("mcp-gh-token", "mcp:other") is None
    lst = httpx.get(base + "/api/v1/connections", headers=o)
    assert "s3cret" not in lst.text
    gh = next(s for s in lst.json()["mcp"] if s["name"] == "gh")
    assert gh["access"] == "read" and gh["secret_keys"] == ["TOKEN"]
    assert httpx.post(base + "/api/v1/connections/mcp", headers=o, json={"name": "gh", "transport": "http", "url": "http://x/"}).status_code == 409
    assert httpx.delete(base + "/api/v1/connections/mcp/gh", headers=o).status_code == 200
    assert "gh" not in _file(tmp_path)["mcpServers"] and _names("gh") == []
    assert vault.list_items() == []  # 参照していた項目も消える
    assert httpx.delete(base + "/api/v1/connections/mcp/gh", headers=o).status_code == 404
    assert _audit() == ["add mcp gh access=read", "remove mcp gh access=read"]


def test_add_creates_file_and_validates(api, mgr, tmp_path):
    base, o = api
    post = lambda **b: httpx.post(base + "/api/v1/connections/mcp", headers=o, json=b)  # noqa: E731
    for bad in [
        {"name": "Bad Name", "transport": "http", "url": "http://x/"},
        {"name": "a__b", "transport": "http", "url": "http://x/"},
        {"name": "ok", "transport": "ftp"},
        {"name": "ok", "transport": "stdio"},
        {"name": "ok", "transport": "stdio", "command": "x", "args": "no"},
        {"name": "ok", "transport": "http", "url": "file:///etc"},
        {"name": "ok", "transport": "http", "url": "http://x/", "command": "x"},
        {"name": "ok", "transport": "http", "url": "http://x/", "env": {"K": "v"}},
        {"name": "ok", "transport": "http", "url": "http://x/", "access": "admin"},
    ]:
        assert post(**bad).status_code == 400, bad
    assert not (tmp_path / "mcp.json").exists()
    r = post(name="web", transport="http", url="http://x/mcp", headers={"Authorization": "Bearer z"})
    assert r.status_code == 200 and r.json()["restart_required"] is True  # マネージャ未起動なら再起動で反映
    assert _file(tmp_path)["mcpServers"]["web"] == {"url": "http://x/mcp", "access": "read", "headers": {"Authorization": "vault:mcp-web-authorization"}}


def test_secrets_only_from_core_machine(api, mgr, tmp_path):
    base, o = api
    body = {"name": "gh", "transport": "stdio", "command": "x", "env": {"K": "v"}}
    r = httpx.post(base + "/api/v1/connections/mcp", headers={**o, "X-Forwarded-For": "203.0.113.5"}, json=body)
    assert r.status_code == 400 and "Core" in r.json()["error"]
    assert connections_api.add_mcp(body, local=False)[0] == 400
    assert not (tmp_path / "mcp.json").exists()
    # stdio は Core のマシンでプログラムを動かすので、秘密が無くても遠隔からは足せない
    assert connections_api.add_mcp({k: v for k, v in body.items() if k != "env"}, local=False)[0] == 400
    assert not (tmp_path / "mcp.json").exists()
    # http で秘密なしなら遠隔でも足せる。承認を通った提案（allow_stdio）は stdio も足せる
    assert connections_api.add_mcp({"name": "web", "transport": "http", "url": "http://x/mcp"}, local=False)[0] == 200
    assert connections_api.add_mcp({"name": "gh", "transport": "stdio", "command": "x"}, local=False, allow_stdio=True)[0] == 200


def test_plain_values_stay_in_mcp_json_and_are_not_scrubbed(api, mgr, tmp_path):
    base, o = api
    body = {"name": "app", "transport": "stdio", "command": "x", "env": {"TOKEN": "s3cret-tok"}, "plain": {"LOG_LEVEL": "info", "READ_ONLY": "true"}}
    assert connections_api.add_mcp({**body, "name": "far"}, local=False)[0] == 400  # 設定の値も Core のマシンからだけ
    assert connections_api.add_mcp({**body, "plain": {"TOKEN": "x"}}, local=True)[0] == 400  # 資格情報と同じキー
    assert connections_api.add_mcp({**body, "plain": ["no"]}, local=True)[0] == 400
    assert connections_api.add_mcp(body, local=True)[0] == 200
    env = _file(tmp_path)["mcpServers"]["app"]["env"]
    assert env == {"LOG_LEVEL": "info", "READ_ONLY": "true", "TOKEN": "vault:mcp-app-token"}
    assert mgr._resolve_refs("app", env) == {"LOG_LEVEL": "info", "READ_ONLY": "true", "TOKEN": "s3cret-tok"}
    # 秘密でない値は伏せ字の対象にならない（ほかのコネクタのふつうの結果を壊さない）
    assert vault.scrub("information: true, token s3cret-tok") == "information: true, token ***"


def test_vault_names_never_overwrite_and_partial_failure_leaves_nothing(api, mgr, tmp_path, monkeypatch):
    assert connections_api.add_mcp({"name": "foo", "transport": "http", "url": "http://x/", "headers": {"X-Api-Key": "one-secret"}}, local=True)[0] == 200
    r = connections_api.add_mcp({"name": "foo-x", "transport": "http", "url": "http://y/", "headers": {"Api-Key": "two-secret"}}, local=True)
    assert r[0] == 409 and "mcp-foo-x-api-key" in r[1]["error"]  # foo の X-Api-Key と同じ名前になる
    assert vault.resolve("mcp-foo-x-api-key", "mcp:foo") == "one-secret"  # foo の値は上書きされない
    assert "foo-x" not in _file(tmp_path)["mcpServers"]

    real_put, calls = vault.put, []

    def flaky_put(*a, **kw):
        calls.append(a[0])
        if len(calls) == 2:
            raise vault.VaultError("だめ")
        return real_put(*a, **kw)

    monkeypatch.setattr(vault, "put", flaky_put)
    r = connections_api.add_mcp({"name": "bar", "transport": "stdio", "command": "x", "env": {"A": "aaaa1", "B": "bbbb2"}}, local=True)
    assert r[0] == 400 and len(calls) == 2
    assert [i["name"] for i in vault.list_items()] == ["mcp-foo-x-api-key"]  # bar の 1 つ目も残らない
    assert "bar" not in _file(tmp_path)["mcpServers"]


def test_remove_keeps_items_the_user_made(api, mgr, tmp_path):
    vault.put("my-token", "mine-secret", "自分で入れた", ["mcp:gh"])
    assert connections_api.add_mcp({"name": "gh", "transport": "stdio", "command": "x", "plain": {"GH_TOKEN": "vault:my-token"},
                                    "env": {"OTHER": "other-secret"}}, local=True)[0] == 200
    assert mgr._resolve_refs("gh", _file(tmp_path)["mcpServers"]["gh"]["env"])["GH_TOKEN"] == "mine-secret"
    assert connections_api.remove_mcp("gh")[0] == 200
    assert [i["name"] for i in vault.list_items()] == ["my-token"]  # コネクタのために作った mcp-gh-other だけ消える


def test_disable_enable_reload_live(api, mgr, tmp_path):
    base, o = api
    (tmp_path / "mcp.json").write_text(json.dumps({"mcpServers": {"a": {"command": "x"}}}), encoding="utf-8")
    mgr.start()
    assert _names("a")
    d = httpx.post(base + "/api/v1/connections/mcp/a/disable", headers=o).json()
    assert d["restart_required"] is False and _names("a") == []
    httpx.post(base + "/api/v1/connections/mcp/a/enable", headers=o)
    assert _names("a")


def test_connector_propose_needs_approval_and_adds_without_secrets(mgr, tmp_path, monkeypatch):
    from ancilla_bot.core.run_context import read_external

    args = {"name": "gh", "transport": "stdio", "command": "npx", "access": "write"}
    tok = run_source.set("user")
    try:
        # stdio は Core のマシンでプログラムを動かすので、おまかせでも、外を読んだ後でも、毎回カード
        for mode in ("careful", "standard", "auto"):
            monkeypatch.setenv("ANCILLA_APPROVAL_MODE", mode)
            assert decide("connector_propose", args).verdict == REQUIRE_APPROVAL, mode
            rtok = read_external.set(True)
            try:
                assert decide("connector_propose", args).verdict == REQUIRE_APPROVAL, mode
            finally:
                read_external.reset(rtok)
        monkeypatch.delenv("ANCILLA_APPROVAL_MODE")
    finally:
        run_source.reset(tok)
    tok = run_source.set("heartbeat")
    try:
        assert decide("connector_propose", args).verdict == DENY
    finally:
        run_source.reset(tok)
    fn = TOOL_REGISTRY["connector_propose"]
    assert fn(**args, env={"K": "v"}).startswith("Error")  # 資格情報は受けない
    assert not (tmp_path / "mcp.json").exists()
    out = fn(**args)  # 承認後に動く
    assert "Added connector 'gh'" in out and "WebUI" in out
    assert _file(tmp_path)["mcpServers"]["gh"] == {"command": "npx", "args": [], "access": "write"}
    assert _audit() == ["add mcp gh access=write"]


def test_slow_old_server_never_drops_its_replacement():
    from ancilla_bot.mcp.config import StdioServerConfig

    m = McpManager()
    cfg = StdioServerConfig(name="gh", command="x")
    newer = SimpleNamespace(name="gh", tools=[], stop=asyncio.Event())

    async def opened_late(stack, config):  # 古い接続が終わる前に、同じ名前の新しいサーバーが入った
        with m._lock:
            m._servers["gh"] = newer
        raise OSError("old one closed")

    m._open_transport = opened_late
    asyncio.run(m._serve(cfg, threading.Event()))
    assert m._servers["gh"] is newer  # 古い方の後始末で新しい方を外さない

    m._ensure_loop()
    try:
        never = asyncio.run_coroutine_threadsafe(asyncio.sleep(3600), m._loop)
        m._tasks["gh"] = never
        m._stop_one("gh", timeout=0.1)  # 閉じきらなくても
        assert "gh" not in m._servers  # 止めると決めた時点で道具の一覧から外れる
        never.cancel()
    finally:
        m.shutdown()
