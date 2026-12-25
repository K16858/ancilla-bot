"""タスク（ユーザーの todo と、頼まれた背景の job）を作る・進めるツール。"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from ancilla_bot.core.run_context import current_run_id, current_source, is_autonomous, run_task_id
from ancilla_bot.heartbeat import db
from ancilla_bot.tools.schemas import _schema
from ancilla_bot.tools.spec import ToolSpec, register

_CLOSED = ("completed", "failed", "cancelled")
_OPEN_JOB = ("pending", "in_progress", "waiting_input")


def _artifact_paths(raw: list[str]) -> list[str] | str:
    """ワークスペース内に収まる相対パス（posix）へ直す。外に出るものがあればエラー文字列。"""
    from ancilla_bot.tools.workspace_io import _resolve, get_workspace_root, refusal

    root = get_workspace_root().resolve()
    out: list[str] = []
    for item in raw:
        p = _resolve(str(item).strip()) if str(item).strip() else None
        if p is None or p == root:
            return refusal(f"Error: artifact path must be inside the workspace: {item!r}")
        out.append(p.relative_to(root).as_posix())
    return out


def task_create(kind: str, content: str, scheduled_at: str = "", **kwargs: Any) -> str:
    _ = kwargs
    if is_autonomous():
        return "Error: autonomous runs cannot create tasks; ask the user instead."
    content = str(content or "").strip()
    if not content:
        return "Error: content is required."
    if kind not in ("todo", "job"):
        return "Error: kind must be 'todo' or 'job'."
    if not str(scheduled_at or "").strip():
        if kind == "todo":
            return "Error: scheduled_at is required for a todo (YYYY-MM-DD HH:MM:SS)."
        at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")  # job は今すぐ
    else:
        at = db._normalize_scheduled_at(scheduled_at)
        try:
            datetime.strptime(at, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return f"Error: scheduled_at must look like YYYY-MM-DD HH:MM:SS, got {scheduled_at!r}."
        err = db._past_scheduled_at_error(at) if kind == "todo" else ""  # 過去の時刻の job は今すぐ動かすだけ
        if err:
            return err
    tid = db.create_user_task(kind, content, at, source=current_source())
    return f"Created {kind} id={tid}."


def task_update(
    id: int,
    status: str = "",
    progress: str | None = None,
    artifacts: list[str] | None = None,
    **kwargs: Any,
) -> str:
    _ = kwargs
    row = db.get_user_task(id)
    if row is None:
        return f"Error: task {id} not found."
    cur = row["status"]
    if cur in _CLOSED:
        return f"Error: task {id} is already {cur} and cannot change."
    if status == "in_progress":
        return "Error: in_progress is set only by the background executor."
    own_job = row["kind"] == "job" and run_task_id.get() == int(id)
    if is_autonomous() and not own_job:  # 背景の実行者の Run は自律だが、自分の job だけは進められる
        return "Error: autonomous runs cannot change tasks."
    new_artifacts: list[str] | None = None
    if row["kind"] == "todo":
        if status not in ("completed", "cancelled"):
            return "Error: a todo can only be set to status 'completed' or 'cancelled'."
        if progress is not None or artifacts is not None:
            return "Error: progress and artifacts are only for jobs."
    elif row["kind"] == "handoff":  # 進めるのは引き受けた相手だけ
        if status != "cancelled" or progress is not None or artifacts is not None:
            return "Error: a handoff can only be set to status 'cancelled' here."
    elif own_job:  # job 自身の Run
        if cur != "in_progress":
            return f"Error: job {id} is {cur}, not in_progress."
        if status and status not in ("completed", "failed", "waiting_input"):
            return "Error: a running job can be set to completed, failed or waiting_input."
        if artifacts:
            paths = _artifact_paths(artifacts)
            if isinstance(paths, str):
                return paths
            new_artifacts = list(dict.fromkeys([*json.loads(row["artifacts"] or "[]"), *paths]))
    else:  # job をほかの Run（チャットなど）から触る
        if status == "cancelled":
            pass
        elif status == "pending" and cur == "waiting_input":
            pass
        else:
            return (
                "Error: jobs are advanced only by the background executor. From here you can set "
                "status 'cancelled', or 'pending' for a job in waiting_input (progress may carry the user's answer)."
            )
        if artifacts is not None:
            return "Error: artifacts are written only by the job's own run."
    db.update_user_task(
        int(id),
        status=status or None,
        progress=progress,
        artifacts=new_artifacts,
        last_run_id=current_run_id.get(),
    )
    return f"Updated task {id}" + (f" to {status}." if status else ".")


register(ToolSpec(
    "task_create",
    "Create a task. kind=todo: the user's own to-do with a due time (scheduled_at required; Ancilla only reminds). "
    "kind=job: work the user asked Ancilla to do in the background (scheduled_at optional, default now).",
    _schema(
        {
            "kind": {"type": "string", "enum": ["todo", "job"], "description": "todo or job"},
            "content": {"type": "string", "description": "What to do"},
            "scheduled_at": {"type": "string", "description": "YYYY-MM-DD HH:MM:SS"},
        },
        required=["kind", "content"],
    ),
    "local_write", "memory",
    task_create,
))

register(ToolSpec(
    "task_update",
    "Update a task by id. todo: set status completed (user says it is done) or cancelled. "
    "job: from chat only cancelled, or pending for a waiting_input job after the user answered; "
    "a job's own run sets progress, artifacts (workspace paths) and status completed|failed|waiting_input. "
    "handoff (work given to another agent): only cancelled.",
    _schema(
        {
            "id": {"type": "integer", "description": "Task id"},
            "status": {
                "type": "string",
                "enum": ["pending", "waiting_input", "completed", "failed", "cancelled"],
                "description": "New status",
            },
            "progress": {"type": "string", "description": "Progress note (jobs)"},
            "artifacts": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Workspace-relative output paths (jobs)",
            },
        },
        required=["id"],
    ),
    "local_write", "memory",
    task_update,
))
