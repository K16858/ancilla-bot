"""保管庫: コネクタの API キーなどを暗号化して置く。値を見られるのは、使う先に直接渡す Core だけ。

鍵は ancilla.db の隣の vault.key（本人だけが読める権限）。DB やバックアップだけが漏れても値は読めない。
Core を動かすマシンそのものを奪われた場合は守れない。モデルには名前・用途・使ってよい先しか見せない。
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
from contextlib import closing
from datetime import datetime
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from ancilla_bot.heartbeat import db

NAME_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
MAX_VALUE_BYTES = 8 * 1024
_MIN_SCRUB_LEN = 4  # これより短い値は、ふつうの文章を壊すので伏せ字にしない


class VaultError(ValueError):
    """利用者にそのまま見せてよい日本語のメッセージを持つ（値は含めない）。"""


_seen: set[str] = set()  # このプロセスで取り出した値。scrub が伏せ字にする
_seen_lock = threading.Lock()


def key_path() -> Path:
    return db.get_db_path().with_name("vault.key")


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _conn() -> sqlite3.Connection:
    db.ensure_schema()  # vault_items は migration で作られる
    return db._conn()


def _count() -> int:
    with closing(_conn()) as c:
        return c.execute("SELECT COUNT(*) FROM vault_items").fetchone()[0]


def _fernet(create: bool) -> Fernet | None:
    """鍵ファイルから Fernet を作る。項目があるのに鍵が無い・壊れているときは、新しい鍵を作らずに止まる。"""
    path = key_path()
    try:
        data = path.read_bytes().strip()
    except FileNotFoundError:
        data = b""
    if not data:
        if _count():
            raise VaultError(f"保管庫の鍵（{path.name}）が見つかりません。保管した値は読めません。バックアップから戻すか、項目を消して入れ直してください")
        if not create:
            return None
        path.parent.mkdir(parents=True, exist_ok=True)
        path.unlink(missing_ok=True)  # 空（作った直後に落ちた）なら作り直す
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:  # 同時に別のプロセスが作った
            return _fernet(create)
        with os.fdopen(fd, "wb") as f:
            f.write(Fernet.generate_key())
        return _fernet(False)
    try:
        return Fernet(data)
    except ValueError:
        raise VaultError(f"保管庫の鍵（{path.name}）が壊れています。保管した値は読めません") from None


def _decrypt(f: Fernet, token: bytes | str) -> str:
    try:
        return f.decrypt(token if isinstance(token, bytes) else token.encode()).decode()
    except InvalidToken:
        raise VaultError("保管庫の鍵がこの項目のものと合いません。別の鍵に置き換わっていないか確認してください") from None


def _norm(dest: str) -> str:
    """送り先の書き方をそろえる。スキームとホストを小文字にして、末尾の / を落とす。"""
    scheme, sep, rest = dest.strip().partition(":")
    if rest.startswith("//"):
        host, slash, path = rest[2:].partition("/")
        rest = "//" + host.lower() + slash + path
    return (scheme.lower() + sep + rest).rstrip("/")


def put(name: str, value: str, purpose: str, destinations: list[str]) -> None:
    """保管する。同じ名前は上書き（ローテーション）。"""
    if not NAME_RE.fullmatch(name or ""):
        raise VaultError("名前は英小文字・数字・_ - の 1〜64 文字（先頭は英数字）")
    if not value:
        raise VaultError("値が空です")
    if len(value.encode()) > MAX_VALUE_BYTES:
        raise VaultError(f"値が大きすぎます（{MAX_VALUE_BYTES // 1024} KiB まで）")
    dests = sorted({_norm(d) for d in destinations if isinstance(d, str) and d.strip()})
    if not dests or any(":" not in d for d in dests):
        raise VaultError("使ってよい先を 1 つ以上、https://example.com や mcp:名前 の形で指定してください")
    f = _fernet(True)
    with closing(_conn()) as c, c:
        row = c.execute("SELECT ciphertext FROM vault_items LIMIT 1").fetchone()
        if row:
            _decrypt(f, row[0])  # 鍵が違うまま足して、読めない項目を増やさない
        c.execute(
            "INSERT INTO vault_items (name, purpose, destinations, ciphertext, created_at) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(name) DO UPDATE SET purpose=excluded.purpose, destinations=excluded.destinations, "
            "ciphertext=excluded.ciphertext, created_at=excluded.created_at, used_at=NULL",
            (name, purpose.strip()[:200], json.dumps(dests), f.encrypt(value.encode()).decode(), _now()),
        )
    db.append_audit_log("vault", f"put {name}")


def list_items() -> list[dict]:
    """値を含まない一覧。"""
    with closing(_conn()) as c:
        rows = c.execute("SELECT name, purpose, destinations, created_at, used_at FROM vault_items ORDER BY name").fetchall()
    return [{"name": n, "purpose": p, "destinations": json.loads(d), "created_at": ca, "used_at": ua} for n, p, d, ca, ua in rows]


def delete(name: str) -> bool:
    with closing(_conn()) as c, c:
        ok = c.execute("DELETE FROM vault_items WHERE name = ?", (name,)).rowcount > 0
    if ok:
        db.append_audit_log("vault", f"delete {name}")
    return ok


def names_for(destination: str) -> list[str]:
    """destination に使える項目の名前。値は読まず、記録も残さない（使うときは resolve）。"""
    dest = _norm(destination)
    return [i["name"] for i in list_items() if dest in i["destinations"]]


def has_web_items() -> bool:
    """使う先が http(s) の項目があるか。"""
    return any(d.startswith(("http://", "https://")) for i in list_items() for d in i["destinations"])


def scrubbable(value: str) -> bool:
    """scrub が伏せ字にできる値か。改行は、欄に入れるとブラウザが落とすので一致しなくなる。"""
    return len(" ".join(value.split())) >= _MIN_SCRUB_LEN and "\n" not in value and "\r" not in value


def resolve(name: str, destination: str, *, run_id: str | None = None) -> str | None:
    """許された送り先にだけ値を返す。それ以外は None。使った（断った）記録は必ず残す。"""
    dest = _norm(destination)
    run = f" run={run_id}" if run_id else ""
    with closing(_conn()) as c:
        row = c.execute("SELECT destinations, ciphertext FROM vault_items WHERE name = ?", (name,)).fetchone()
    if row is None or dest not in json.loads(row[0]):
        db.append_audit_log("vault", f"refused {name} -> {dest}{run}")
        return None
    f = _fernet(False)
    if f is None:  # 項目があるのに鍵が無い（_fernet は項目があれば例外にするので、ここは競合したときだけ）
        raise VaultError("保管庫の鍵が見つかりません")
    value = _decrypt(f, row[1])
    with closing(_conn()) as c, c:
        c.execute("UPDATE vault_items SET used_at = ? WHERE name = ?", (_now(), name))
    db.append_audit_log("vault", f"use {name} -> {dest}{run}")
    with _seen_lock:
        _seen.add(value)
    return value


def scrub(text: str) -> str:
    """このプロセスで取り出した値が text にあれば *** にする。"""
    # ponytail: 完全に同じ文字列だけ。エンコードし直された値（base64、URL エンコード）は消せない
    with _seen_lock:
        # ページの文は空白をまとめて読むので、まとめた形も伏せる
        forms = {f for v in _seen for f in (v, " ".join(v.split())) if len(f) >= _MIN_SCRUB_LEN}
    values = sorted(forms, key=len, reverse=True)
    for v in values:
        text = text.replace(v, "***")
    return text
