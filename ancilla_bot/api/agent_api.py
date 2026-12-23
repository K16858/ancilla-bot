"""外のエージェント（agent ロールのトークン）向けの API の中身（/api/v1/agent/...）。各関数は (status, body)。

エージェントが見られるのは自分の job と自分の話題スレッドだけ（他のエージェントのものは 404）。
依頼元はトークン名。job の持ち主は agent:<名前>。
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from typing import Any, Callable

from ancilla_bot.api import inbox_api
from ancilla_bot.core import conversation
from ancilla_bot.core.execution import ConversationBusy
from ancilla_bot.core.run_context import run_agent
from ancilla_bot.heartbeat import db

MAX_TEXT = 4000
MAX_OPEN_JOBS = 20
_JOB_FIELDS = ("id", "content", "status", "progress", "artifacts", "created_at", "completed", "result")


def _public(row: dict[str, Any]) -> dict[str, Any]:
    out = {k: row.get(k) for k in _JOB_FIELDS}
    out["completed"] = bool(out["completed"])
    if out["status"] in ("completed", "failed") and not out["result"]:
        # Run の途中で task_update が完了を記録し、最後の答えは Run の後に書く。その間は、まだ動いていると見せる
        out["status"], out["completed"] = "in_progress", False
    try:
        out["artifacts"] = json.loads(out["artifacts"] or "[]")
    except ValueError:
        out["artifacts"] = []
    return out


def _text(data: dict, key: str) -> str | None:
    v = data.get(key)
    v = v.strip() if isinstance(v, str) else ""
    return v if 1 <= len(v) <= MAX_TEXT else None


def _mine(name: str, job_id: int) -> dict[str, Any] | None:
    t = db.get_user_task(job_id)
    return t if t and t["kind"] == "job" and t["owner"] == f"agent:{name}" else None


def _thread_id(name: str) -> int:
    return db.thread_for_external("mcp", name, f"{name}（エージェント）"[:100])[0]["id"]


def get(name: str, path: str, q: dict[str, str]) -> tuple[int, dict]:
    if path == "/api/v1/agent/jobs":
        since = (datetime.now() - timedelta(days=inbox_api.FINISHED_DAYS)).strftime("%Y-%m-%d %H:%M:%S")
        rows = inbox_api._rows(  # 終わった行は完了時刻を持たないので、作成から7日以内のものを出す
            "SELECT * FROM user_tasks WHERE kind = 'job' AND owner = ? AND (completed = 0 OR created_at >= ?) ORDER BY id DESC",
            (f"agent:{name}", since),
        )
        return 200, {"jobs": [_public(r) for r in rows]}
    if m := re.fullmatch(r"/api/v1/agent/jobs/(\d+)", path):
        t = _mine(name, int(m[1]))
        return (200, _public(t)) if t else (404, {"error": "job not found"})
    if path == "/api/v1/agent/thread":
        try:
            after = int(q.get("after") or 0)
            if after < 0:
                raise ValueError
        except ValueError:
            return 400, {"error": "after は 0 以上の整数で指定してください"}
        # ponytail: 番号は表示用の一覧の位置。履歴の圧縮で古い側が畳まれると前にずれる。ずれて困るなら ts で数える
        msgs = conversation.thread_messages(_thread_id(name))
        return 200, {"messages": msgs[after:], "next": len(msgs)}
    return 404, {"error": "not found"}


def post(
    name: str,
    path: str,
    data: dict,
    *,
    chat: Callable[..., str],
    stop_running: Callable[[], bool] | None = None,
) -> tuple[int, dict]:
    if path == "/api/v1/agent/jobs":
        content = _text(data, "content")
        if content is None:
            return 400, {"error": f"content は1〜{MAX_TEXT}文字で指定してください"}
        owner = f"agent:{name}"
        n = inbox_api._rows("SELECT COUNT(*) AS n FROM user_tasks WHERE kind = 'job' AND owner = ? AND completed = 0", (owner,))[0]["n"]
        if n >= MAX_OPEN_JOBS:
            return 429, {"error": f"終わっていない job が{MAX_OPEN_JOBS}件あります。終わってから頼んでください"}
        jid = db.create_user_task("job", content, datetime.now().strftime("%Y-%m-%d %H:%M:%S"), owner=owner, source="mcp")
        db.append_audit_log("agent", f"job {jid} from {name}")
        return 201, {"id": jid, "status": "pending"}
    if m := re.fullmatch(r"/api/v1/agent/jobs/(\d+)/cancel", path):
        if _mine(name, int(m[1])) is None:
            return 404, {"error": "job not found"}
        return inbox_api.cancel(int(m[1]), stop_running=stop_running)
    if path == "/api/v1/agent/thread":
        text = _text(data, "text")
        if text is None:
            return 400, {"error": f"text は1〜{MAX_TEXT}文字で指定してください"}
        tid = _thread_id(name)
        token = run_agent.set(name)  # 同期のチャネルなので、この中で走る Run に依頼元が伝わる
        try:
            reply = chat(text, None, channel="mcp", thread_id=tid)
        except ConversationBusy:
            return 409, {"ok": False, "error": "conversation busy"}
        finally:
            run_agent.reset(token)
        return 200, {"reply": reply, "thread_id": tid}
    return 404, {"error": "not found"}
