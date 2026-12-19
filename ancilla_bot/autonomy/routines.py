"""ルーチン（定期実行ジョブ）の永続化。実行は別（ここは保存と参照だけ）。時刻はナイーブなローカル時刻。"""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import closing, contextmanager
from datetime import datetime, timedelta
from typing import Iterator

from loguru import logger

from ancilla_bot.api.ws_server import is_edge_session
from ancilla_bot.autonomy.heartbeat import _is_heartbeat_interrupted, is_agent_success
from ancilla_bot.autonomy.schedule import describe, next_run, validate
from ancilla_bot.core.agent_loop import run_agent_loop_with_tools
from ancilla_bot.core.cancel import is_cancelled
from ancilla_bot.core.execution import AgentRuntime
from ancilla_bot.core.run_context import is_autonomous
from ancilla_bot.core.state import STATE
from ancilla_bot.heartbeat import db
from ancilla_bot.memory.conversation_store import load_active_history
from ancilla_bot.notifications import append_notification

MAX_TITLE = 100
MAX_PROMPT = 4000
LATE_AFTER = timedelta(minutes=10)
ROUTINE_POLL_SEC = 30
ROUTINE_MAX_TOOL_TURNS = 12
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


def _build_message(r: dict, late: bool) -> str:
    parts = [f"[SYSTEM_EVENT:ROUTINE] ルーチン「{r['title']}」（{r['schedule_text']}）を実行する時刻です。"]
    if late:
        parts.append(
            f"予定時刻 {r['next_run_at']} から遅れて実行しています。結果にもそのことを一言添えてください。"
        )
    parts.append(r["prompt"])
    return "\n".join(parts)


def _run_one(r: dict, now: datetime) -> bool:
    """1件実行する。実行済み（成功・失敗とも記録した）なら True、中断なら False。"""
    late = now - _parse(r["next_run_at"]) > LATE_AFTER
    try:
        history = STATE.shared_history if STATE.shared_history is not None else load_active_history()
        response, _emotion = run_agent_loop_with_tools(
            _build_message(r, late), history, on_turn=None, source="routine", max_turns=ROUTINE_MAX_TOOL_TURNS
        )
    except Exception as e:
        logger.warning("routine {} failed: {}", r["id"], e)
        response = f"内部エラー: {e}"
    if _is_heartbeat_interrupted(response):
        logger.info("routine {}: interrupted", r["id"])
        return False
    if is_agent_success(response):
        append_notification(
            response.strip(),
            source="routine",
            level="info",
            category="routine",
            detail=r["title"] + ("（遅れて実行）" if late else ""),
        )
        record_run(r["id"], ran_at=now, status="late" if late else "ok")
    else:
        logger.warning("routine {}: response looks like an error: {!r}", r["id"], (response or "")[:120])
        append_notification(
            f"ルーチン「{r['title']}」の実行に失敗しました",
            source="routine",
            level="warning",
            category="routine",
            detail=(response or "")[:200],
        )
        record_run(r["id"], ran_at=now, status="failed")
    return True


def run_due_routines(runtime: AgentRuntime, now: datetime | None = None) -> int:
    """期限の来たルーチンを順に実行し、実行した件数を返す。取りこぼしは record_run が1回に畳む。"""
    now = now or datetime.now()
    ran = 0
    for r in due_routines(now):
        if is_edge_session() or is_cancelled():
            break
        if not runtime.try_begin("autonomous"):
            break
        try:
            if _run_one(r, now):
                ran += 1
        finally:
            runtime.end()
    return ran


def routine_loop(runtime: AgentRuntime, stop: threading.Event) -> None:
    while not stop.is_set():
        try:
            run_due_routines(runtime)
        except Exception as e:
            logger.warning("routine loop error: {}", e)
        stop.wait(ROUTINE_POLL_SEC)
