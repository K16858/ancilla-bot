"""記録 API の中身（GET /api/v1/activity）。実際のツール呼び出し・承認・設定変更・HomeLab の操作を新しい順に並べる。"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from typing import Any

from ancilla_bot.heartbeat import db

KINDS = ("tool", "approval", "change", "homelab")
DEFAULT_LIMIT, MAX_LIMIT, SUMMARY_MAX = 100, 500, 200


def _at(v: str | None) -> str:
    return (v or "").replace(" ", "T")[:19]


def _short(v: Any) -> str:
    s = " ".join(str(v or "").split())
    return s if len(s) <= SUMMARY_MAX else s[: SUMMARY_MAX - 1] + "…"


def _input(raw: str) -> str:
    try:
        d = json.loads(raw)
    except ValueError:
        return raw
    return json.dumps(d, ensure_ascii=False) if d else ""


def _rows(c: sqlite3.Connection, kind: str, limit: int) -> list[dict]:
    if kind == "tool":
        sql = ("SELECT s.created_at, r.source, s.action, s.action_input_json, s.status FROM agent_run_steps s "
               "LEFT JOIN agent_runs r ON r.id = s.run_id WHERE s.action IS NOT NULL AND s.action != '' "
               "ORDER BY s.created_at DESC, s.id DESC LIMIT ?")
        return [{"at": _at(r[0]), "kind": kind, "source": r[1] or "", "name": r[2], "summary": _short(_input(r[3])), "status": r[4]}
                for r in c.execute(sql, (limit,))]
    if kind == "approval":
        sql = ("SELECT COALESCE(resolved_at, created_at), source, tool_name, resolved_by, status FROM pending_approvals "
               "ORDER BY COALESCE(resolved_at, created_at) DESC, id DESC LIMIT ?")
        return [{"at": _at(r[0]), "kind": kind, "source": r[1] or "", "name": r[2], "summary": _short(r[3]), "status": r[4]}
                for r in c.execute(sql, (limit,))]
    if kind == "change":
        sql = "SELECT created_at, tool_name, args_summary FROM audit_log ORDER BY created_at DESC, id DESC LIMIT ?"
        return [{"at": _at(r[0]), "kind": kind, "source": "", "name": r[1], "summary": _short(r[2]), "status": ""}
                for r in c.execute(sql, (limit,))]
    if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='action_log'").fetchone():
        return []
    sql = ("SELECT started_at, requested_by, action, target, decision, error FROM action_log "
           "ORDER BY started_at DESC, id DESC LIMIT ?")
    return [{"at": _at(r[0]), "kind": kind, "source": r[1], "name": r[2], "summary": _short(f"{r[3]} {r[5] or ''}"), "status": r[4]}
            for r in c.execute(sql, (limit,))]


def activity(kind: str = "", limit: str = "") -> tuple[int, Any]:
    if kind and kind not in KINDS:
        return 400, {"error": f"kind は {' / '.join(KINDS)} のいずれか"}
    try:
        n = int(limit) if limit else DEFAULT_LIMIT
    except ValueError:
        return 400, {"error": "limit は整数で指定してください"}
    n = max(1, min(n, MAX_LIMIT))
    db.ensure_schema()
    with closing(db._conn()) as c:
        items = [x for k in ([kind] if kind else KINDS) for x in _rows(c, k, n)]
    items.sort(key=lambda x: x["at"], reverse=True)  # 安定ソート。同時刻は種類の順
    return 200, items[:n]
