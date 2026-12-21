"""接続 API の中身（/api/v1/connections）。MCP サーバー・Node・API トークンを切る。操作は監査ログ（connections）に残る。"""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from typing import Any

from ancilla_bot import settings
from ancilla_bot.cli import envfile
from ancilla_bot.heartbeat.db import append_audit_log
from ancilla_bot.api import tokens
from ancilla_bot.homelab import channel, store

_lock = threading.Lock()


def _mcp_path() -> Path:
    return Path(settings.get("ANCILLA_MCP_CONFIG"))


def _mcp_servers(path: Path) -> tuple[dict | None, dict]:
    """(ファイル全体, mcpServers)。読めなければ (None, {})。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, {}
    servers = data.get("mcpServers") if isinstance(data, dict) else None
    return (data, servers) if isinstance(servers, dict) else (None, {})


def list_connections(operate: bool) -> tuple[int, dict]:
    _, servers = _mcp_servers(_mcp_path())
    out: dict[str, Any] = {
        "mcp": [
            {"name": n, "transport": "http" if isinstance(s, dict) and s.get("url") else "stdio",
             "disabled": isinstance(s, dict) and s.get("disabled") is True}
            for n, s in servers.items()
        ],
        "nodes": [{k: v for k, v in n.items() if k != "token_hash"} for n in store.list_nodes()],
    }
    if operate:
        out["tokens"] = [t for t in tokens.list_api_tokens() if not t["revoked_at"]]  # ハッシュ列は元々返さない
    return 200, out


def set_mcp_disabled(name: str, disabled: bool) -> tuple[int, dict]:
    path = _mcp_path()
    with _lock:
        data, servers = _mcp_servers(path)
        if data is None or not isinstance(servers.get(name), dict):
            return 404, {"error": "mcp server not found"}
        if disabled:
            servers[name]["disabled"] = True
        else:
            servers[name].pop("disabled", None)
        envfile._atomic_write(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    append_audit_log("connections", f"{'disable' if disabled else 'enable'} mcp {name}")
    # ponytail: MCP マネージャは起動時にだけ設定を読むので、反映は再起動後。live に落とす・足すなら manager に停止/起動を足す
    return 200, {"ok": True, "name": name, "disabled": disabled, "restart_required": True}


def revoke_node(host_id: str) -> tuple[int, dict]:
    if not store.revoke(host_id):
        return 404, {"error": "node not found"}
    ws, loop = channel._connections.get(host_id), channel._loop
    if ws is not None and loop is not None:  # 生きている接続も落とす（残りの確認は RECHECK_SEC ごとの _watch）
        try:
            asyncio.run_coroutine_threadsafe(ws.close(1008, "token revoked"), loop)
        except RuntimeError:
            pass
    append_audit_log("connections", f"revoke node {host_id}")
    return 200, {"ok": True}


def revoke_token(name: str, current: str) -> tuple[int, dict]:
    if name == current:
        return 409, {"error": "今使っているトークンは消せません（締め出されます）"}
    if not tokens.revoke_api_token(name):
        return 404, {"error": "token not found"}
    append_audit_log("connections", f"revoke token {name}")
    return 200, {"ok": True}
