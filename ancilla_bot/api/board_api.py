"""利用者向けのボードの API の中身（/api/v1/board...）。各関数は (status, body)。

書き手は常に "user"（トークンの名前は使わない）。role の確認は server.py。
取りやめは /api/v1/tasks/{id}/cancel（inbox_api）。
"""

from __future__ import annotations

import re
from typing import Any

from ancilla_bot import board
from ancilla_bot.api.agent_api import _ID, _after, _mapped, _public, _str, _thread_no
from ancilla_bot.heartbeat import db


def _tasks(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """投稿に答える job は、終わって答えがスレッドに載ったものと取りやめたものを出さない。"""
    answered = board.answered_jobs()
    out = []
    for r in rows:
        t = _public(r)
        if not (r["reply_to"] and (t["status"] == "cancelled" or t["status"] == "completed" and r["id"] in answered)):
            out.append(t)
    return out


@_mapped
def get(path: str, q: dict[str, str]) -> tuple[int, dict]:
    if path == "/api/v1/board":
        # ほかの相手に頼んだ仕事と、ほかの相手から頼まれた仕事（利用者と Ancilla の間の job は受信箱に出る）
        rows = [r for r in board.tasks("user") if r["kind"] == "handoff" or r["owner"].startswith("agent:")]
        return 200, {"threads": board.threads("user", members=True), "tasks": _tasks(rows), "agents": board.agent_names()}
    if m := re.fullmatch(rf"/api/v1/board/threads/{_ID}", path):
        tid = int(m[1])
        got = board.read("user", tid, _after(q), board.MAX_READ)  # 無ければここで 404
        return 200, got | {
            "members": board.readers(tid)[1],
            "stopped": board.stopped(tid),
            "tasks": _tasks(board.tasks("user", tid)),
            "agents": board.agent_names(),
        }
    return 404, {"error": "not found"}


@_mapped
def post(path: str, data: dict) -> tuple[int, dict]:
    if path == "/api/v1/board/threads":
        got = board.post(
            "user", _str(data, "text"), thread_id=_thread_no(data), to=_str(data, "to", ""), title=_str(data, "title", "")
        )
        db.append_audit_log("inbox", f"board post {got['id']}")
        return 201, {"id": got["id"], "thread": got["thread_id"]}
    if path == "/api/v1/board/tasks":
        jid = board.create_task("user", _str(data, "content"), to=_str(data, "to"), thread_id=_thread_no(data))
        db.append_audit_log("inbox", f"board task {jid}")
        return 201, {"id": jid}
    return 404, {"error": "not found"}
