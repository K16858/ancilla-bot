"""
通知のキュー保存と SQLite 配信ログ。
"""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterator

from loguru import logger

from ancilla_bot import settings
from ancilla_bot.notifications.attention import NOW, decide
from ancilla_bot.heartbeat import db

PENDING_FILE = "pending.jsonl"

_SCHEMA_NOTIFICATIONS = """
CREATE TABLE IF NOT EXISTS notification_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    source TEXT NOT NULL,
    category TEXT NOT NULL,
    level TEXT NOT NULL,
    title TEXT,
    message TEXT NOT NULL,
    detail TEXT,
    delivery TEXT NOT NULL DEFAULT 'now',
    reason TEXT,
    digested_at TEXT,
    feedback TEXT
)
"""

_hooks_lock = threading.Lock()
_notif_hooks: list[Callable[[dict[str, Any]], None]] = []


@contextmanager
def _conn() -> Iterator[sqlite3.Connection]:
    with closing(db._conn()) as c:
        c.row_factory = sqlite3.Row
        c.execute(_SCHEMA_NOTIFICATIONS)
        with c:
            yield c


def subscribe_notifications(cb: Callable[[dict[str, Any]], None]) -> None:
    with _hooks_lock:
        if cb not in _notif_hooks:
            _notif_hooks.append(cb)


def clear_notification_hooks() -> None:
    with _hooks_lock:
        _notif_hooks.clear()


def _emit(event: dict[str, Any]) -> None:
    with _hooks_lock:
        hooks = list(_notif_hooks)
    for cb in hooks:
        try:
            cb(event)
        except Exception as exc:
            logger.warning("notification hook failed: {}", exc)


def _dir() -> Path:
    return Path(settings.get("ANCILLA_NOTIFICATIONS_DIR"))


def _pending_path() -> Path:
    return _dir() / PENDING_FILE


def append_notification(
    message: str,
    source: str = "system",
    level: str = "info",
    detail: str | None = None,
    title: str | None = None,
    category: str | None = None,
    reason: str | None = None,
    urgent: bool = False,
) -> int:
    """
    能動通知を 1 件記録する。今届けるか・まとめに回すか・黙るかは attention.decide が決める。

    now のものだけ pending.jsonl（Discord / Slack が拾う）に積み、すべて SQLite の notification_events に残す。
    reason を渡すと理由の文面だけが置き換わる（delivery は変わらない）。
    source は system / report / email などを想定する。
    """
    now = datetime.now().astimezone()
    cat = (category or "").strip() or ("report" if source == "report" else "system")
    delivery, default_reason = decide(source, level, cat, title, message, urgent=urgent, now=now)
    reason = (reason or "").strip() or default_reason
    created_at = now.isoformat(timespec="seconds")
    with _conn() as c:
        cur = c.execute(
            "INSERT INTO notification_events (created_at, source, category, level, title, message, detail, delivery, reason) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (created_at, source, cat, level, title, message, detail, delivery, reason),
        )
        eid = int(cur.lastrowid)

    if delivery == NOW:
        path = _pending_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "id": eid,
            "ts": now.strftime("%Y-%m-%d %H:%M"),
            "source": source,
            "level": level,
            "message": message,
            "reason": reason,
        }
        if title is not None:
            record["title"] = title
        if detail is not None:
            record["detail"] = detail
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")

    event = {
        "id": eid,
        "created_at": created_at,
        "source": source,
        "category": cat,
        "level": level,
        "title": title,
        "message": message,
        "detail": detail,
        "delivery": delivery,
        "reason": reason,
    }
    _emit(event)
    return eid


def set_feedback(notification_id: int, value: str) -> bool:
    """通知への反応（less / more）を付ける。同じ (source, category) の古い反応は消える（最新が勝つ）。無い id は False。"""
    if value not in ("less", "more"):
        raise ValueError("value は less か more です")
    with _conn() as c:
        row = c.execute("SELECT source, category FROM notification_events WHERE id=?", (notification_id,)).fetchone()
        if row is None:
            return False
        c.execute(
            "UPDATE notification_events SET feedback=NULL WHERE source=? AND category=? AND id<>?",
            (row["source"], row["category"], notification_id),
        )
        c.execute("UPDATE notification_events SET feedback=? WHERE id=?", (value, notification_id))
    return True


def take_digest(limit: int = 50) -> list[dict[str, Any]]:
    """まとめ待ちの通知を古い順に最大 limit 件返し、読んだ印（digested_at）を付ける。"""
    with _conn() as c:
        rows = c.execute(
            "SELECT * FROM notification_events WHERE delivery='digest' AND digested_at IS NULL ORDER BY id ASC LIMIT ?",
            (limit,),
        ).fetchall()
        if rows:
            c.execute(
                f"UPDATE notification_events SET digested_at=? WHERE id IN ({','.join('?' * len(rows))})",
                [datetime.now().astimezone().isoformat(timespec="seconds"), *[r["id"] for r in rows]],
            )
    return [dict(r) for r in rows]


def append_report(title: str, message: str, detail: str | None = None, urgent: bool = False) -> int:
    """
    自律的な報告・共有（提案箱相当）をキューに追加するヘルパー
    """
    return append_notification(
        message=message,
        source="report",
        level="info",
        detail=detail,
        title=title,
        category="report",
        urgent=urgent,
    )


def list_notifications(*, since_id: int = 0, limit: int = 50) -> list[dict[str, Any]]:
    """since_id > 0 なら以降のイベントを昇順、0 以下なら最新 limit 件を降順で返す。"""
    lim = max(1, min(int(limit), 200))
    since = int(since_id or 0)
    with _conn() as c:
        if since > 0:
            rows = c.execute(
                "SELECT * FROM notification_events WHERE id > ? ORDER BY id ASC LIMIT ?",
                (since, lim),
            ).fetchall()
        else:
            rows = c.execute(
                "SELECT * FROM notification_events ORDER BY id DESC LIMIT ?",
                (lim,),
            ).fetchall()
    return [dict(r) for r in rows]


def notifications_after(since_id: int, limit: int = 50) -> list[dict[str, Any]]:
    lim = max(1, min(int(limit), 200))
    since = max(0, int(since_id or 0))
    with _conn() as c:
        rows = c.execute(
            "SELECT * FROM notification_events WHERE id > ? ORDER BY id ASC LIMIT ?",
            (since, lim),
        ).fetchall()
    return [dict(r) for r in rows]


def last_notification_id() -> int:
    with _conn() as c:
        row = c.execute("SELECT COALESCE(MAX(id), 0) AS m FROM notification_events").fetchone()
    return int(row["m"]) if row else 0
