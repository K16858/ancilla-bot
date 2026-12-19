"""ルーチン（定期実行ジョブ）の永続化。実行は routine_runner（ここは保存と参照だけ）。時刻はナイーブなローカル時刻。"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime
from typing import Iterator

from ancilla_bot.autonomy.schedule import describe, next_run, validate
from ancilla_bot.core.run_context import is_autonomous
from ancilla_bot.heartbeat import db

MAX_TITLE = 100
MAX_PROMPT = 4000
_FMT = "%Y-%m-%d %H:%M:%S"


def _ts(dt: datetime) -> str:
    return dt.strftime(_FMT)


def _parse(s: str) -> datetime:
    return datetime.strptime(s, _FMT)


@contextmanager
def _conn() -> Iterator[sqlite3.Connection]:
    db.ensure_schema()
    with closing(db._conn()) as c:
        c.row_factory = sqlite3.Row
        with c:
            yield c


def _row(r: sqlite3.Row) -> dict:
    d = dict(r)
    d["schedule"] = json.loads(d["schedule"])
    d["enabled"] = bool(d["enabled"])
    d["schedule_text"] = describe(d["schedule"])
    return d


def _get(c: sqlite3.Connection, routine_id: int) -> dict | None:
    r = c.execute("SELECT * FROM routines WHERE id = ?", (routine_id,)).fetchone()
    return _row(r) if r else None


def create_routine(
    title: str,
    prompt: str,
    schedule: dict,
    *,
    owner: str = "user",
    source: str = "user",
    now: datetime | None = None,
) -> dict:
    title = (title or "").strip()
    prompt = (prompt or "").strip()
    if not title or len(title) > MAX_TITLE:
        raise ValueError(f"タイトルは1〜{MAX_TITLE}文字で指定してください")
    if not prompt or len(prompt) > MAX_PROMPT:
        raise ValueError(f"指示は1〜{MAX_PROMPT}文字で指定してください")
    if owner not in ("user", "agent"):
        raise ValueError("owner は user / agent のどちらかにしてください")
    if source not in ("user", "agent", "template"):
        raise ValueError("source は user / agent / template のいずれかにしてください")
    if is_autonomous():  # 自律実行がユーザー所有のものを作らない
        owner = "agent"
    schedule = validate(schedule)
    now = now or datetime.now()
    with _conn() as c:
        cur = c.execute(
            "INSERT INTO routines (title, prompt, schedule, owner, source, next_run_at, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (title, prompt, json.dumps(schedule), owner, source, _ts(next_run(schedule, now)), _ts(now)),
        )
        return _get(c, cur.lastrowid)  # type: ignore[arg-type]


def list_routines(*, include_disabled: bool = True) -> list[dict]:
    sql = "SELECT * FROM routines" + ("" if include_disabled else " WHERE enabled = 1") + " ORDER BY id"
    with _conn() as c:
        return [_row(r) for r in c.execute(sql)]


def get_routine(routine_id: int) -> dict | None:
    with _conn() as c:
        return _get(c, routine_id)


def set_enabled(routine_id: int, enabled: bool, *, now: datetime | None = None) -> dict | None:
    with _conn() as c:
        r = _get(c, routine_id)
        if r is None:
            return None
        if enabled:  # 再有効化は今から数え直す（古い枠で即発火しない）
            c.execute(
                "UPDATE routines SET enabled = 1, next_run_at = ? WHERE id = ?",
                (_ts(next_run(r["schedule"], now or datetime.now())), routine_id),
            )
        else:
            c.execute("UPDATE routines SET enabled = 0 WHERE id = ?", (routine_id,))
        return _get(c, routine_id)


def delete_routine(routine_id: int) -> bool:
    with _conn() as c:
        return c.execute("DELETE FROM routines WHERE id = ?", (routine_id,)).rowcount > 0


def due_routines(now: datetime) -> list[dict]:
    with _conn() as c:
        rows = c.execute(
            "SELECT * FROM routines WHERE enabled = 1 AND next_run_at <= ? ORDER BY next_run_at, id",
            (_ts(now),),
        )
        return [_row(r) for r in rows]


def record_run(routine_id: int, *, ran_at: datetime, status: str) -> dict | None:
    with _conn() as c:
        r = _get(c, routine_id)
        if r is None:
            return None
        c.execute(
            "UPDATE routines SET last_run_at = ?, last_status = ?, next_run_at = ? WHERE id = ?",
            (_ts(ran_at), status, _ts(next_run(r["schedule"], ran_at)), routine_id),
        )
        return _get(c, routine_id)
