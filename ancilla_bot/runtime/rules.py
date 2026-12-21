"""利用者の常設ルール（allow / ask / deny）とスコープ付き許可。変えられるのは利用者だけ（API 経由。ツールからは触れない）。"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from ancilla_bot.heartbeat.db import _conn, append_audit_log, ensure_schema

EFFECTS = ("local_read", "local_write", "external_read", "external_write", "send", "destructive", "privileged")
VERDICTS = ("allow", "ask", "deny")
_STRICT = {"deny": 0, "ask": 1, "allow": 2}
_FMT = "%Y-%m-%d %H:%M:%S"


def _now() -> str:
    return datetime.now().strftime(_FMT)


def _rows(sql: str, args: tuple = ()) -> list[dict[str, Any]]:
    ensure_schema()
    with _conn() as c:
        cur = c.execute(sql, args)
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]


def list_rules() -> list[dict[str, Any]]:
    return _rows("SELECT * FROM approval_rules ORDER BY id")


def list_permits() -> list[dict[str, Any]]:
    return _rows("SELECT * FROM approval_permits WHERE expires_at > ? ORDER BY id", (_now(),))


def validate_target(target: Any) -> bool:
    from ancilla_bot.runtime.capability import get_capability

    if not isinstance(target, str):
        return False
    if target.startswith("effect:"):
        return target[7:] in EFFECTS
    return get_capability(target) is not None


def create_rule(target: str, verdict: str, note: str = "", created_by: str = "user") -> dict[str, Any]:
    ensure_schema()
    with _conn() as c:
        rid = c.execute(
            "INSERT INTO approval_rules (target, verdict, note, created_by, created_at) VALUES (?, ?, ?, ?, ?)",
            (target, verdict, note, created_by, _now()),
        ).lastrowid
    append_audit_log("approval_rules", f"create rule id={rid} target={target} verdict={verdict}")
    return _rows("SELECT * FROM approval_rules WHERE id = ?", (rid,))[0]


def delete_rule(rule_id: int) -> bool:
    row = _rows("SELECT * FROM approval_rules WHERE id = ?", (rule_id,))
    if not row:
        return False
    with _conn() as c:
        c.execute("DELETE FROM approval_rules WHERE id = ?", (rule_id,))
    append_audit_log("approval_rules", f"delete rule id={rule_id} target={row[0]['target']} verdict={row[0]['verdict']}")
    return True


def create_permit(target: str, scope: str, hours: int) -> dict[str, Any]:
    ensure_schema()
    exp = (datetime.now() + timedelta(hours=hours)).strftime(_FMT)
    with _conn() as c:
        pid = c.execute(
            "INSERT INTO approval_permits (target, scope, expires_at, created_at) VALUES (?, ?, ?, ?)",
            (target, scope, exp, _now()),
        ).lastrowid
    append_audit_log("approval_rules", f"create permit id={pid} target={target} scope={scope}")
    return _rows("SELECT * FROM approval_permits WHERE id = ?", (pid,))[0]


def delete_permit(permit_id: int) -> bool:
    row = _rows("SELECT * FROM approval_permits WHERE id = ?", (permit_id,))
    if not row:
        return False
    with _conn() as c:
        c.execute("DELETE FROM approval_permits WHERE id = ?", (permit_id,))
    append_audit_log("approval_rules", f"delete permit id={permit_id} target={row[0]['target']} scope={row[0]['scope']}")
    return True


def match_rule(tool_name: str, effect: str) -> dict[str, Any] | None:
    """ツール名の完全一致が effect: より優先。同じ段で複数あれば厳しい方（deny > ask > allow）。"""
    for target in (tool_name, f"effect:{effect}"):
        hits = _rows("SELECT * FROM approval_rules WHERE target = ?", (target,))
        if hits:
            return min(hits, key=lambda r: _STRICT.get(r["verdict"], 0))  # 不明な値は deny 扱い
    return None


def active_permit(tool_name: str, scope: str) -> bool:
    return bool(_rows(
        "SELECT 1 FROM approval_permits WHERE target = ? AND scope = ? AND expires_at > ? LIMIT 1",
        (tool_name, scope, _now()),
    ))


def run_scope(run_id: str) -> str:
    """承認待ちの Run の許可の範囲: job の Run なら task:<id>、それ以外は conversation。"""
    r = _rows("SELECT task_id FROM agent_runs WHERE id = ?", (run_id,))
    tid = r[0]["task_id"] if r else None
    return f"task:{tid}" if tid is not None else "conversation"


def remember_approval(run_id: str, tool_name: str, kind: str, hours: int = 0) -> None:
    """承認に成功した（pending が approved になった）ときだけ、「いつも許可」か「このスコープで N 時間」を残す。"""
    if not _rows(
        "SELECT 1 FROM pending_approvals WHERE run_id = ? AND status = 'approved' LIMIT 1", (run_id,)
    ):
        return
    if kind == "always":
        create_rule(tool_name, "allow", note="承認時に「いつも許可」", created_by="user")
    else:
        create_permit(tool_name, run_scope(run_id), hours)
