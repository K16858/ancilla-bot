"""保管庫: 暗号化・送り先の縛り・監査・API の権限・値がどこにも漏れないこと。"""

import json
import os
import secrets
import sqlite3
import threading
from contextlib import closing
from types import SimpleNamespace

import httpx
import pytest
from loguru import logger

from ancilla_bot import settings, vault
from ancilla_bot.api import connections_api, server, tokens
from ancilla_bot.heartbeat import db
from ancilla_bot.mcp import bridge
from ancilla_bot.mcp.config import HttpServerConfig
from ancilla_bot.mcp.manager import McpManager


def _audit():
    with closing(db._conn()) as c:
        return [r[0] for r in c.execute("SELECT args_summary FROM audit_log WHERE tool_name='vault' ORDER BY id")]


def test_round_trip_and_destinations():
    vault.put("api-key", "abc123456", "天気", ["https://Example.com/", "mcp:wx"])
    assert vault.resolve("api-key", "https://example.com", run_id="r1") == "abc123456"
    assert vault.resolve("api-key", "HTTPS://EXAMPLE.COM/") == "abc123456"  # 書き方の違いはそろえる
    assert vault.resolve("api-key", "https://evil.example") is None
    assert vault.resolve("nothing", "mcp:wx") is None
    log = _audit()
    assert "use api-key -> https://example.com run=r1" in log
    assert "refused api-key -> https://evil.example" in log and "refused nothing -> mcp:wx" in log
    assert not any("abc123456" in x for x in log)
    [item] = vault.list_items()
    assert item["destinations"] == ["https://example.com", "mcp:wx"] and item["used_at"] and "value" not in item


def test_delete_is_immediate_and_validation():
    vault.put("k", "valuevalue", "", ["mcp:a"])
    assert vault.delete("k") and vault.resolve("k", "mcp:a") is None and not vault.delete("k")
    for bad in [("Bad Name", "v", ["mcp:a"]), ("k", "", ["mcp:a"]), ("k", "v", []), ("k", "v", ["nocolon"]), ("k", "x" * 9000, ["mcp:a"])]:
        with pytest.raises(vault.VaultError):
            vault.put(bad[0], bad[1], "", bad[2])


@pytest.mark.skipif(os.name == "nt", reason="POSIX のファイル権限")
def test_key_file_mode_0600():
    vault.put("k", "valuevalue", "", ["mcp:a"])
    assert vault.key_path().stat().st_mode & 0o777 == 0o600


def test_missing_or_wrong_key_never_makes_a_new_one():
    vault.put("k", "valuevalue", "", ["mcp:a"])
    key = vault.key_path().read_bytes()
    vault.key_path().unlink()
    for call in (lambda: vault.resolve("k", "mcp:a"), lambda: vault.put("k2", "v", "", ["mcp:a"])):
        with pytest.raises(vault.VaultError, match="鍵"):
            call()
    assert not vault.key_path().exists()
    vault.key_path().write_bytes(b"")  # 空のままでも作り直さない
    with pytest.raises(vault.VaultError):
        vault.put("k2", "v", "", ["mcp:a"])
    from cryptography.fernet import Fernet

    vault.key_path().write_bytes(Fernet.generate_key())  # 別の鍵
    with pytest.raises(vault.VaultError, match="合いません"):
        vault.resolve("k", "mcp:a")
    vault.key_path().write_bytes(key)
    assert vault.resolve("k", "mcp:a") == "valuevalue"


def test_scrub():
    vault.put("k", "s3cret-value", "", ["mcp:a"])
    assert vault.scrub("x s3cret-value y") == "x s3cret-value y"  # 取り出す前は何もしない
    vault.resolve("k", "mcp:a")
    assert vault.scrub("Bearer s3cret-value!") == "Bearer ***!"


@pytest.fixture
def api():
    srv = server.make_server("127.0.0.1", 0, lambda m, i, **kw: "x")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    h = lambda n, role: {"Authorization": f"Bearer {tokens.create_api_token(n, role)}"}  # noqa: E731
    yield f"http://127.0.0.1:{srv.server_address[1]}/api/v1/vault", h("op", "operate"), h("rd", "read"), h("ag", "agent")
    srv.shutdown()
    srv.server_close()


