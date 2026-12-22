"""プロセス内のイベントバス。emit は SQLite（core_events）に記録して待機中のループを起こす。"""

from __future__ import annotations

import json
import threading
from datetime import datetime
from typing import Any, Callable

from loguru import logger

from ancilla_bot.heartbeat import db

# ルーチンが引き金にできるイベントと、ツールの説明に出す短い説明。機能のイベントは Pack の routine_events から足される。
_GENERIC_ROUTINE_EVENTS = {
    "timer.fired": "タイマーが鳴った（subject はタイマーID、payload に label）",
}


def routine_events(*, all_known: bool = False) -> dict[str, str]:
    """今ルーチンが引き金にできるイベント。all_known=True なら、機能が未設定でも宣言されている全部（保存済みの読み込み用）。"""
    from ancilla_bot import packs

    out = dict(_GENERIC_ROUTINE_EVENTS)
    for p in packs.load_packs():
        if all_known or p.events_available is None or p.events_available():
            out.update(p.routine_events)
    return out

_cv = threading.Condition()
_gen = 0


def wake() -> None:
    """記録せずに、待機中のすべてのループを起こす。"""
    global _gen
    with _cv:
        _gen += 1
        _cv.notify_all()


def wait_timeout(next_due: datetime | None, poll: float, now: datetime | None = None) -> float:
    """次の（未来の）期限まで待つ秒数。poll を上限、0.5 秒を下限にする。期限が無ければ poll。"""
    if next_due is None:
        return poll
    return min(poll, max(0.5, (next_due - (now or datetime.now())).total_seconds()))


def generation() -> int:
    """今の wake の回数。ループは1回の始めに取り、wait(since=) に渡す。"""
    with _cv:
        return _gen


def wait(stop: threading.Event, timeout: float, since: int | None = None) -> None:
    """timeout 経過・wake()/emit()（since、無ければ待ち始めより後）・stop のどれかで戻る。

    stop.set() 自体は待機側を起こさないので、止めるときは続けて wake() を呼ぶ。
    """
    if stop.is_set():
        return
    with _cv:
        start = _gen if since is None else since
        _cv.wait_for(lambda: stop.is_set() or _gen != start, timeout)


def wait_next(stop: threading.Event, next_due: Callable[[], datetime | None], poll: float, *, since: int, label: str) -> None:
    """次の（未来の）期限か poll まで待つ。since（ループの1回の始め）より後の wake で早く戻るので、
    処理や期限の問い合わせの間に足された仕事も取りこぼさない。"""
    try:
        timeout = wait_timeout(next_due(), poll)
    except Exception as e:
        logger.warning("{} next-due lookup failed: {}", label, e)
        timeout = poll
    wait(stop, timeout, since=since)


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
