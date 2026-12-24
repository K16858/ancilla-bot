"""クライアント API トークン（API 全体を守る汎用の仕組み）。DB は heartbeat と同じ ancilla.db を使う。"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import sqlite3
import threading
from contextlib import closing, contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterator

from ancilla_bot.heartbeat import db

# クライアント API（WebUI / Companion）用トークン。role: read | operate（operate は read を含む）| agent（/api/v1/agent/ だけ。ほかのエージェント用）
_SCHEMA_API_TOKENS = """
CREATE TABLE IF NOT EXISTS api_tokens (
    name TEXT PRIMARY KEY,
    role TEXT NOT NULL,
    token_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    revoked_at TEXT
)
"""

# ワンタイムのログインコード（長いトークンを打てない端末向け）。コードは sha256 だけ保存する
_SCHEMA_LOGIN_CODES = """
CREATE TABLE IF NOT EXISTS login_codes (
    code_hash TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    role TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    used_at TEXT
)
"""

API_ROLES = ("read", "operate", "agent")
RESERVED_NAMES = ("ancilla", "user", "agent", "mail", "board", "*")  # 仕事の持ち主やボードの相手の名前に使っている
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # 0/O・1/I/L のような紛らわしい字を含めない
CODE_TTL_SEC = 600
NODE_CODE_ROLE = "node"  # login_codes の role。HomeLab Node の接続用コード（name が host_id）。ログイン用とは交換できない

# コードの連続失敗の数。10 回続いたら出ているコード（ログイン用も Node 用も）をすべて無効にする
# ponytail: 数えるのは全体で 1 つ（逆プロキシ越しだと相手の IP では分けられない）。攻撃者に本人のコードを無効にされうるが、新しく出し直せばよい
_CODE_MAX_FAILS = 10
_code_fails = 0
_code_lock = threading.Lock()


@contextmanager
def _conn() -> Iterator[sqlite3.Connection]:
    with closing(db._conn()) as c:
        c.row_factory = sqlite3.Row
        c.execute(_SCHEMA_API_TOKENS)
        c.execute(_SCHEMA_LOGIN_CODES)
        with c:
            yield c


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _check_reserved(name: str, role: str) -> None:
    if role == "agent" and name.strip().lower() in ("", *RESERVED_NAMES):  # 空はボードの「相手なし」
        raise ValueError(f"{name!r} はエージェントの名前にできません（空と {' / '.join(RESERVED_NAMES)}）")


def create_api_token(name: str, role: str) -> str:
    """トークンを発行する。同名は上書き（ローテーション）され、古いトークンは失効する。"""
    if role not in API_ROLES:
        raise ValueError(f"role は {' / '.join(API_ROLES)} のいずれか")
    _check_reserved(name, role)
    token = secrets.token_urlsafe(32)
    with _conn() as c:
        c.execute(
            "INSERT INTO api_tokens (name, role, token_hash, created_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(name) DO UPDATE SET role=excluded.role, token_hash=excluded.token_hash, "
            "created_at=excluded.created_at, revoked_at=NULL",
            (name, role, _hash(token), _now()),
        )
    return token


def _code_hash(code: str) -> str:
    return _hash("".join(code.upper().split()).replace("-", ""))


def _name_active(c: sqlite3.Connection, name: str) -> bool:
    return c.execute("SELECT 1 FROM api_tokens WHERE name=? AND revoked_at IS NULL", (name,)).fetchone() is not None


def create_login_code(name: str, role: str) -> str:
    """10 分・1 回だけ使えるコードを出す（XXXX-XXXX）。使うと name のトークンができる。"""
    if role not in API_ROLES:
        raise ValueError(f"role は {' / '.join(API_ROLES)} のいずれか")
    if not name.strip() or len(name) > 100:
        raise ValueError("name は 1〜100 文字で指定してください")
    _check_reserved(name, role)
    code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
    with _conn() as c:
        if _name_active(c, name):  # コードで他の端末のトークンを作り直させない
            raise ValueError(f"{name} という名前の有効なトークンがあります。別の名前にするか、先に失効させてください")
        expires = (datetime.now() + timedelta(seconds=CODE_TTL_SEC)).isoformat(timespec="seconds")
        c.execute("INSERT INTO login_codes (code_hash, name, role, expires_at) VALUES (?, ?, ?, ?)", (_code_hash(code), name, role, expires))
    return f"{code[:4]}-{code[4:]}"


def redeem_login_code(code: str) -> tuple[str, str, str] | None:
    """コードをトークンに換える (name, role, token)。違う・期限切れ・使用済みは None。"""
    now = _now()
    h = _code_hash(code)
    with _conn() as c:
        cur = c.execute("UPDATE login_codes SET used_at=? WHERE code_hash=? AND role != ? AND used_at IS NULL AND expires_at > ?", (now, h, NODE_CODE_ROLE, now))
        if cur.rowcount != 1:
            return None
        name, role = c.execute("SELECT name, role FROM login_codes WHERE code_hash=?", (h,)).fetchone()
        if _name_active(c, name):  # 発行のあとに同名のトークンができたなら、ローテーションせず断る
            return None
    return name, role, create_api_token(name, role)


def create_node_code(host_id: str) -> str:
    """HomeLab Node 用のコードを出す（10 分・1 回だけ、XXXX-XXXX）。使うと host_id の Node トークンができる。"""
    code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
    expires = (datetime.now() + timedelta(seconds=CODE_TTL_SEC)).isoformat(timespec="seconds")
    with _conn() as c:
        c.execute("INSERT INTO login_codes (code_hash, name, role, expires_at) VALUES (?, ?, ?, ?)", (_code_hash(code), host_id, NODE_CODE_ROLE, expires))
    return f"{code[:4]}-{code[4:]}"


def redeem_node_code(code: str, host_id: str) -> bool:
    """host_id 宛ての Node 用コードを使う（トークンの発行は呼び出し側）。違う・期限切れ・使用済み・ログイン用・別の Host 宛ては False。
    Host が違うときは使わずに残す（使うと、その Host で動いている Node のトークンが失効してしまう）。"""
    now = _now()
    with _conn() as c:
        cur = c.execute(
            "UPDATE login_codes SET used_at=? WHERE code_hash=? AND role=? AND name=? AND used_at IS NULL AND expires_at > ?",
            (now, _code_hash(code), NODE_CODE_ROLE, host_id, now),
        )
        return cur.rowcount == 1


def code_fail() -> bool:
    """コードの失敗を数える。上限に達して出ているコードを無効にしたら True。"""
    global _code_fails
    with _code_lock:
        _code_fails += 1
        if _code_fails < _CODE_MAX_FAILS:
            return False
        _code_fails = 0
    void_login_codes()
    return True


def code_ok() -> None:
    global _code_fails
    with _code_lock:
        _code_fails = 0


def void_login_codes() -> int:
    """未使用のコードをすべて無効にする。"""
    with _conn() as c:
        return c.execute("UPDATE login_codes SET used_at=? WHERE used_at IS NULL", (_now(),)).rowcount


def revoke_api_token(name: str) -> bool:
    with _conn() as c:
        cur = c.execute(
            "UPDATE api_tokens SET revoked_at=? WHERE name=? AND revoked_at IS NULL", (_now(), name)
        )
        return cur.rowcount > 0


def verify_api_token_info(token: str) -> tuple[str, str] | None:
    """有効なトークンなら (name, role)、そうでなければ None（定数時間比較）。"""
    local = read_local_token()
    if local and hmac.compare_digest(local.encode(), token.encode()):  # Core が作るローカルトークン（operate・名前は local）
        return ("local", "operate")
    digest = _hash(token)
    found = None
    with _conn() as c:
        for r in c.execute("SELECT name, role, token_hash FROM api_tokens WHERE revoked_at IS NULL"):
            if hmac.compare_digest(r["token_hash"], digest):
                found = (r["name"], r["role"])
    return found


def verify_api_token(token: str) -> str | None:
    """有効なトークンなら role、そうでなければ None。"""
    info = verify_api_token_info(token)
    return info[1] if info else None


def local_token_path() -> Path:
    """Core と同じマシンの CLI・チャットボット用トークンの置き場所（ancilla.db と同じ所）。DB の表には入れない。"""
    return db.get_db_path().with_name("local_api_token")


def read_local_token() -> str:
    """ローカルトークンを読む。無ければ空文字。"""
    try:
        return local_token_path().read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def ensure_local_token() -> str:
    """ローカルトークンが無ければ作る（本人だけが読める権限で、一度だけ。再起動しても変えない）。"""
    path = local_token_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        if t := read_local_token():
            return t
        path.unlink()  # 空（作った直後に落ちた）なら作り直す。放っておくと手で消すまで全員が認証されない
        return ensure_local_token()
    token = secrets.token_urlsafe(32)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(token)
    return token


def list_api_tokens() -> list[dict]:
    with _conn() as c:
        return [dict(r) for r in c.execute("SELECT name, role, created_at, revoked_at FROM api_tokens ORDER BY name")]