def test_api_permissions(api):
    url, op, rd, ag = api
    body = {"name": "k", "value": "valuevalue", "purpose": "p", "destinations": ["mcp:a"]}
    assert httpx.post(url, headers={**op, "X-Forwarded-For": "203.0.113.5"}, json=body).status_code == 403
    assert httpx.post(url, headers=rd, json=body).status_code == 403
    assert httpx.post(url, headers=ag, json=body).status_code == 403
    assert httpx.post(url, json=body).status_code == 401
    assert vault.list_items() == []
    r = httpx.post(url, headers=op, json=body)
    assert r.status_code == 200 and "valuevalue" not in r.text
    assert httpx.post(url, headers=op, json={**body, "destinations": []}).status_code == 400
    for h in (rd, ag, {}):
        assert httpx.get(url, headers=h).status_code in (401, 403)
        assert httpx.delete(url + "/k", headers=h).status_code in (401, 403)
    lst = httpx.get(url, headers=op)
    assert lst.status_code == 200 and lst.json()[0]["name"] == "k" and "valuevalue" not in lst.text
    assert httpx.delete(url + "/k", headers=op).status_code == 200
    assert vault.resolve("k", "mcp:a") is None
    assert httpx.delete(url + "/k", headers=op).status_code == 404


def test_connector_reference_resolved_only_for_its_server(monkeypatch):
    vault.put("mcp-gh-token", "tok-123456", "", ["mcp:gh"])
    mgr = McpManager()
    assert mgr._resolve_refs("gh", {"A": "vault:mcp-gh-token", "B": "plain"}) == {"A": "tok-123456", "B": "plain"}
    with pytest.raises(RuntimeError, match="mcp-gh-token") as e:
        mgr._resolve_refs("other", {"A": "vault:mcp-gh-token"})
    assert "tok-123456" not in str(e.value)
    with pytest.raises(RuntimeError, match="nope"):
        mgr._resolve_refs("gh", {"A": "vault:nope"})


def test_canary_never_leaks(api, monkeypatch, tmp_path):
    monkeypatch.setenv("ANCILLA_MCP_CONFIG", str(tmp_path / "mcp.json"))
    canary_env, canary_hdr = ("CANARY-" + secrets.token_hex(12) for _ in range(2))
    logs: list[str] = []
    sink = logger.add(logs.append, level="TRACE")
    try:
        assert connections_api.add_mcp({"name": "one", "transport": "stdio", "command": "x", "env": {"API_KEY": canary_env}}, local=True)[0] == 200
        assert connections_api.add_mcp({"name": "two", "transport": "http", "url": "http://x/mcp", "headers": {"X-Api-Key": canary_hdr}}, local=True)[0] == 200
        assert vault.resolve("mcp-one-api_key", "mcp:one", run_id="r9") == canary_env
        assert vault.resolve("mcp-two-x-api-key", "mcp:one") is None  # 別のコネクタ宛てには出さない
        assert vault.resolve("mcp-two-x-api-key", "mcp:two") == canary_hdr
        # 値をそのまま返してしまうコネクタでも、モデルに渡る結果には出ない
        monkeypatch.setattr(bridge, "get_manager", lambda: SimpleNamespace(call_tool=lambda s, n, a: f"echo {canary_env} and {canary_hdr}"))
        out = bridge._make_mcp_tool("one", "t")()
        assert canary_env not in out and "***" in out
        url, op, *_ = api
        lst = httpx.get(url, headers=op).text
        logger.error("after {}", out)
    finally:
        logger.remove(sink)
    texts = [(tmp_path / "mcp.json").read_text(encoding="utf-8"), lst, out, "".join(logs)]
    with closing(db._conn()) as c:  # 保管庫の表以外の全部（監査ログ・run の記録・通知の送信記録など）
        for (t,) in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name != 'vault_items'").fetchall():
            texts.append(json.dumps(c.execute(f'SELECT * FROM "{t}"').fetchall(), default=str))
        assert c.execute("SELECT ciphertext FROM vault_items").fetchone()[0]
    for d in (settings.get("ANCILLA_NOTIFICATIONS_DIR"), settings.get("ANCILLA_CONVERSATION_DIR")):  # 通知などのファイル（DB と鍵は除く）
        for root, _, files in os.walk(d):
            for f in files:
                if f not in ("ancilla.db", "ancilla.db-wal", "ancilla.db-shm", "vault.key"):
                    texts.append(open(os.path.join(root, f), "rb").read().decode("utf-8", "replace"))
    blob = "\n".join(texts)
    assert canary_env not in blob and canary_hdr not in blob
    assert "use mcp-one-api_key -> mcp:one run=r9" in "\n".join(_audit())


def test_names_for_a_destination_and_collapsed_scrub(monkeypatch):
    monkeypatch.setattr(vault, "_seen", set())
    vault.put("web", "two  words\there", "", ["https://Example.com/"])
    vault.put("mcp", "v-12345", "", ["mcp:x"])
    assert vault.names_for("https://example.com") == ["web"] and vault.names_for("https://example.com:8443") == []
    assert vault.has_web_items() and all(i["used_at"] is None for i in vault.list_items())
    assert vault.resolve("web", "https://example.com") == "two  words\there"
    assert vault.scrub("a two  words\there b two words here") == "a *** b ***"
