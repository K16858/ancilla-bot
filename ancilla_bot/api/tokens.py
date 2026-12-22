"""クライアント API トークン（API 全体を守る汎用の仕組み）。DB は heartbeat と同じ ancilla.db を使う。"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path
from typing import Iterator

from ancilla_bot.heartbeat import db

# クライアント API（WebUI / Companion）用トークン。role: read | operate（operate は read を含む）
_SCHEMA_API_TOKENS = """
CREATE TABLE IF NOT EXISTS api_tokens (
    name TEXT PRIMARY KEY,
    role TEXT NOT NULL,
    token_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    revoked_at TEXT
)
"""

API_ROLES = ("read", "operate")


@contextmanager
def _conn() -> Iterator[sqlite3.Connection]:
    with closing(db._conn()) as c:
        c.row_factory = sqlite3.Row
        c.execute(_SCHEMA_API_TOKENS)
        with c:
            yield c


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_api_token(name: str, role: str) -> str:
    """トークンを発行する。同名は上書き（ローテーション）され、古いトークンは失効する。"""
    if role not in API_ROLES:
        raise ValueError(f"role は {' / '.join(API_ROLES)} のいずれか")
    token = secrets.token_urlsafe(32)
    with _conn() as c:
        c.execute(
            "INSERT INTO api_tokens (name, role, token_hash, created_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(name) DO UPDATE SET role=excluded.role, token_hash=excluded.token_hash, "
            "created_at=excluded.created_at, revoked_at=NULL",
            (name, role, _hash(token), _now()),
        )
    return token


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
