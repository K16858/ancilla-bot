"""接続 API の中身（/api/v1/connections）。MCP サーバー・Node・API トークンを切る。操作は監査ログ（connections）に残る。"""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from typing import Any

from ancilla_bot import packs, settings, vault
from ancilla_bot.cli import envfile
from ancilla_bot.heartbeat.db import append_audit_log
from ancilla_bot.api import tokens
from ancilla_bot.mcp.manager import get_manager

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
             "disabled": isinstance(s, dict) and s.get("disabled") is True,
             "access": "write" if not isinstance(s, dict) or s.get("access", "write") == "write" else "read",
             "secret_keys": sorted(k for f in ("env", "headers") if isinstance(s, dict) and isinstance(s.get(f), dict) for k in s[f])}  # 値は返さない
            for n, s in servers.items()
        ],
    } | packs.connections()  # nodes など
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
    errors = _reload()
    return 200, {"ok": True, "name": name, "disabled": disabled, "restart_required": errors is None}


def _reload() -> dict[str, str] | None:
    """mcp.json の今の中身に合わせて MCP サーバーを入れ替える。マネージャが動いていなければ None（再起動で反映）。"""
    mgr = get_manager()
    return mgr.reload() if mgr.started else None


_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
_VAULT_REF = "vault:"


def _vault_name(server: str, key: str) -> str:
    return f"mcp-{server}-{re.sub(r'[^a-z0-9_-]', '_', key.lower())}"[:64]


def _str_map(v: Any) -> dict[str, str] | None:
    if isinstance(v, dict) and all(isinstance(k, str) and isinstance(x, str) for k, x in v.items()):
        return dict(v)
    return None


def add_mcp(body: dict, *, local: bool, allow_stdio: bool | None = None) -> tuple[int, dict]:
    """コネクタを足して live で読み込む。env / headers（資格情報。保管庫に入る）と plain（秘密でない値。mcp.json にそのまま）は
    Core のマシン上（local）からだけ受ける。plain は stdio なら環境変数、http ならヘッダーになる。"""
    name, transport = body.get("name"), body.get("transport")
    access = body.get("access", "read")  # 省略は厳しい側
    if not isinstance(name, str) or not _NAME.fullmatch(name) or "__" in name:
        return 400, {"error": "name は英小文字・数字・_ - の 1〜32 文字（先頭は英数字、__ は不可）"}
    if access not in ("read", "write"):
        return 400, {"error": "access は read か write"}
    secrets = {k: _str_map(body.get(k)) for k in ("env", "headers") if body.get(k)}
    plain = _str_map(body.get("plain") or {})
    if (secrets or plain) and not local:
        return 400, {"error": "env / headers / plain（資格情報と設定の値）は Core を動かしているマシンの WebUI からだけ入力できます"}
    if None in secrets.values() or plain is None:
        return 400, {"error": "env / headers / plain は文字列どうしのオブジェクト"}
    # stdio は Core のマシンでプログラムを動かす。Core 上の画面からか、承認カードを通った提案（allow_stdio）だけ
    if transport == "stdio" and not (local if allow_stdio is None else allow_stdio):
        return 400, {"error": "stdio のコネクタ（Core のマシンでプログラムを動かす）は、Core を動かしているマシンの WebUI からだけ足せます"}
    if transport == "stdio":
        args = body.get("args") or []
        cmd = body.get("command")
        if not isinstance(cmd, str) or not cmd.strip() or body.get("url") or "headers" in secrets:
            return 400, {"error": "stdio には command が必要（url / headers は不可）"}
        if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
            return 400, {"error": "args は文字列の配列"}
        entry: dict[str, Any] = {"command": cmd.strip(), "args": args}
    elif transport == "http":
        url = body.get("url")
        if not isinstance(url, str) or not re.match(r"https?://\S+$", url.strip()) or body.get("command") or "env" in secrets:
            return 400, {"error": "http には http(s):// の url が必要（command / env は不可）"}
        entry = {"url": url.strip()}
    else:
        return 400, {"error": "transport は stdio か http"}
    entry["access"] = access
    field = "env" if transport == "stdio" else "headers"
    if set(plain) & set(secrets.get(field, {})):
        return 400, {"error": "同じキーが資格情報と設定の値の両方にあります"}
    refs = {f: {k: _vault_name(name, k) for k in m} for f, m in secrets.items()}  # mcp.json には保管庫への参照だけを書く
    names = [n for m in refs.values() for n in m.values()]
    if len(set(names)) != len(names):
        return 400, {"error": "env / headers のキーが、大文字小文字や記号を除くと重なっています"}
    path = _mcp_path()
    with _lock:
        data, servers = _mcp_servers(path)
        if data is None:
            if path.exists():
                return 409, {"error": "mcp.json を読めないので書き換えません"}
            data, servers = {"mcpServers": {}}, {}
            data["mcpServers"] = servers
        if name in servers:
            return 409, {"error": f"{name} はもうあります"}
        taken = sorted(set(names) & {i["name"] for i in vault.list_items()})
        if taken:  # 別のコネクタ（foo の X-Api-Key と foo-x の Api-Key）や手で入れた項目を上書きしない
            return 409, {"error": f"保管庫に同じ名前の項目があります: {', '.join(taken)}。使っていなければ保管庫から消してください"}
        done: list[str] = []
        try:
            for f, m in secrets.items():
                for k, v in m.items():
                    vault.put(refs[f][k], v, f"コネクタ {name} の {k}", [f"mcp:{name}"])
                    done.append(refs[f][k])
        except vault.VaultError as e:
            for n in done:  # 途中で失敗したら、この呼び出しで入れた分を残さない
                vault.delete(n)
            return 400, {"error": str(e)}
        if plain:
            entry[field] = dict(plain)
        for f, m in refs.items():
            entry.setdefault(f, {}).update({k: _VAULT_REF + n for k, n in m.items()})
        servers[name] = entry
        envfile._atomic_write(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    append_audit_log("connections", f"add mcp {name} access={access}")
    errors = _reload()
    from ancilla_bot.tools.spec import TOOL_REGISTRY

    out: dict[str, Any] = {"ok": True, "name": name, "access": access, "restart_required": errors is None,
                           "tools": [t for t in TOOL_REGISTRY if t.startswith(f"{name}__")]}
    if errors and name in errors:
        out["error"] = errors[name]
    return 200, out


def remove_mcp(name: str) -> tuple[int, dict]:
    path = _mcp_path()
    with _lock:
        data, servers = _mcp_servers(path)
        if data is None or not isinstance(servers.get(name), dict):
            return 404, {"error": "mcp server not found"}
        removed = servers.pop(name)
        access = removed.get("access", "write")
        for f in ("env", "headers"):  # このコネクタのために作った保管庫の項目も消す（手で入れて参照させた項目は残す）
            for v in (removed.get(f) or {}).values():
                if isinstance(v, str) and v.startswith(_VAULT_REF + f"mcp-{name}-"):
                    vault.delete(v[len(_VAULT_REF):])
        envfile._atomic_write(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    append_audit_log("connections", f"remove mcp {name} access={access}")
    errors = _reload()
    return 200, {"ok": True, "name": name, "restart_required": errors is None}


def revoke_node(host_id: str) -> tuple[int, dict]:
    return packs.revoke_connection("nodes", host_id)


def revoke_token(name: str, current: str) -> tuple[int, dict]:
    if name == current:
        return 409, {"error": "今使っているトークンは消せません（締め出されます）"}
    if not tokens.revoke_api_token(name):
        return 404, {"error": "token not found"}
    append_audit_log("connections", f"revoke token {name}")
    return 200, {"ok": True}
