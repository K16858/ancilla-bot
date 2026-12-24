"""受信箱 API の中身（/api/v1/tasks, /api/v1/routines）。各関数は (status, body) を返す。操作は監査ログ（inbox）に残る。"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from typing import Any, Callable

from ancilla_bot.autonomy import routines
from ancilla_bot.heartbeat import db

MAX_REPLY = 2000
FINISHED_DAYS = 7
_JOB_COLS = "id, kind, content, status, progress, owner, source, artifacts, scheduled_at, created_at, completed, last_run_id"
_HANDOFF_COLS = ("assignee", "claimed_by", "thread_id", "result")


def _rows(sql: str, args: tuple = ()) -> list[dict[str, Any]]:
    db.ensure_schema()
    with closing(db._conn()) as c:
        c.row_factory = sqlite3.Row
        return [dict(r) for r in c.execute(sql, args)]


def list_tasks(include_finished: bool = False) -> tuple[int, dict]:
    since = (datetime.now() - timedelta(days=FINISHED_DAYS)).strftime("%Y-%m-%d %H:%M:%S")
    # 終わった行は完了時刻を持たないので、作成から7日以内のものを出す
    where = "(completed = 0 OR created_at >= ?)" if include_finished else "completed = 0"
    args = (since,) if include_finished else ()
    out: dict[str, list] = {"jobs": [], "handoffs": [], "todos": []}
    cols = f"{_JOB_COLS}, {', '.join(_HANDOFF_COLS)}"
    for r in _rows(f"SELECT {cols} FROM user_tasks WHERE {where} ORDER BY id", args):
        r["completed"] = bool(r["completed"])
        try:
            r["artifacts"] = json.loads(r["artifacts"])
        except ValueError:
            r["artifacts"] = []
        kind = r.pop("kind")
        if kind != "handoff":
            for k in _HANDOFF_COLS:
                if not (k == "thread_id" and kind == "job"):  # 画面が、ボードの job からスレッドへ行けるように
                    del r[k]
        out[{"job": "jobs", "handoff": "handoffs"}.get(kind, "todos")].append(r)
    out["agent_tasks"] = _rows(
        f"SELECT id, content, status, source, scheduled_at, created_at, completed FROM agent_tasks "
        f"WHERE source = 'self' AND {where} ORDER BY id",
        args,
    )
    return 200, out


def reply(task_id: int, text: Any) -> tuple[int, dict]:
    text = text.strip() if isinstance(text, str) else ""
    if not 1 <= len(text) <= MAX_REPLY:
        return 400, {"error": f"text は1〜{MAX_REPLY}文字で指定してください"}
    t = db.get_user_task(task_id)
    if t is None:
        return 404, {"error": "task not found"}
    if t["kind"] != "job" or t["status"] != "waiting_input":
        return 409, {"error": "入力待ちの job ではありません"}
    progress = f"{t['progress']}\n利用者の答え: {text}"
    db.update_user_task(task_id, status="pending", progress=progress, last_run_id=t["last_run_id"])  # 中で wake する
    db.append_audit_log("inbox", f"reply task {task_id}")
    return 200, {"ok": True}


def cancel(task_id: int, stop_running: Callable[[], bool] | None = None) -> tuple[int, dict]:
    t = db.get_user_task(task_id)
    if t is None:
        return 404, {"error": "task not found"}
    if t["completed"] or t["status"] in ("completed", "failed", "cancelled"):
        return 409, {"error": "すでに終わっています"}
    db.set_user_task_status([task_id], "cancelled")
    if t["kind"] == "job" and t["status"] == "in_progress" and stop_running is not None:
        stop_running()  # 動いている job の Run も止める（in_progress の job は同時に1つだけ）
    db.append_audit_log("inbox", f"cancel {t['kind']} {task_id}")
    return 200, {"ok": True}


def list_routines() -> tuple[int, list]:
    return 200, [routines._public(r) for r in routines.list_routines()]


def set_routine_enabled(routine_id: int, enabled: bool) -> tuple[int, dict]:
    r = routines.get_routine(routine_id)
    if r is None:
        return 404, {"error": "routine not found"}
    if enabled and r["draft"]:
        return 409, {"error": "下書きのルーチンは承認が要ります（/drafts で承認してください）"}
    db.append_audit_log("inbox", f"{'enable' if enabled else 'disable'} routine {routine_id}")
    return 200, routines._public(routines.set_enabled(routine_id, enabled))  # type: ignore[arg-type]


def delete_routine(routine_id: int) -> tuple[int, dict]:
    if not routines.delete_routine(routine_id):
        return 404, {"error": "routine not found"}
    db.append_audit_log("inbox", f"delete routine {routine_id}")
    return 200, {"ok": True}
