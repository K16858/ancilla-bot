"""外のエージェント（agent ロールのトークン）向けの API の中身（/api/v1/agent/...）。各関数は (status, body)。

依頼元はトークン名で、引数の名前は信じない。見える範囲と上限の判定は board.py にある。
"""

from __future__ import annotations

import functools
import re
from typing import Any, Callable

from ancilla_bot import board
from ancilla_bot.api import inbox_api, tokens
from ancilla_bot.heartbeat import db

_JOB_FIELDS = ("id", "content", "status", "progress", "artifacts", "created_at", "completed", "result")
_ID = r"([0-9]{1,18})"  # これより長い番号は SQLite に渡さず 404


def _mapped(fn: Callable[..., tuple[int, dict]]) -> Callable[..., tuple[int, dict]]:
    """BoardError などを HTTP の答えにする（利用者の入口 board_api も使う）。"""

    @functools.wraps(fn)
    def run(*args: Any, **kw: Any) -> tuple[int, dict]:
        try:
            return fn(*args, **kw)
        except board.BoardError as e:
            return e.status, {"error": e.message}
        except UnicodeError:  # 対になっていないサロゲートは保存できない
            return 400, {"error": "使えない文字が含まれています"}

    return run


def _entrance(fn: Callable[..., tuple[int, dict]]) -> Callable[..., tuple[int, dict]]:
    """入口の共通部分。予約した名前は断り、BoardError を HTTP の答えにする。"""
    mapped = _mapped(fn)

    @functools.wraps(fn)
    def run(name: str, *args: Any, **kw: Any) -> tuple[int, dict]:
        try:
            tokens._check_reserved(name, "agent")  # 予約より前に作ったトークンは、利用者や Ancilla として扱われてしまう
        except ValueError:
            return 403, {"error": "このトークンの名前はエージェントに使えません。別の名前で作り直してください（ancilla api token create <名前> --role agent）"}
        return mapped(name, *args, **kw)

    return run


def _public(row: dict[str, Any]) -> dict[str, Any]:
    out = {k: row[k] for k in _JOB_FIELDS}
    out.update({
        "from": row["owner"].removeprefix("agent:"),
        "to": row["assignee"] or "ancilla",
        "claimed_by": row["claimed_by"],
        "lease_until": row["lease_until"],
        "thread": row["thread_id"],
    })
    if row["kind"] == "job" and out["status"] in ("completed", "failed") and not out["result"]:
        # Run の途中で task_update が完了を記録し、最後の答えは Run の後に書く。その間は、まだ動いていると見せる
        out["status"], out["completed"] = "in_progress", False
    return out


def _str(data: dict, key: str, default: str | None = None) -> str:
    v = data.get(key, default)  # null は「省略」ではなく型の間違い
    if not isinstance(v, str):
        raise board.BoardError(400, f"{key} は文字列で指定してください")
    return v


def _thread_no(data: dict) -> int:
    v = data.get("thread", 0)
    if type(v) is not int or not 0 <= v < 2**63:
        raise board.BoardError(400, "thread は 0 以上の整数で指定してください")
    return v


def _after(q: dict[str, str]) -> int:
    v = q.get("after", "0")
    if not re.fullmatch(r"[0-9]{1,18}", v):
        raise board.BoardError(400, "after は 0 以上の整数で指定してください")
    return int(v)


@_entrance
def get(name: str, path: str, q: dict[str, str]) -> tuple[int, dict]:
    if path == "/api/v1/agent/jobs":
        return 200, {"jobs": [_public(r) for r in board.tasks(name)]}
    if m := re.fullmatch(rf"/api/v1/agent/jobs/{_ID}", path):
        return 200, _public(board.task(name, int(m[1])))
    if path == "/api/v1/agent/threads":
        return 200, {"threads": board.threads(name, _after(q)), "agents": [a for a in board.agent_names() if a != name]}
    if m := re.fullmatch(rf"/api/v1/agent/threads/{_ID}", path):
        return 200, board.read(name, int(m[1]), _after(q))
    return 404, {"error": "not found"}


@_entrance
def post(name: str, path: str, data: dict, *, stop_running: Callable[[], bool] | None = None) -> tuple[int, dict]:
    if path == "/api/v1/agent/jobs":
        jid = board.create_task(name, _str(data, "content"), to=_str(data, "to", "ancilla"), thread_id=_thread_no(data))
        db.append_audit_log("agent", f"job {jid} from {name}")
        return 201, {"id": jid, "status": _public(board.task(name, jid))["status"]}
    if m := re.fullmatch(rf"/api/v1/agent/jobs/{_ID}/claim", path):
        return 200, _public(board.claim(name, int(m[1])))
    if m := re.fullmatch(rf"/api/v1/agent/jobs/{_ID}/update", path):
        progress = _str(data, "progress") if "progress" in data else None
        row = board.update(
            name, int(m[1]), progress=progress, status=_str(data, "status", ""), result=_str(data, "result", "")
        )
        return 200, _public(row)
    if m := re.fullmatch(rf"/api/v1/agent/jobs/{_ID}/cancel", path):
        row = board.task(name, int(m[1]))  # 見えなければ 404
        if row["kind"] == "job" and row["owner"] == f"agent:{name}":
            return inbox_api.cancel(row["id"], stop_running=stop_running)  # 動いている Ancilla の Run も止める
        board.cancel(name, row["id"])  # 頼んだ相手でなければ 409
        return 200, {"ok": True}
    if path == "/api/v1/agent/threads":
        got = board.post(
            name, _str(data, "text"), thread_id=_thread_no(data), to=_str(data, "to", ""), title=_str(data, "title", "")
        )
        db.append_audit_log("agent", f"post {got['id']} from {name}")
        return 201, {"id": got["id"], "thread": got["thread_id"]}
    return 404, {"error": "not found"}
