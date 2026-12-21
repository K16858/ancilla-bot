"""プロセス内のイベントバス。emit は SQLite（core_events）に記録して待機中のループを起こす。"""

from __future__ import annotations

import json
import threading
from datetime import datetime
from typing import Any

from loguru import logger

from ancilla_bot.heartbeat import db

_cv = threading.Condition()
_gen = 0


def wake() -> None:
    """記録せずに、待機中のすべてのループを起こす。"""
    global _gen
    with _cv:
        _gen += 1
        _cv.notify_all()


def wait(stop: threading.Event, timeout: float) -> None:
    """timeout 経過・wake()/emit()（待ち始めより後）・stop のどれかで戻る。

    stop.set() 自体は待機側を起こさないので、止めるときは続けて wake() を呼ぶ。
    """
    if stop.is_set():
        return
    with _cv:
        start = _gen
        _cv.wait_for(lambda: stop.is_set() or _gen != start, timeout)


def emit(kind: str, *, source: str, subject: str = "", payload: dict | None = None) -> int:
    """イベントを記録して待機側を起こす。記録に失敗しても例外は出さず 0 を返す。"""
    event_id = 0
    try:
        db.ensure_schema()
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with db._conn() as c:
            cur = c.execute(
                "INSERT INTO core_events (kind, source, subject, payload, created_at) VALUES (?, ?, ?, ?, ?)",
                (kind, source, subject, json.dumps(payload or {}, ensure_ascii=False), now),
            )
            event_id = int(cur.lastrowid)
    except Exception as exc:
        logger.warning("event record failed ({}): {}", kind, exc)
    wake()
    return event_id


def pending(kind: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
    """未処理（handled_at が空）のイベントを古い順に返す。"""
    db.ensure_schema()
    sql = "SELECT * FROM core_events WHERE handled_at = ''"
    args: list[Any] = []
    if kind is not None:
        sql += " AND kind = ?"
        args.append(kind)
    with db._conn() as c:
        cur = c.execute(sql + " ORDER BY id LIMIT ?", (*args, int(limit)))
        return [db._row_to_dict(cur, row) for row in cur.fetchall()]


def mark_handled(event_id: int) -> None:
    db.ensure_schema()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with db._conn() as c:
        c.execute("UPDATE core_events SET handled_at = ? WHERE id = ?", (now, int(event_id)))
