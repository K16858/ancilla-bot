"""
SQLite: user_tasks, agent_tasks, reminders, finances, interests, audit_log。
ツールは manage_state 1 本で CRUD。Heartbeat 用は get_due_* / mark_* を利用。
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from ancilla_bot import settings
from ancilla_bot.heartbeat import migrations

# ツールから操作可能なテーブル（ホワイトリスト）
ALLOWED_TABLES = (
    "user_tasks",
    "agent_tasks",
    "reminders",
    "finances",
    "interests",
    "audit_log",
    "idle_memory",
    "memories",
    "working_memory",
    "procedures",
    "artifacts",
)


def get_db_path() -> Path:
    """Heartbeat 用 DB ファイルのパス。ANCILLA_CONVERSATION_DIR 配下の ancilla.db。"""
    return Path(settings.get("ANCILLA_CONVERSATION_DIR")) / "ancilla.db"


def _conn() -> sqlite3.Connection:
    path = get_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    return sqlite3.connect(str(path))


_SCHEMA_USER_TASKS = """
CREATE TABLE IF NOT EXISTS user_tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scheduled_at TEXT NOT NULL,
    content TEXT NOT NULL,
    completed INTEGER NOT NULL DEFAULT 0,
    owner TEXT NOT NULL DEFAULT 'user',
    source TEXT NOT NULL DEFAULT 'user',
    created_at TEXT NOT NULL
)
"""

_SCHEMA_AGENT_TASKS = """
CREATE TABLE IF NOT EXISTS agent_tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scheduled_at TEXT NOT NULL,
    content TEXT NOT NULL,
    completed INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT 'heartbeat',
    status TEXT NOT NULL DEFAULT 'pending',
    persona TEXT NOT NULL DEFAULT '',
    task_key TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
)
"""

# 既存 DB への後付けマイグレーション（カラムが無ければ追加）
_MIGRATE_AGENT_TASKS_SOURCE = (
    "ALTER TABLE agent_tasks ADD COLUMN source TEXT NOT NULL DEFAULT 'heartbeat'"
)
_MIGRATE_AGENT_TASKS_STATUS = (
    "ALTER TABLE agent_tasks ADD COLUMN status TEXT NOT NULL DEFAULT 'pending'"
)
_MIGRATE_AGENT_TASKS_PERSONA = (
    "ALTER TABLE agent_tasks ADD COLUMN persona TEXT NOT NULL DEFAULT ''"
)
_MIGRATE_AGENT_TASKS_TASK_KEY = (
    "ALTER TABLE agent_tasks ADD COLUMN task_key TEXT NOT NULL DEFAULT ''"
)
_MIGRATE_REMINDERS_TASK_KEY = (
    "ALTER TABLE reminders ADD COLUMN task_key TEXT NOT NULL DEFAULT ''"
)
_OWNERSHIP_MIGRATIONS = (
    ("user_tasks", "owner", "TEXT NOT NULL DEFAULT 'user'"),
    ("user_tasks", "source", "TEXT NOT NULL DEFAULT 'user'"),
    ("reminders", "owner", "TEXT NOT NULL DEFAULT 'user'"),
    ("reminders", "source", "TEXT NOT NULL DEFAULT 'user'"),
    ("reminders", "kind", "TEXT NOT NULL DEFAULT 'user_reminder'"),
)

_SCHEMA_REMINDERS = """
CREATE TABLE IF NOT EXISTS reminders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scheduled_at TEXT NOT NULL,
    content TEXT NOT NULL,
    completed INTEGER NOT NULL DEFAULT 0,
    owner TEXT NOT NULL DEFAULT 'user',
    source TEXT NOT NULL DEFAULT 'user',
    kind TEXT NOT NULL DEFAULT 'user_reminder',
    task_key TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
)
"""

_SCHEMA_FINANCES = """
CREATE TABLE IF NOT EXISTS finances (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    amount REAL NOT NULL,
    category TEXT NOT NULL,
    memo TEXT NOT NULL DEFAULT '',
    date TEXT NOT NULL,
    created_at TEXT NOT NULL
)
"""

_SCHEMA_INTERESTS = """
CREATE TABLE IF NOT EXISTS interests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'interested',
    url TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
)
"""

_SCHEMA_AUDIT_LOG = """
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tool_name TEXT NOT NULL,
    args_summary TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
)
"""

_SCHEMA_AGENT_RUNS = """
CREATE TABLE IF NOT EXISTS agent_runs (
    id TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    source TEXT NOT NULL,
    user_input TEXT NOT NULL,
    parent_run_id TEXT,
    last_error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    completed_at TEXT
)
"""

_SCHEMA_AGENT_RUN_STEPS = """
CREATE TABLE IF NOT EXISTS agent_run_steps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    turn_index INTEGER NOT NULL,
    status TEXT NOT NULL,
    thought TEXT NOT NULL DEFAULT '',
    action TEXT,
    action_input_json TEXT NOT NULL DEFAULT '{}',
    observation TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    completed_at TEXT,
    FOREIGN KEY(run_id) REFERENCES agent_runs(id)
)
"""

_SCHEMA_PENDING_APPROVALS = """
CREATE TABLE IF NOT EXISTS pending_approvals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    tool_name TEXT NOT NULL,
    args_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    turn_index INTEGER NOT NULL,
    step_id INTEGER NOT NULL,
    messages_json TEXT NOT NULL,
    assistant_raw TEXT NOT NULL DEFAULT '',
    assistant_message_json TEXT NOT NULL DEFAULT '',
    skill_loads_json TEXT NOT NULL DEFAULT '[]',
    source TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    resolved_at TEXT,
    resolved_by TEXT NOT NULL DEFAULT ''
)
"""


_SCHEMA_IDLE_MEMORY = """
CREATE TABLE IF NOT EXISTS idle_memory (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    subject TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
)
"""

_SCHEMA_WORKING_MEMORY = """
CREATE TABLE IF NOT EXISTS working_memory (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scope_type TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    task_key TEXT NOT NULL,
    goal TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT '',
    next_actions TEXT NOT NULL DEFAULT '',
    resources TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'open',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
)
"""

_SCHEMA_PROCEDURES = """
CREATE TABLE IF NOT EXISTS procedures (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scope_type TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    name TEXT NOT NULL,
    steps TEXT NOT NULL,
    evidence_id INTEGER,
    lifecycle TEXT NOT NULL DEFAULT 'active',
    supersedes INTEGER,
    created_at TEXT NOT NULL
)
"""

_SCHEMA_ARTIFACTS = """
CREATE TABLE IF NOT EXISTS artifacts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scope_type TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    name TEXT NOT NULL,
    uri TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    lifecycle TEXT NOT NULL DEFAULT 'active',
    supersedes INTEGER,
    created_at TEXT NOT NULL
)
"""


_SCHEMA_NOTIFICATION_SENDS = """
CREATE TABLE IF NOT EXISTS notification_sends (
    intent TEXT NOT NULL,
    subject_key TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (intent, subject_key)
)
"""

_SCHEMA_MEMORIES = """
CREATE TABLE IF NOT EXISTS memories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    subject TEXT NOT NULL DEFAULT '',
    predicate TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL,
    status TEXT NOT NULL,
    source_type TEXT NOT NULL,
    evidence_id INTEGER,
    confidence REAL,
    importance REAL,
    lifecycle TEXT NOT NULL DEFAULT 'active',
    supersedes INTEGER,
    expires_at TEXT,
    memory_key TEXT NOT NULL DEFAULT '',
    scope_type TEXT NOT NULL DEFAULT '',
    scope_id TEXT NOT NULL DEFAULT '',
    valid_from TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
)
"""

_MEMORY_COL_MIGRATIONS = (
    ("confidence", "REAL"),
    ("importance", "REAL"),
    ("lifecycle", "TEXT NOT NULL DEFAULT 'active'"),
    ("supersedes", "INTEGER"),
    ("expires_at", "TEXT"),
    ("memory_key", "TEXT NOT NULL DEFAULT ''"),
    ("predicate", "TEXT NOT NULL DEFAULT ''"),
    ("scope_type", "TEXT NOT NULL DEFAULT ''"),
    ("scope_id", "TEXT NOT NULL DEFAULT ''"),
    ("valid_from", "TEXT"),
)

_PROCEDURE_COL_MIGRATIONS = (
    ("lifecycle", "TEXT NOT NULL DEFAULT 'active'"),
    ("supersedes", "INTEGER"),
)

_ARTIFACT_COL_MIGRATIONS = (
    ("lifecycle", "TEXT NOT NULL DEFAULT 'active'"),
    ("supersedes", "INTEGER"),
)

_MEMORY_COLS = (
    "id, kind, subject, predicate, content, status, source_type, evidence_id, "
    "confidence, importance, lifecycle, supersedes, expires_at, memory_key, "
    "scope_type, scope_id, valid_from, created_at, updated_at"
)

_SCOPE_TYPES = frozenset({"global", "user", "project", "workspace", "task", "agent"})


def _parse_scope(payload: dict[str, Any], *, required: bool) -> tuple[str, str] | str:
    raw_type = str(payload.get("scope_type") or "").strip().lower()
    raw_id = str(payload.get("scope_id") or "").strip()
    if not raw_type and not raw_id:
        if required:
            return "Error: scope_type and scope_id are required."
        return "", ""
    if not raw_type or not raw_id:
        return "Error: scope_type and scope_id must both be set."
    if raw_type not in _SCOPE_TYPES:
        return f"Error: scope_type must be one of {sorted(_SCOPE_TYPES)}."
    return raw_type, raw_id


def ensure_schema() -> None:
    """全テーブルがなければ作成する。既存テーブルへのマイグレーションも実行。"""
    with _conn() as c:
        c.executescript(_SCHEMA_USER_TASKS)
        c.executescript(_SCHEMA_AGENT_TASKS)
        c.executescript(_SCHEMA_REMINDERS)
        c.executescript(_SCHEMA_FINANCES)
        c.executescript(_SCHEMA_INTERESTS)
        c.executescript(_SCHEMA_AUDIT_LOG)
        c.executescript(_SCHEMA_AGENT_RUNS)
        c.executescript(_SCHEMA_AGENT_RUN_STEPS)
        c.executescript(_SCHEMA_PENDING_APPROVALS)
        c.executescript(_SCHEMA_NOTIFICATION_SENDS)
        c.executescript(_SCHEMA_IDLE_MEMORY)
        c.executescript(_SCHEMA_WORKING_MEMORY)
        c.executescript(_SCHEMA_PROCEDURES)
        c.executescript(_SCHEMA_ARTIFACTS)
        c.executescript(_SCHEMA_MEMORIES)
        for sql in (
            _MIGRATE_AGENT_TASKS_SOURCE,
            _MIGRATE_AGENT_TASKS_STATUS,
            _MIGRATE_AGENT_TASKS_PERSONA,
            _MIGRATE_AGENT_TASKS_TASK_KEY,
            _MIGRATE_REMINDERS_TASK_KEY,
        ):
            try:
                c.execute(sql)
            except sqlite3.OperationalError:
                pass
        for table, column, spec in _OWNERSHIP_MIGRATIONS:
            try:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {column} {spec}")
            except sqlite3.OperationalError:
                pass
        for column, spec in _MEMORY_COL_MIGRATIONS:
            try:
                c.execute(f"ALTER TABLE memories ADD COLUMN {column} {spec}")
            except sqlite3.OperationalError:
                pass
        for column, spec in _PROCEDURE_COL_MIGRATIONS:
            try:
                c.execute(f"ALTER TABLE procedures ADD COLUMN {column} {spec}")
            except sqlite3.OperationalError:
                pass
        for column, spec in _ARTIFACT_COL_MIGRATIONS:
            try:
                c.execute(f"ALTER TABLE artifacts ADD COLUMN {column} {spec}")
            except sqlite3.OperationalError:
                pass
        try:
            c.execute(
                "ALTER TABLE pending_approvals ADD COLUMN skill_loads_json "
                "TEXT NOT NULL DEFAULT '[]'"
            )
        except sqlite3.OperationalError:
            pass
        try:
            c.execute("ALTER TABLE pending_approvals ADD COLUMN resolved_by TEXT NOT NULL DEFAULT ''")
        except sqlite3.OperationalError:
            pass
        migrations.apply(c)  # 番号付きマイグレーション（最新なら user_version を読むだけ）


def append_audit_log(tool_name: str, args_summary: str = "") -> None:
    """ランタイム用: ツール呼び出し + 引数を記録。"""
    try:
        ensure_schema()
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        s = (args_summary or "")[:500]
        with _conn() as c:
            c.execute(
                "INSERT INTO audit_log (tool_name, args_summary, created_at) VALUES (?, ?, ?)",
                (tool_name.strip() or "unknown", s, now),
            )
    except Exception:
        pass


def _row_to_dict(cursor: sqlite3.Cursor, row: tuple) -> dict[str, Any]:
    names = [d[0] for d in cursor.description]
    return dict(zip(names, row))


def create_agent_run(
    run_id: str,
    *,
    source: str,
    user_input: str,
    parent_run_id: str | None = None,
) -> None:
    ensure_schema()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with _conn() as c:
        c.execute(
            "INSERT INTO agent_runs "
            "(id, status, source, user_input, parent_run_id, created_at, updated_at) "
            "VALUES (?, 'running', ?, ?, ?, ?, ?)",
            (run_id, source, user_input, parent_run_id, now, now),
        )


def update_agent_run_status(
    run_id: str,
    status: str,
    *,
    last_error: str = "",
) -> None:
    ensure_schema()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    completed_at = now if status in {"completed", "failed", "cancelled", "max_turns", "repeated"} else None
    with _conn() as c:
        c.execute(
            "UPDATE agent_runs "
            "SET status = ?, last_error = ?, updated_at = ?, completed_at = ? "
            "WHERE id = ?",
            (status, last_error, now, completed_at, run_id),
        )


def mark_run_read_external(run_id: str) -> None:
    ensure_schema()
    with _conn() as c:
        c.execute("UPDATE agent_runs SET read_external = 1 WHERE id = ?", (run_id,))


def run_read_external(run_id: str | None) -> bool:
    if not run_id:
        return False
    ensure_schema()
    with _conn() as c:
        row = c.execute("SELECT read_external FROM agent_runs WHERE id = ?", (run_id,)).fetchone()
    return bool(row and row[0])


def _task_from_outside(row: dict[str, Any]) -> bool:
    """仕事の行に外の人が書いた文が入りうるか（ほかのエージェントやメールの依頼、外のものを読んだ Run の途中経過）。"""
    owner = str(row["owner"])
    # handoff の progress と result は、持ち主が user でも引き受けた相手が書く
    return row.get("kind") == "handoff" or owner == "mail" or owner.startswith("agent:") or task_read_external(row["id"])


def task_read_external(task_id: int) -> bool:
    """job に紐付いた Run のどれかが外のものを読んだか（前の Run の記録を渡す先の Run に印を引き継ぐ）。"""
    ensure_schema()
    with _conn() as c:
        row = c.execute(
            "SELECT 1 FROM agent_runs WHERE task_id = ? AND read_external = 1 LIMIT 1", (int(task_id),)
        ).fetchone()
    return row is not None


def create_agent_run_step(
    run_id: str,
    *,
    turn_index: int,
    status: str,
    thought: str = "",
    action: str | None = None,
    action_input: dict[str, Any] | None = None,
) -> int:
    ensure_schema()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    action_input_json = json.dumps(action_input or {}, ensure_ascii=False, default=str)
    with _conn() as c:
        cur = c.execute(
            "INSERT INTO agent_run_steps "
            "(run_id, turn_index, status, thought, action, action_input_json, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (run_id, turn_index, status, thought, action, action_input_json, now),
        )
        return int(cur.lastrowid)


def complete_agent_run_step(
    step_id: int,
    status: str,
    *,
    observation: str = "",
    error: str = "",
) -> None:
    ensure_schema()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with _conn() as c:
        c.execute(
            "UPDATE agent_run_steps "
            "SET status = ?, observation = ?, error = ?, completed_at = ? "
            "WHERE id = ?",
            (status, observation, error, now, step_id),
        )


def list_agent_runs(limit: int = 20) -> list[dict[str, Any]]:
    ensure_schema()
    with _conn() as c:
        cur = c.execute(
            "SELECT id, status, source, user_input, parent_run_id, last_error, "
            "created_at, updated_at, completed_at, read_external "
            "FROM agent_runs ORDER BY created_at DESC LIMIT ?",
            (limit,),
        )
        return [_row_to_dict(cur, row) for row in cur.fetchall()]


def get_agent_run(run_id: str) -> dict[str, Any] | None:
    ensure_schema()
    with _conn() as c:
        cur = c.execute(
            "SELECT id, status, source, user_input, parent_run_id, last_error, "
            "created_at, updated_at, completed_at, read_external, task_id "
            "FROM agent_runs WHERE id = ?",
            (run_id,),
        )
        row = cur.fetchone()
        return _row_to_dict(cur, row) if row else None


def list_agent_run_steps(run_id: str) -> list[dict[str, Any]]:
    ensure_schema()
    with _conn() as c:
        cur = c.execute(
            "SELECT id, run_id, turn_index, status, thought, action, action_input_json, "
            "observation, error, created_at, completed_at "
            "FROM agent_run_steps WHERE run_id = ? ORDER BY turn_index ASC, id ASC",
            (run_id,),
        )
        return [_row_to_dict(cur, row) for row in cur.fetchall()]


def list_task_run_steps(task_id: int) -> list[dict[str, Any]]:
    """job に紐付いた全 Run の記録済みステップ（古い Run から、ターン順）。"""
    ensure_schema()
    with _conn() as c:
        cur = c.execute(
            "SELECT s.turn_index, s.status, s.action, s.observation, s.error, s.action_input_json, "
            "EXISTS(SELECT 1 FROM pending_approvals p WHERE p.step_id = s.id AND p.status = 'approved') AS approved "
            "FROM agent_run_steps s JOIN agent_runs r ON r.id = s.run_id "
            "WHERE r.task_id = ? ORDER BY r.created_at, r.rowid, s.turn_index, s.id",
            (int(task_id),),
        )
        return [_row_to_dict(cur, row) for row in cur.fetchall()]


def create_pending_approval(
    *,
    run_id: str,
    tool_name: str,
    args: dict[str, Any],
    turn_index: int,
    step_id: int,
    messages: list[dict[str, Any]],
    assistant_raw: str = "",
    assistant_message: dict[str, Any] | None = None,
    source: str = "",
) -> int:
    import json

    ensure_schema()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with _conn() as c:
        cur = c.execute(
            "INSERT INTO pending_approvals "
            "(run_id, tool_name, args_json, status, turn_index, step_id, messages_json, "
            "assistant_raw, assistant_message_json, source, created_at) "
            "VALUES (?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?, ?)",
            (
                run_id,
                tool_name,
                json.dumps(args, ensure_ascii=False),
                turn_index,
                step_id,
                json.dumps(messages, ensure_ascii=False, default=str),
                assistant_raw or "",
                json.dumps(assistant_message, ensure_ascii=False, default=str)
                if assistant_message
                else "",
                source or "",
                now,
            ),
        )
        return int(cur.lastrowid)


def get_pending_approval(run_id: str) -> dict[str, Any] | None:
    import json

    ensure_schema()
    with _conn() as c:
        cur = c.execute(
            "SELECT id, run_id, tool_name, args_json, status, turn_index, step_id, "
            "messages_json, assistant_raw, assistant_message_json, "
            "source, created_at, resolved_at "
            "FROM pending_approvals WHERE run_id = ? AND status = 'pending' "
            "ORDER BY id DESC LIMIT 1",
            (run_id,),
        )
        row = cur.fetchone()
        if not row:
            return None
        data = _row_to_dict(cur, row)
        data["args"] = json.loads(data.pop("args_json") or "{}")
        data["messages"] = json.loads(data.pop("messages_json") or "[]")
        raw_am = data.pop("assistant_message_json") or ""
        data["assistant_message"] = json.loads(raw_am) if raw_am else None
        return data


def resolve_pending_approval(approval_id: int, status: str) -> None:
    ensure_schema()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with _conn() as c:
        c.execute(
            "UPDATE pending_approvals SET status = ?, resolved_at = ? WHERE id = ?",
            (status, now, approval_id),
        )


def claim_pending_approval(approval_id: int, by: str) -> bool:
    """pending -> claimed を原子的に行う。勝った 1 者だけ True（二重承認・承認と却下の競合を防ぐ）。"""
    ensure_schema()
    with _conn() as c:
        cur = c.execute(
            "UPDATE pending_approvals SET status = 'claimed', resolved_by = ? WHERE id = ? AND status = 'pending'",
            (by, approval_id),
        )
        return cur.rowcount == 1


def list_pending_approvals() -> list[dict[str, Any]]:
    ensure_schema()
    with _conn() as c:
        cur = c.execute(
            "SELECT run_id, tool_name, args_json, source, created_at FROM pending_approvals "
            "WHERE status = 'pending' ORDER BY id"
        )
        return [_row_to_dict(cur, r) for r in cur.fetchall()]


def pending_approvals_signature() -> list[tuple]:
    ensure_schema()
    with _conn() as c:
        return [tuple(r) for r in c.execute("SELECT id, status FROM pending_approvals ORDER BY id")]


def _get_due_from_table(table: str, *, at: datetime | None = None) -> list[dict[str, Any]]:
    """共通: 指定テーブルから due 行を取得（tasks 系・reminders 用）。
    agent_tasks は source='heartbeat' のみ取得（source='self' は heartbeat で発火しない）。
    """
    at = at or datetime.now()
    ts = at.strftime("%Y-%m-%d %H:%M:%S")
    ensure_schema()
    with _conn() as conn:
        if table == "agent_tasks":
            cur = conn.execute(
                "SELECT id, scheduled_at, content, completed, source, status, persona, task_key, created_at "
                "FROM agent_tasks "
                "WHERE datetime(scheduled_at) <= datetime(?) AND completed = 0 AND source = 'heartbeat' "
                "AND status != 'in_progress' "
                "ORDER BY scheduled_at ASC",
                (ts,),
            )
        else:
            extra = ", owner, source, kind, task_key" if table == "reminders" else ", owner, source"
            # user_tasks は未通知の todo だけ（job は背景の実行者が扱うので heartbeat は拾わない）
            only_todo = " AND kind = 'todo' AND status = 'pending' AND notified_at = ''" if table == "user_tasks" else ""
            cur = conn.execute(
                f"SELECT id, scheduled_at, content, completed, created_at{extra} FROM {table} "
                f"WHERE datetime(scheduled_at) <= datetime(?) AND completed = 0{only_todo} ORDER BY scheduled_at ASC",
                (ts,),
            )
        rows = cur.fetchall()
        results = [_row_to_dict(cur, r) for r in rows]
        for r in results:
            r["_table"] = table
        return results


def _wake() -> None:
    """予定の作成・時刻・状態が変わったので、待機中のループを起こす（記録はしない）。"""
    from ancilla_bot.core import events

    events.wake()


def next_future_due(at: datetime) -> datetime | None:
    """fast ハートビートが拾う行（get_due_* と同じ条件）のうち、at より後でいちばん早い予定時刻。"""
    ensure_schema()
    ts = at.strftime("%Y-%m-%d %H:%M:%S")
    with _conn() as c:
        row = c.execute(
            "SELECT MIN(t) FROM ("
            "SELECT datetime(scheduled_at) AS t FROM user_tasks WHERE completed = 0 AND kind = 'todo' "
            "AND status = 'pending' AND notified_at = '' "
            "UNION ALL SELECT datetime(scheduled_at) FROM agent_tasks WHERE completed = 0 AND source = 'heartbeat' "
            "AND status != 'in_progress' "
            "UNION ALL SELECT datetime(scheduled_at) FROM reminders WHERE completed = 0"
            ") WHERE t > datetime(?)",
            (ts,),
        ).fetchone()
    return datetime.strptime(row[0], "%Y-%m-%d %H:%M:%S") if row and row[0] else None


def next_future_job(at: datetime) -> datetime | None:
    """next_pending_job と同じ条件の job のうち、at より後でいちばん早い予定時刻。"""
    ensure_schema()
    with _conn() as c:
        row = c.execute(
            "SELECT MIN(datetime(scheduled_at)) FROM user_tasks WHERE kind = 'job' AND status = 'pending' "
            "AND datetime(scheduled_at) > datetime(?)",
            (at.strftime("%Y-%m-%d %H:%M:%S"),),
        ).fetchone()
    return datetime.strptime(row[0], "%Y-%m-%d %H:%M:%S") if row and row[0] else None


def get_due_tasks(*, at: datetime | None = None) -> list[dict[str, Any]]:
    """
    実行予定時刻 <= at かつ未完了の user_tasks / agent_tasks をまとめて返す。
    at 省略時は現在時刻。0 件なら LLM に触れず return する用途。
    agent_tasks の status=in_progress は対象外。再開は wakeup が行う。
    """
    tasks: list[dict[str, Any]] = []
    tasks.extend(_get_due_from_table("user_tasks", at=at))
    tasks.extend(_get_due_from_table("agent_tasks", at=at))
    return tasks


def get_agent_task_by_key(task_key: str) -> dict[str, Any] | None:
    key = str(task_key or "").strip()
    if not key:
        return None
    ensure_schema()
    with _conn() as conn:
        cur = conn.execute(
            "SELECT id, scheduled_at, content, completed, source, status, persona, task_key, created_at "
            "FROM agent_tasks WHERE task_key = ? ORDER BY id DESC LIMIT 1",
            (key,),
        )
        row = cur.fetchone()
        return _row_to_dict(cur, row) if row else None


def get_open_working_memory(task_key: str) -> dict[str, Any] | None:
    """task_key の open Working Memory。scope_type=task, scope_id=task_key。"""
    key = str(task_key or "").strip()
    if not key:
        return None
    ensure_schema()
    with _conn() as conn:
        cur = conn.execute(
            "SELECT id, scope_type, scope_id, task_key, goal, state, next_actions, resources, status "
            "FROM working_memory "
            "WHERE scope_type = 'task' AND scope_id = ? AND task_key = ? AND status = 'open' "
            "ORDER BY id DESC LIMIT 1",
            (key, key),
        )
        row = cur.fetchone()
        return _row_to_dict(cur, row) if row else None


def ensure_open_working_memory(task_key: str, *, goal: str = "") -> str:
    """task_key の open Working Memory が無ければ1件作る。既存なら空文字。"""
    key = str(task_key or "").strip()
    if not key:
        return ""
    if get_open_working_memory(key):
        return ""
    return manage_state(
        "working_memory",
        "insert",
        {
            "scope_type": "task",
            "scope_id": key,
            "task_key": key,
            "goal": goal,
            "status": "open",
        },
    )


def settle_agent_task_after_run(task_id: int, task_key: str) -> str:
    """open Working Memory が残っていれば in_progress。無ければ完了。"""
    key = str(task_key or "").strip()
    if key and get_open_working_memory(key):
        ensure_schema()
        with _conn() as c:
            c.execute(
                "UPDATE agent_tasks SET status = 'in_progress' WHERE id = ?",
                (int(task_id),),
            )
        return "in_progress"
    mark_agent_tasks_completed([int(task_id)])
    return "completed"


def wakeup_resume(wakeups: list[dict[str, Any]]) -> tuple[str, str]:
    """wakeup 群から復元する (persona, task_key)。一意でないときは空。"""
    keys: list[str] = []
    personas: set[str] = set()
    for row in wakeups:
        key = str(row.get("task_key") or "").strip()
        if not key:
            continue
        keys.append(key)
        task = get_agent_task_by_key(key)
        persona = str((task or {}).get("persona") or "").strip()
        if persona:
            personas.add(persona)
    task_key = keys[0] if keys and len(set(keys)) == 1 else ""
    persona = next(iter(personas)) if len(personas) == 1 else ""
    return persona, task_key


def get_due_reminders(*, at: datetime | None = None, kind: str | None = None) -> list[dict[str, Any]]:
    """
    実行予定時刻 <= at かつ未完了の reminders を返す。
    kind を指定するとその kind だけ。
    """
    rows = _get_due_from_table("reminders", at=at)
    if kind is None:
        return rows
    return [r for r in rows if str(r.get("kind") or "user_reminder") == kind]


def has_due_work(*, at: datetime | None = None) -> bool:
    """いま実行すべきタスクまたはリマインダーが 1 件以上あるか。"""
    tasks = get_due_tasks(at=at)
    reminders = get_due_reminders(at=at)
    return len(tasks) > 0 or len(reminders) > 0


USER_TASK_STATUSES = ("pending", "in_progress", "waiting_input", "completed", "failed", "cancelled")
_USER_TASK_CLOSED = ("completed", "failed", "cancelled")


def set_user_task_status(task_ids: list[int], status: str) -> None:
    """user_tasks の status を書き、completed を揃える（完了・失敗・取消なら 1、それ以外は 0）。"""
    if status not in USER_TASK_STATUSES:
        raise ValueError(f"unknown task status: {status}")
    if not task_ids:
        return
    ensure_schema()
    with _conn() as c:
        placeholders = ",".join("?" * len(task_ids))
        c.execute(
            f"UPDATE user_tasks SET status = ?, completed = ? WHERE id IN ({placeholders})",
            [status, int(status in _USER_TASK_CLOSED), *task_ids],
        )
    _wake()


def mark_user_tasks_notified(task_ids: list[int]) -> None:
    """todo に通知した印（notified_at）を付ける。完了にはしない。"""
    if not task_ids:
        return
    ensure_schema()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with _conn() as c:
        c.execute(
            f"UPDATE user_tasks SET notified_at = ? WHERE id IN ({','.join('?' * len(task_ids))})",
            [now, *task_ids],
        )


def create_user_task(kind: str, content: str, scheduled_at: str, *, owner: str = "user", source: str = "user") -> int:
    """user_tasks に todo / job を1件作り id を返す。"""
    ensure_schema()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with _conn() as c:
        cur = c.execute(
            "INSERT INTO user_tasks (scheduled_at, content, completed, owner, source, kind, created_at) "
            "VALUES (?, ?, 0, ?, ?, ?, ?)",
            (scheduled_at, content, owner, source, kind, now),
        )
        task_id = int(cur.lastrowid)
    _wake()
    return task_id


def get_user_task(task_id: int) -> dict[str, Any] | None:
    ensure_schema()
    with _conn() as c:
        cur = c.execute("SELECT * FROM user_tasks WHERE id = ?", (int(task_id),))
        row = cur.fetchone()
        return _row_to_dict(cur, row) if row else None


def list_threads() -> list[dict[str, Any]]:
    """スレッド一覧。メインが先頭、あとは更新が新しい順。"""
    ensure_schema()
    with _conn() as c:
        cur = c.execute(
            "SELECT * FROM threads ORDER BY kind = 'main' DESC, updated_at DESC, id DESC"
        )
        return [_row_to_dict(cur, row) for row in cur.fetchall()]


def get_thread(thread_id: int) -> dict[str, Any] | None:
    """スレッドを1件返す。なければ None。"""
    ensure_schema()
    with _conn() as c:
        cur = c.execute("SELECT * FROM threads WHERE id = ?", (int(thread_id),))
        row = cur.fetchone()
        return _row_to_dict(cur, row) if row else None


def create_thread(title: str) -> dict[str, Any]:
    """話題スレッド（topic）を作って返す。題が空なら ValueError。"""
    title = (title or "").strip()
    if not title:
        raise ValueError("スレッドの題が空です")
    ensure_schema()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with _conn() as c:
        cur = c.execute(
            "INSERT INTO threads (kind, title, created_at, updated_at) VALUES ('topic', ?, ?, ?)",
            (title, now, now),
        )
        new_id = int(cur.lastrowid)
    return get_thread(new_id)  # type: ignore[return-value]


def thread_for_external(channel: str, external_id: str, title: str) -> tuple[dict[str, Any], bool]:
    """外部（Discord / Slack）のスレッドに対応する話題スレッドを返す。無ければ作って対応を記録する。(スレッド, 作ったか)。"""
    title = (title or "").strip()
    if not title:
        raise ValueError("スレッドの題が空です")
    ensure_schema()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with _conn() as c:
        c.execute("BEGIN IMMEDIATE")  # 同時に2件来ても1つだけ作る
        row = c.execute(
            "SELECT thread_id FROM channel_threads WHERE channel = ? AND external_id = ?", (channel, external_id)
        ).fetchone()
        created = row is None
        if created:
            tid = int(
                c.execute(
                    "INSERT INTO threads (kind, title, created_at, updated_at) VALUES ('topic', ?, ?, ?)",
                    (title, now, now),
                ).lastrowid
            )
            c.execute(
                "INSERT INTO channel_threads (channel, external_id, thread_id, created_at) VALUES (?, ?, ?, ?)",
                (channel, external_id, tid, now),
            )
        else:
            tid = int(row[0])
    return get_thread(tid), created  # type: ignore[return-value]


def touch_thread(thread_id: int) -> None:
    """スレッドの updated_at を今にする。"""
    ensure_schema()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with _conn() as c:
        c.execute("UPDATE threads SET updated_at = ? WHERE id = ?", (now, int(thread_id)))


def update_user_task(
    task_id: int,
    *,
    status: str | None = None,
    progress: str | None = None,
    artifacts: list[str] | None = None,
    last_run_id: str = "",
) -> None:
    """status / progress / artifacts のうち渡されたものを書く。status を書くなら completed も揃える。"""
    if status is not None and status not in USER_TASK_STATUSES:
        raise ValueError(f"unknown task status: {status}")
    sets: list[str] = ["last_run_id = ?"]
    vals: list[Any] = [last_run_id]
    if status is not None:
        sets += ["status = ?", "completed = ?"]
        vals += [status, int(status in _USER_TASK_CLOSED)]
    if progress is not None:
        sets.append("progress = ?")
        vals.append(progress)
    if artifacts is not None:
        sets.append("artifacts = ?")
        vals.append(json.dumps(artifacts, ensure_ascii=False))
    ensure_schema()
    with _conn() as c:
        c.execute(f"UPDATE user_tasks SET {', '.join(sets)} WHERE id = ?", [*vals, int(task_id)])
    _wake()


def start_job(task_id: int) -> bool:
    """job を pending から in_progress にする（背景の実行者だけが呼ぶ）。取れたら True。"""
    ensure_schema()
    with _conn() as c:
        cur = c.execute(
            "UPDATE user_tasks SET status = 'in_progress' WHERE id = ? AND kind = 'job' AND status = 'pending'",
            (int(task_id),),
        )
        return bool(cur.rowcount)


def link_run_to_task(run_id: str, task_id: int) -> None:
    """Run を job に紐付ける（agent_runs.task_id と user_tasks.last_run_id）。"""
    ensure_schema()
    with _conn() as c:
        c.execute("UPDATE agent_runs SET task_id = ? WHERE id = ?", (int(task_id), run_id))
        c.execute("UPDATE user_tasks SET last_run_id = ? WHERE id = ?", (run_id, int(task_id)))


def next_pending_job(at: datetime) -> dict[str, Any] | None:
    """実行予定時刻を過ぎた pending の job のうち、いちばん古いもの。"""
    ensure_schema()
    with _conn() as c:
        cur = c.execute(
            "SELECT * FROM user_tasks WHERE kind = 'job' AND status = 'pending' "
            "AND datetime(scheduled_at) <= datetime(?) ORDER BY scheduled_at ASC, id ASC LIMIT 1",
            (at.strftime("%Y-%m-%d %H:%M:%S"),),
        )
        row = cur.fetchone()
        return _row_to_dict(cur, row) if row else None


def set_job_result(task_id: int, result: str) -> None:
    """job の最終の答えを書く。"""
    ensure_schema()
    with _conn() as c:
        c.execute("UPDATE user_tasks SET result = ? WHERE id = ?", (result, int(task_id)))


def settle_running_job(task_id: int, status: str, progress: str | None = None) -> bool:
    """in_progress の job だけ status（と progress）を書く。手元で取り消された job は書き換えない。"""
    if status not in USER_TASK_STATUSES:
        raise ValueError(f"unknown task status: {status}")
    ensure_schema()
    sets, vals = ["status = ?", "completed = ?"], [status, int(status in _USER_TASK_CLOSED)]
    if progress is not None:
        sets.append("progress = ?")
        vals.append(progress)
    with _conn() as c:
        cur = c.execute(
            f"UPDATE user_tasks SET {', '.join(sets)} WHERE id = ? AND kind = 'job' AND status = 'in_progress'",
            [*vals, int(task_id)],
        )
        return bool(cur.rowcount)


def latest_task_run(task_id: int) -> dict[str, Any] | None:
    """job に紐付いたいちばん新しい Run。"""
    ensure_schema()
    with _conn() as c:
        cur = c.execute(
            "SELECT id, status, last_error FROM agent_runs WHERE task_id = ? ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (int(task_id),),
        )
        row = cur.fetchone()
        return _row_to_dict(cur, row) if row else None


def add_job_note(task_id: int, note: str, *, replace: str = "", resume: bool = False) -> None:
    """終わっていない job の progress に1行書く。replace の行があれば置き換える。resume なら waiting_input を pending に戻す。"""
    ensure_schema()
    status = "CASE WHEN status = 'waiting_input' THEN 'pending' ELSE status END" if resume else "status"
    with _conn() as c:
        c.execute(
            f"UPDATE user_tasks SET status = {status}, progress = CASE "
            "WHEN ? != '' AND instr(progress, ?) > 0 THEN replace(progress, ?, ?) "
            "WHEN progress = '' THEN ? ELSE progress || char(10) || ? END "
            "WHERE id = ? AND kind = 'job' AND status IN ('pending', 'in_progress', 'waiting_input')",
            (replace, replace, replace, note, note, note, int(task_id)),
        )
    _wake()


def unsettled_agent_jobs() -> list[int]:
    """終わりを記録した後、答えを残す前に Core が落ちた、ほかの相手の job（相手には、まだ動いているように見える）。"""
    ensure_schema()
    with _conn() as c:
        return [r[0] for r in c.execute(
            "SELECT id FROM user_tasks WHERE kind = 'job' AND status IN ('completed', 'failed') AND result = '' "
            "AND (owner LIKE 'agent:%' OR thread_id <> 0)"
        )]


def requeue_running_jobs() -> int:
    """in_progress のまま残った job（落ちた・再起動した）を pending に戻す。戻した件数を返す。"""
    ensure_schema()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with _conn() as c:
        # 取り残された running の Run を、job を戻す前に中断扱いにする
        c.execute(
            "UPDATE agent_runs SET status = 'cancelled', last_error = 'Core が止まって中断した', "
            "updated_at = ?, completed_at = ? WHERE status = 'running' AND task_id IN "
            "(SELECT id FROM user_tasks WHERE kind = 'job' AND status = 'in_progress')",
            (now, now),
        )
        cur = c.execute("UPDATE user_tasks SET status = 'pending' WHERE kind = 'job' AND status = 'in_progress'")
        return cur.rowcount


def mark_agent_tasks_completed(task_ids: list[int]) -> None:
    """指定した agent_tasks id を完了済みにする。"""
    if not task_ids:
        return
    ensure_schema()
    with _conn() as c:
        placeholders = ",".join("?" * len(task_ids))
        c.execute(
            f"UPDATE agent_tasks SET completed = 1, status = 'completed' WHERE id IN ({placeholders})",
            task_ids,
        )


def mark_reminders_completed(reminder_ids: list[int]) -> None:
    """指定した reminder id を完了済みにする。Heartbeat が ReAct に渡した後にスクリプト側で呼ぶ。"""
    if not reminder_ids:
        return
    ensure_schema()
    with _conn() as c:
        placeholders = ",".join("?" * len(reminder_ids))
        c.execute(
            f"UPDATE reminders SET completed = 1 WHERE id IN ({placeholders})",
            reminder_ids,
        )


def _normalize_scheduled_at(value: str) -> str:
    """日時文字列を 'YYYY-MM-DD HH:MM:SS' に正規化する。ISO 8601 の T 区切りも処理する。"""
    s = (value or "").strip()
    # datetime.fromisoformat は T・スペース両対応（Python 3.11+）
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt.strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
    return s  # パース不能な場合はそのまま返す


_PAST_SLACK = timedelta(minutes=2)


def _past_scheduled_at_error(scheduled_at: str) -> str | None:
    s = (scheduled_at or "").strip()
    dt: datetime | None = None
    try:
        parsed = datetime.fromisoformat(s.replace("Z", "+00:00"))
        dt = parsed.replace(tzinfo=None)
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
            try:
                dt = datetime.strptime(s, fmt)
                break
            except ValueError:
                continue
    if dt is None:
        return None
    if dt < datetime.now() - _PAST_SLACK:
        return f"Error: scheduled_at is in the past ({scheduled_at}). Use a future datetime."
    return None


_OWNERS = frozenset({"user", "agent", "shared"})
_SOURCES = frozenset({"user", "idle", "scheduler", "external", "derived"})
_REMINDER_KINDS = frozenset({"user_reminder", "agent_wakeup"})
_MEMORY_KINDS = frozenset({"profile", "fact", "goal", "note"})
_MEMORY_STATUSES = frozenset({"user", "observed", "hypothesis"})


def _norm_choice(value: object, allowed: frozenset[str], default: str) -> str:
    s = str(value or "").strip().lower()
    return s if s in allowed else default


def _guard_owned_write(table: str, operation: str, payload: dict[str, Any], existing: dict[str, Any] | None = None) -> str | None:
    """idle/heartbeat が user-owned を作ったり昇格したりしない。本文は見ない。"""
    if table not in ("user_tasks", "reminders"):
        return None
    from ancilla_bot.core.run_context import is_autonomous

    auto = is_autonomous()
    if not auto:
        return None
    if operation == "insert":
        owner = _norm_choice(payload.get("owner"), _OWNERS, "agent")
        if table == "user_tasks" or owner == "user":
            return "Error: autonomous runs cannot create user-owned tasks or reminders."
        if table == "reminders":
            kind = _norm_choice(payload.get("kind"), _REMINDER_KINDS, "agent_wakeup")
            if kind != "agent_wakeup" or owner != "agent":
                return "Error: autonomous reminder insert must be kind=agent_wakeup and owner=agent."
        return None
    if existing is None:
        return "Error: row not found."
    if str(existing.get("owner") or "user") == "user":
        return "Error: autonomous runs cannot modify user-owned rows."
    if _norm_choice(payload.get("owner"), _OWNERS, str(existing.get("owner") or "agent")) == "user":
        return "Error: autonomous runs cannot promote owner to user."
    if table == "reminders" and _norm_choice(payload.get("kind"), _REMINDER_KINDS, str(existing.get("kind") or "")) == "user_reminder":
        return "Error: autonomous runs cannot set kind=user_reminder."
    return None


def user_commitment_exists(commitment_id: int) -> bool:
    ensure_schema()
    with _conn() as conn:
        r = conn.execute(
            "SELECT owner, kind FROM reminders WHERE id = ?",
            (commitment_id,),
        ).fetchone()
        if r and str(r[0]) == "user" and str(r[1] or "user_reminder") == "user_reminder":
            return True
        t = conn.execute(
            "SELECT owner FROM user_tasks WHERE id = ?",
            (commitment_id,),
        ).fetchone()
        if t and str(t[0]) == "user":
            return True
    return False


def _evidence_is_valid(evidence_id: int) -> bool:
    with _conn() as conn:
        row = conn.execute(
            "SELECT status, action, observation FROM agent_run_steps WHERE id = ?",
            (evidence_id,),
        ).fetchone()
    if not row:
        return False
    status, action, observation = row
    return (
        str(status) == "tool_succeeded"
        and bool(str(action or "").strip())
        and bool(str(observation or "").strip())
    )


def _memory_meta_for_insert(
    payload: dict[str, Any],
    *,
    trusted_user: bool = False,
) -> tuple[str, str, int | None] | str:
    """status / source_type は書き込み経路で決める。モデル指定は使わない。"""
    raw_eid = payload.get("evidence_id")
    evidence_id: int | None = None
    if raw_eid is not None and str(raw_eid).strip() != "":
        try:
            evidence_id = int(raw_eid)
        except (TypeError, ValueError):
            return "Error: evidence_id must be an integer (agent_run_steps id)."
        if evidence_id <= 0 or not _evidence_is_valid(evidence_id):
            return "Error: evidence_id does not match a tool observation."
        return "observed", "tool", evidence_id
    if trusted_user:
        return "user", "user", None
    return "hypothesis", "model", None


def _memory_meta_for_update(
    payload: dict[str, Any],
    existing: dict[str, Any],
) -> tuple[str, str, int | None] | str:
    from ancilla_bot.core.run_context import is_autonomous

    status = str(existing.get("status") or "hypothesis")
    source_type = str(existing.get("source_type") or "model")
    evidence_id = existing.get("evidence_id")
    if evidence_id is not None:
        try:
            evidence_id = int(evidence_id)
        except (TypeError, ValueError):
            evidence_id = None

    raw_eid = payload.get("evidence_id")
    if raw_eid is not None and str(raw_eid).strip() != "":
        try:
            new_eid = int(raw_eid)
        except (TypeError, ValueError):
            return "Error: evidence_id must be an integer (agent_run_steps id)."
        if new_eid <= 0 or not _evidence_is_valid(new_eid):
            return "Error: evidence_id does not match a tool observation."
        return "observed", "tool", new_eid

    if status == "hypothesis":
        return status, source_type, evidence_id
    if is_autonomous() and status == "user":
        return "Error: autonomous runs cannot modify user-status memories."
    return status, source_type, evidence_id


def _opt_float(value: Any) -> float | None:
    if value is None or str(value).strip() == "":
        return None
    return float(value)


def list_memories(*, durable_only: bool = False) -> list[dict[str, Any]]:
    ensure_schema()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with _conn() as conn:
        where = ["(expires_at IS NULL OR expires_at = '' OR expires_at > ?)", "lifecycle <> 'forgotten'"]
        params: list[Any] = [now]
        if durable_only:
            where.append("status IN ('user', 'observed')")
            where.append("lifecycle = 'active'")
        sql = (
            f"SELECT {_MEMORY_COLS} FROM memories WHERE "
            + " AND ".join(where)
            + " ORDER BY id ASC"
        )
        cur = conn.execute(sql, params)
        return [_row_to_dict(cur, row) for row in cur.fetchall()]


def list_active_memories(q: str = "", kind: str = "") -> list[dict[str, Any]]:
    """WebUI 用。有効な記憶を新しい順に。q は subject/content の部分一致。"""
    q, kind = q.strip().casefold(), kind.strip().lower()
    rows = [r for r in list_memories() if r["lifecycle"] == "active" and (not kind or r["kind"] == kind)]
    if q:
        rows = [r for r in rows if q in f"{r['subject']} {r['content']}".casefold()]
    return sorted(rows, key=lambda r: -int(r["id"]))


def _active_memory(conn: sqlite3.Connection, memory_id: int) -> dict[str, Any] | None:
    cur = conn.execute(f"SELECT {_MEMORY_COLS} FROM memories WHERE id = ? AND lifecycle = 'active'", (memory_id,))
    row = cur.fetchone()
    return _row_to_dict(cur, row) if row else None


def _reproject() -> None:
    from ancilla_bot.memory.store import project_memories

    project_memories()


def forget_memory(memory_id: int) -> bool:
    """記憶を忘れる。lifecycle='forgotten' にして全ての読み出し経路から外し、USER.md を作り直す。
    supersedes の祖先（同じ事実の古い版）も一緒に忘れる。履歴から同じ事実が読めてしまうため。"""
    ensure_schema()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with _conn() as conn:
        if not _active_memory(conn, memory_id):
            return False
        cur: int | None = memory_id
        seen: set[int] = set()
        while cur is not None and cur not in seen:
            seen.add(cur)
            conn.execute("UPDATE memories SET lifecycle = 'forgotten', updated_at = ? WHERE id = ?", (now, cur))
            r = conn.execute("SELECT supersedes FROM memories WHERE id = ?", (cur,)).fetchone()
            cur = int(r[0]) if r and r[0] is not None else None
    _reproject()
    return True


def correct_memory(memory_id: int, content: str, subject: str | None = None) -> dict[str, Any] | None:
    """利用者による訂正。新しい行（status=user, source_type=user）が古い行を supersede し、古い行は忘れる。"""
    ensure_schema()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with _conn() as conn:
        old = _active_memory(conn, memory_id)
        if not old:
            return None
        cur = conn.execute(
            "INSERT INTO memories (kind, subject, predicate, content, status, source_type, confidence, importance, "
            "lifecycle, supersedes, expires_at, memory_key, scope_type, scope_id, valid_from, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, 'user', 'user', ?, ?, 'active', ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                old["kind"], old["subject"] if subject is None else subject, old["predicate"], content,
                old["confidence"], old["importance"], memory_id, old["expires_at"], old["memory_key"],
                old["scope_type"], old["scope_id"], now, now, now,
            ),
        )
        new_id = cur.lastrowid
        # 古い版（と、その祖先）は、訂正で間違いと分かったので読み出させない
        conn.execute("UPDATE memories SET lifecycle = 'forgotten', updated_at = ? WHERE id = ?", (now, memory_id))
        a = old["supersedes"]
        seen = {memory_id}
        while a is not None and int(a) not in seen:
            seen.add(int(a))
            conn.execute("UPDATE memories SET lifecycle = 'forgotten', updated_at = ? WHERE id = ?", (now, int(a)))
            r = conn.execute("SELECT supersedes FROM memories WHERE id = ?", (int(a),)).fetchone()
            a = r[0] if r else None
        new = _active_memory(conn, new_id)
    _reproject()
    return new


def search_memories(
    query: str,
    *,
    scope_type: str,
    scope_id: str,
    n_results: int = 5,
) -> list[dict[str, Any]]:
    q = (query or "").strip().casefold()
    tokens = [t for t in q.split() if t]
    if not tokens or n_results <= 0:
        return []
    scope = _parse_scope({"scope_type": scope_type, "scope_id": scope_id}, required=True)
    if isinstance(scope, str):
        return []
    st, sid = scope
    now_s = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ensure_schema()
    with _conn() as conn:
        cur = conn.execute(
            f"SELECT {_MEMORY_COLS} FROM memories WHERE lifecycle = 'active' "
            "AND scope_type = ? AND scope_id = ? "
            "AND (expires_at IS NULL OR expires_at = '' OR expires_at > ?)",
            (st, sid, now_s),
        )
        rows = [_row_to_dict(cur, row) for row in cur.fetchall()]
    hits: list[dict[str, Any]] = []
    for row in rows:
        text = (
            f"{row.get('subject') or ''} {row.get('predicate') or ''} {row.get('content') or ''}"
        ).casefold()
        relevance = sum(1 for t in tokens if t in text)
        if relevance <= 0:
            continue
        hits.append(
            {
                "document": str(row.get("content") or ""),
                "source": "memory",
                "relevance": relevance,
                "id": int(row["id"]),
                "metadata": {
                    "id": row.get("id"),
                    "kind": row.get("kind"),
                    "subject": row.get("subject"),
                    "predicate": row.get("predicate"),
                    "scope_type": row.get("scope_type"),
                    "scope_id": row.get("scope_id"),
                },
            }
        )
    hits.sort(key=lambda h: (-int(h["relevance"]), -int(h["id"])))
    return hits[:n_results]


def search_procedures(
    query: str,
    *,
    scope_type: str,
    scope_id: str,
    n_results: int = 5,
) -> list[dict[str, Any]]:
    q = (query or "").strip().casefold()
    tokens = [t for t in q.split() if t]
    if not tokens or n_results <= 0:
        return []
    scope = _parse_scope({"scope_type": scope_type, "scope_id": scope_id}, required=True)
    if isinstance(scope, str):
        return []
    st, sid = scope
    ensure_schema()
    with _conn() as conn:
        cur = conn.execute(
            "SELECT id, name, steps, scope_type, scope_id FROM procedures "
            "WHERE scope_type = ? AND scope_id = ? AND lifecycle = 'active'",
            (st, sid),
        )
        rows = [_row_to_dict(cur, row) for row in cur.fetchall()]
    hits: list[dict[str, Any]] = []
    for row in rows:
        text = f"{row.get('name') or ''} {row.get('steps') or ''}".casefold()
        relevance = sum(1 for t in tokens if t in text)
        if relevance <= 0:
            continue
        hits.append(
            {
                "document": str(row.get("steps") or row.get("name") or ""),
                "source": "procedure",
                "relevance": relevance,
                "id": int(row["id"]),
                "metadata": {
                    "id": row.get("id"),
                    "name": row.get("name"),
                    "scope_type": row.get("scope_type"),
                    "scope_id": row.get("scope_id"),
                },
            }
        )
    hits.sort(key=lambda h: (-int(h["relevance"]), -int(h["id"])))
    return hits[:n_results]


def search_artifacts(
    query: str,
    *,
    scope_type: str,
    scope_id: str,
    n_results: int = 5,
) -> list[dict[str, Any]]:
    q = (query or "").strip().casefold()
    tokens = [t for t in q.split() if t]
    if not tokens or n_results <= 0:
        return []
    scope = _parse_scope({"scope_type": scope_type, "scope_id": scope_id}, required=True)
    if isinstance(scope, str):
        return []
    st, sid = scope
    ensure_schema()
    with _conn() as conn:
        cur = conn.execute(
            "SELECT id, name, uri, summary, scope_type, scope_id FROM artifacts "
            "WHERE scope_type = ? AND scope_id = ? AND lifecycle = 'active'",
            (st, sid),
        )
        rows = [_row_to_dict(cur, row) for row in cur.fetchall()]
    hits: list[dict[str, Any]] = []
    for row in rows:
        text = f"{row.get('name') or ''} {row.get('uri') or ''} {row.get('summary') or ''}".casefold()
        relevance = sum(1 for t in tokens if t in text)
        if relevance <= 0:
            continue
        doc = str(row.get("summary") or row.get("name") or "")
        hits.append(
            {
                "document": doc,
                "source": "artifact",
                "relevance": relevance,
                "id": int(row["id"]),
                "metadata": {
                    "id": row.get("id"),
                    "name": row.get("name"),
                    "uri": row.get("uri"),
                    "scope_type": row.get("scope_type"),
                    "scope_id": row.get("scope_id"),
                },
            }
        )
    hits.sort(key=lambda h: (-int(h["relevance"]), -int(h["id"])))
    return hits[:n_results]

def try_record_notification_send(intent: str, subject_key: str) -> bool:
    """未送信なら記録して True。同じ (intent, subject_key) なら False。"""
    ensure_schema()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        with _conn() as c:
            c.execute(
                "INSERT INTO notification_sends (intent, subject_key, created_at) VALUES (?, ?, ?)",
                (intent, subject_key, now),
            )
        return True
    except sqlite3.IntegrityError:
        return False


def _validate_insert_payload(table: str, payload: dict[str, Any]) -> str | None:
    """insert 用 payload を検証。エラー時はメッセージ、OK 時は None。"""
    if table in ("user_tasks", "agent_tasks", "reminders"):
        if not (payload.get("scheduled_at") and payload.get("content")):
            return "Error: tasks/reminders require scheduled_at and content."
        return None
    if table == "finances":
        if "amount" not in payload or "category" not in payload:
            return "Error: finances require amount and category. memo and date are optional."
        return None
    if table == "interests":
        if not payload.get("name"):
            return "Error: interests require name. description, status, url are optional."
        return None
    if table == "idle_memory":
        if not payload.get("kind") or not payload.get("content"):
            return "Error: idle_memory requires kind and content."
        return None
    if table == "working_memory":
        if not payload.get("task_key"):
            return "Error: working_memory requires task_key."
        scope = _parse_scope(payload, required=True)
        if isinstance(scope, str):
            return scope
        return None
    if table == "procedures":
        if not payload.get("name") or not payload.get("steps"):
            return "Error: procedures require name and steps."
        scope = _parse_scope(payload, required=True)
        if isinstance(scope, str):
            return scope
        return None
    if table == "artifacts":
        if not payload.get("name") or not payload.get("uri"):
            return "Error: artifacts require name and uri."
        scope = _parse_scope(payload, required=True)
        if isinstance(scope, str):
            return scope
        return None
    if table == "memories":
        if not payload.get("kind") or not payload.get("content"):
            return "Error: memories require kind and content."
        scope = _parse_scope(payload, required=True)
        if isinstance(scope, str):
            return scope
        return None
    return "Error: unknown table."


def manage_state(
    table: str,
    operation: str,
    payload: dict[str, Any] | None = None,
    *,
    trusted_user: bool = False,
) -> str:
    """_manage_state を呼び、予定のテーブルを書き換えられたら待機中のループを起こす。"""
    result = _manage_state(table, operation, payload, trusted_user=trusted_user)
    if (
        str(table or "").strip().lower() in ("user_tasks", "agent_tasks", "reminders")
        and str(operation or "").strip().lower() != "select"
        and not result.startswith("Error")
    ):
        _wake()
    return result


def _manage_state(
    table: str,
    operation: str,
    payload: dict[str, Any] | None = None,
    *,
    trusted_user: bool = False,
) -> str:
    """
    SQLite の CRUD。テーブルはホワイトリストのみ。
    table: user_tasks | agent_tasks | reminders | finances | interests | audit_log |
           idle_memory | memories | working_memory | procedures | artifacts
    operation: insert | select | update | delete
    payload: 操作ごとの引数。insert は行データ、select は limit/条件、update は id+更新項目、delete は id。
    """
    payload = payload or {}
    table = (table or "").strip().lower()
    operation = (operation or "").strip().lower()
    if table not in ALLOWED_TABLES:
        return f"Error: table must be one of {list(ALLOWED_TABLES)}."
    if operation not in ("insert", "select", "update", "delete"):
        return "Error: operation must be insert, select, update, or delete."
    if table == "audit_log" and operation != "select":
        return "Error: audit_log is read-only for tools (select only)."
    ensure_schema()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    try:
        with _conn() as conn:
            c = conn.cursor()
            if operation == "insert":
                if table == "user_tasks":
                    return "Error: user_tasks cannot be inserted here. Use task_create (kind=todo or job)."
                err = _validate_insert_payload(table, payload)
                if err:
                    return err
                err = _guard_owned_write(table, "insert", payload)
                if err:
                    return err
                if table in ("user_tasks", "agent_tasks", "reminders"):
                    scheduled_at = _normalize_scheduled_at(str(payload.get("scheduled_at", "")))
                    past_err = _past_scheduled_at_error(scheduled_at)
                    if past_err:
                        return past_err
                    content = str(payload.get("content", "")).strip()
                    if not content:
                        return "Error: content is required."
                    if table == "agent_tasks":
                        raw_source = str(payload.get("source", "heartbeat")).strip().lower()
                        source = raw_source if raw_source in ("heartbeat", "self") else "heartbeat"
                        raw_status = str(payload.get("status", "pending")).strip().lower()
                        status = raw_status if raw_status in ("pending", "in_progress", "completed", "cancelled") else "pending"
                        persona = str(payload.get("persona") or "").strip()
                        if persona:
                            from ancilla_bot.runtime.persona import list_persona_names

                            if persona not in list_persona_names():
                                return f"Error: unknown persona: {persona}."
                        task_key = str(payload.get("task_key") or "").strip()[:200]
                        c.execute(
                            "INSERT INTO agent_tasks "
                            "(scheduled_at, content, completed, source, status, persona, task_key, created_at) "
                            "VALUES (?, ?, 0, ?, ?, ?, ?, ?)",
                            (scheduled_at, content, source, status, persona, task_key, now),
                        )
                    else:
                        from ancilla_bot.core.run_context import current_source, is_autonomous

                        owner_default = "agent" if is_autonomous() else "user"
                        owner = _norm_choice(payload.get("owner"), _OWNERS, owner_default)
                        source = _norm_choice(payload.get("source"), _SOURCES, current_source())
                        if table == "reminders":
                            kind_default = "agent_wakeup" if is_autonomous() else "user_reminder"
                            kind = _norm_choice(payload.get("kind"), _REMINDER_KINDS, kind_default)
                            task_key = str(payload.get("task_key") or "").strip()[:200]
                            c.execute(
                                "INSERT INTO reminders "
                                "(scheduled_at, content, completed, owner, source, kind, task_key, created_at) "
                                "VALUES (?, ?, 0, ?, ?, ?, ?, ?)",
                                (scheduled_at, content, owner, source, kind, task_key, now),
                            )
                        else:
                            c.execute(
                                "INSERT INTO user_tasks (scheduled_at, content, completed, owner, source, created_at) VALUES (?, ?, 0, ?, ?, ?)",
                                (scheduled_at, content, owner, source, now),
                            )
                elif table == "finances":
                    amount = float(payload.get("amount", 0))
                    category = str(payload.get("category", "")).strip() or "other"
                    memo = str(payload.get("memo", "")).strip()
                    date = str(payload.get("date", "")).strip() or now[:10]
                    c.execute(
                        "INSERT INTO finances (amount, category, memo, date, created_at) VALUES (?, ?, ?, ?, ?)",
                        (amount, category, memo, date, now),
                    )
                elif table == "interests":
                    name = str(payload.get("name", "")).strip()
                    if not name:
                        return "Error: name is required."
                    description = str(payload.get("description", "")).strip()[:2000]
                    status = str(payload.get("status", "")).strip() or "interested"
                    url = str(payload.get("url", "")).strip()[:2000]
                    c.execute(
                        "INSERT INTO interests (name, description, status, url, created_at) VALUES (?, ?, ?, ?, ?)",
                        (name, description, status, url, now),
                    )
                elif table == "idle_memory":
                    kind = str(payload.get("kind", "")).strip().lower()
                    if kind not in ("journal", "finding", "decision"):
                        return "Error: idle_memory kind must be journal, finding, or decision."
                    subject = str(payload.get("subject", "")).strip()[:200]
                    mem_content = str(payload.get("content", "")).strip()
                    status = str(payload.get("status", "open")).strip().lower() or "open"
                    if status not in ("open", "done"):
                        status = "open"
                    c.execute(
                        "INSERT INTO idle_memory (kind, subject, content, status, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                        (kind, subject, mem_content, status, now, now),
                    )
                elif table == "working_memory":
                    from ancilla_bot.runtime.persona import memory_class_allowed

                    if not memory_class_allowed("working", write=True):
                        return "Error: working_memory write is denied for the active persona."
                    scope = _parse_scope(payload, required=True)
                    if isinstance(scope, str):
                        return scope
                    scope_type, scope_id = scope
                    task_key = str(payload.get("task_key", "")).strip()[:200]
                    if not task_key:
                        return "Error: working_memory requires task_key."
                    status = str(payload.get("status", "open")).strip().lower() or "open"
                    if status not in ("open", "done"):
                        return "Error: working_memory status must be open or done."
                    if status == "open":
                        existing = c.execute(
                            "SELECT id FROM working_memory WHERE scope_type = ? AND scope_id = ? "
                            "AND task_key = ? AND status = 'open'",
                            (scope_type, scope_id, task_key),
                        ).fetchone()
                        if existing:
                            return (
                                "Error: open working_memory already exists for this "
                                "scope and task_key; update it instead."
                            )
                    goal = str(payload.get("goal", "") or "")
                    state = str(payload.get("state", "") or "")
                    next_actions = str(payload.get("next_actions", "") or "")
                    resources = str(payload.get("resources", "") or "")
                    c.execute(
                        "INSERT INTO working_memory "
                        "(scope_type, scope_id, task_key, goal, state, next_actions, resources, "
                        "status, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            scope_type,
                            scope_id,
                            task_key,
                            goal,
                            state,
                            next_actions,
                            resources,
                            status,
                            now,
                            now,
                        ),
                    )
                elif table == "procedures":
                    from ancilla_bot.runtime.persona import memory_class_allowed

                    if not memory_class_allowed("procedural", write=True):
                        return "Error: procedures write is denied for the active persona."
                    scope = _parse_scope(payload, required=True)
                    if isinstance(scope, str):
                        return scope
                    scope_type, scope_id = scope
                    name = str(payload.get("name", "")).strip()[:200]
                    steps = str(payload.get("steps", "")).strip()
                    if not name or not steps:
                        return "Error: procedures require name and steps."
                    evidence_id: int | None = None
                    raw_eid = payload.get("evidence_id")
                    if raw_eid is not None and str(raw_eid).strip() != "":
                        try:
                            evidence_id = int(raw_eid)
                        except (TypeError, ValueError):
                            return "Error: evidence_id must be an integer (agent_run_steps id)."
                        if evidence_id <= 0 or not _evidence_is_valid(evidence_id):
                            return "Error: evidence_id does not match a tool observation."
                    old = c.execute(
                        "SELECT id FROM procedures WHERE scope_type = ? AND scope_id = ? "
                        "AND name = ? AND lifecycle = 'active' ORDER BY id DESC LIMIT 1",
                        (scope_type, scope_id, name),
                    ).fetchone()
                    supersedes = int(old[0]) if old else None
                    c.execute(
                        "INSERT INTO procedures "
                        "(scope_type, scope_id, name, steps, evidence_id, lifecycle, "
                        "supersedes, created_at) "
                        "VALUES (?, ?, ?, ?, ?, 'active', ?, ?)",
                        (scope_type, scope_id, name, steps, evidence_id, supersedes, now),
                    )
                    if supersedes is not None:
                        c.execute(
                            "UPDATE procedures SET lifecycle = 'superseded' WHERE id = ?",
                            (supersedes,),
                        )
                elif table == "artifacts":
                    from ancilla_bot.runtime.persona import memory_class_allowed

                    if not memory_class_allowed("artifact", write=True):
                        return "Error: artifacts write is denied for the active persona."
                    scope = _parse_scope(payload, required=True)
                    if isinstance(scope, str):
                        return scope
                    scope_type, scope_id = scope
                    name = str(payload.get("name", "")).strip()[:200]
                    uri = str(payload.get("uri", "")).strip()
                    if not name or not uri:
                        return "Error: artifacts require name and uri."
                    summary = str(payload.get("summary", "") or "")
                    old = c.execute(
                        "SELECT id FROM artifacts WHERE scope_type = ? AND scope_id = ? "
                        "AND name = ? AND lifecycle = 'active' ORDER BY id DESC LIMIT 1",
                        (scope_type, scope_id, name),
                    ).fetchone()
                    supersedes = int(old[0]) if old else None
                    c.execute(
                        "INSERT INTO artifacts "
                        "(scope_type, scope_id, name, uri, summary, lifecycle, supersedes, "
                        "created_at) VALUES (?, ?, ?, ?, ?, 'active', ?, ?)",
                        (scope_type, scope_id, name, uri, summary, supersedes, now),
                    )
                    if supersedes is not None:
                        c.execute(
                            "UPDATE artifacts SET lifecycle = 'superseded' WHERE id = ?",
                            (supersedes,),
                        )
                elif table == "memories":
                    kind = str(payload.get("kind", "")).strip().lower()
                    if kind not in _MEMORY_KINDS:
                        return "Error: memories kind must be profile, fact, goal, or note."
                    from ancilla_bot.runtime.persona import memory_class_allowed

                    if not memory_class_allowed("semantic", write=True):
                        return "Error: memories write is denied for the active persona."
                    scope = _parse_scope(payload, required=True)
                    if isinstance(scope, str):
                        return scope
                    scope_type, scope_id = scope
                    subject = str(payload.get("subject", "")).strip()[:200]
                    predicate = str(payload.get("predicate", "")).strip()[:200]
                    mem_content = str(payload.get("content", "")).strip()
                    if not mem_content:
                        return "Error: content is required."
                    meta = _memory_meta_for_insert(payload, trusted_user=trusted_user)
                    if isinstance(meta, str):
                        return meta
                    status, source_type, evidence_id = meta
                    confidence = _opt_float(payload.get("confidence"))
                    importance = _opt_float(payload.get("importance"))
                    expires_at = str(payload.get("expires_at") or "").strip() or None
                    raw_sup = payload.get("supersedes")
                    supersedes: int | None = None
                    if raw_sup is not None and str(raw_sup).strip() != "":
                        supersedes = int(raw_sup)
                    memory_key = str(payload.get("memory_key") or "").strip()[:200]
                    valid_from = str(payload.get("valid_from") or "").strip() or now
                    old_ids: list[int] = []
                    if not memory_key and supersedes is not None:
                        found = c.execute(
                            "SELECT id, scope_type, scope_id FROM memories "
                            "WHERE id = ? AND lifecycle = 'active'",
                            (supersedes,),
                        ).fetchone()
                        if found:
                            if str(found[1] or "") != scope_type or str(found[2] or "") != scope_id:
                                return "Error: supersedes must refer to a row in the same scope."
                            old_ids = [int(found[0])]
                    c.execute(
                        "INSERT INTO memories "
                        "(kind, subject, predicate, content, status, source_type, evidence_id, "
                        "confidence, importance, lifecycle, supersedes, expires_at, memory_key, "
                        "scope_type, scope_id, valid_from, created_at, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            kind,
                            subject,
                            predicate,
                            mem_content,
                            status,
                            source_type,
                            evidence_id,
                            confidence,
                            importance,
                            supersedes,
                            expires_at,
                            memory_key,
                            scope_type,
                            scope_id,
                            valid_from,
                            now,
                            now,
                        ),
                    )
                    new_id = c.lastrowid
                    if memory_key:
                        old = c.execute(
                            "SELECT id FROM memories WHERE memory_key = ? "
                            "AND scope_type = ? AND scope_id = ? "
                            "AND lifecycle = 'active' AND id != ? ORDER BY id DESC",
                            (memory_key, scope_type, scope_id, new_id),
                        ).fetchall()
                        old_ids = [int(r[0]) for r in old]
                    if old_ids:
                        placeholders = ",".join("?" * len(old_ids))
                        c.execute(
                            f"UPDATE memories SET lifecycle = 'superseded', expires_at = ?, "
                            f"updated_at = ? WHERE id IN ({placeholders})",
                            [now, now, *old_ids],
                        )
                        if supersedes is None:
                            c.execute(
                                "UPDATE memories SET supersedes = ? WHERE id = ?",
                                (old_ids[0], new_id),
                            )
                row_id = c.lastrowid
                if table == "memories":
                    conn.commit()
                    from ancilla_bot.memory.store import project_memories

                    project_memories()
                return f"Inserted into {table} id={row_id}."

            if operation == "select":
                limit = max(1, min(int(payload.get("limit", 20)), 100))
                if table in ("user_tasks", "agent_tasks", "reminders"):
                    # completed 未指定: 未完了を先に（かつ新しい id 優先）。明示 false は期日順、true は最近完了順。
                    if "completed" not in payload:
                        order = "ORDER BY completed ASC, id DESC"
                    elif payload.get("completed"):
                        order = "ORDER BY id DESC"
                    else:
                        order = "ORDER BY scheduled_at ASC"
                    where = []
                    params: list[Any] = []
                    if "completed" in payload:
                        where.append("completed = ?")
                        params.append(1 if payload.get("completed") else 0)
                    if table == "agent_tasks":
                        if "source" in payload:
                            raw_src = str(payload["source"]).strip().lower()
                            if raw_src in ("heartbeat", "self"):
                                where.append("source = ?")
                                params.append(raw_src)
                        if "status" in payload:
                            raw_st = str(payload["status"]).strip().lower()
                            if raw_st in ("pending", "in_progress", "completed", "cancelled"):
                                where.append("status = ?")
                                params.append(raw_st)
                        if str(payload.get("task_key") or "").strip():
                            where.append("task_key = ?")
                            params.append(str(payload["task_key"]).strip()[:200])
                    where_sql = (" WHERE " + " AND ".join(where)) if where else ""
                    params.append(limit)
                    select_cols = (
                        "id, scheduled_at, content, completed, source, status, persona, task_key, created_at"
                        if table == "agent_tasks"
                        else "id, scheduled_at, content, completed, owner, source, kind, task_key, created_at"
                        if table == "reminders"
                        else "id, scheduled_at, content, completed, owner, source, kind, status, notified_at, progress, "
                        "created_at"
                    )
                    c.execute(
                        f"SELECT {select_cols} FROM {table}{where_sql} {order} LIMIT ?",
                        params,
                    )
                elif table == "finances":
                    c.execute(
                        "SELECT id, amount, category, memo, date, created_at FROM finances ORDER BY date DESC, id DESC LIMIT ?",
                        (limit,),
                    )
                elif table == "interests":
                    c.execute(
                        "SELECT id, name, description, status, url, created_at FROM interests ORDER BY id DESC LIMIT ?",
                        (limit,),
                    )
                elif table == "idle_memory":
                    where = []
                    params_m: list[Any] = []
                    if payload.get("kind"):
                        where.append("kind = ?")
                        params_m.append(str(payload["kind"]).strip().lower())
                    if payload.get("status"):
                        where.append("status = ?")
                        params_m.append(str(payload["status"]).strip().lower())
                    if payload.get("subject"):
                        where.append("subject = ?")
                        params_m.append(str(payload["subject"]).strip())
                    where_sql = (" WHERE " + " AND ".join(where)) if where else ""
                    params_m.append(limit)
                    c.execute(
                        f"SELECT id, kind, subject, content, status, created_at, updated_at FROM idle_memory{where_sql} ORDER BY id DESC LIMIT ?",
                        params_m,
                    )
                elif table == "working_memory":
                    from ancilla_bot.runtime.persona import memory_class_allowed

                    if not memory_class_allowed("working", write=False):
                        return "Error: working_memory read is denied for the active persona."
                    where = []
                    params_w: list[Any] = []
                    has_scope_type = "scope_type" in payload and str(payload.get("scope_type") or "").strip() != ""
                    has_scope_id = "scope_id" in payload and str(payload.get("scope_id") or "").strip() != ""
                    if not (has_scope_type and has_scope_id):
                        return "Error: scope_type and scope_id are required."
                    scope = _parse_scope(payload, required=True)
                    if isinstance(scope, str):
                        return scope
                    scope_type, scope_id = scope
                    where.append("scope_type = ?")
                    where.append("scope_id = ?")
                    params_w.extend([scope_type, scope_id])
                    if payload.get("task_key"):
                        where.append("task_key = ?")
                        params_w.append(str(payload["task_key"]).strip())
                    if payload.get("status"):
                        where.append("status = ?")
                        params_w.append(str(payload["status"]).strip().lower())
                    where_sql = " WHERE " + " AND ".join(where)
                    params_w.append(limit)
                    c.execute(
                        "SELECT id, scope_type, scope_id, task_key, goal, state, next_actions, "
                        f"resources, status, created_at, updated_at FROM working_memory{where_sql} "
                        "ORDER BY id DESC LIMIT ?",
                        params_w,
                    )
                elif table == "procedures":
                    from ancilla_bot.runtime.persona import memory_class_allowed

                    if not memory_class_allowed("procedural", write=False):
                        return "Error: procedures read is denied for the active persona."
                    has_scope_type = "scope_type" in payload and str(payload.get("scope_type") or "").strip() != ""
                    has_scope_id = "scope_id" in payload and str(payload.get("scope_id") or "").strip() != ""
                    if not (has_scope_type and has_scope_id):
                        return "Error: scope_type and scope_id are required."
                    scope = _parse_scope(payload, required=True)
                    if isinstance(scope, str):
                        return scope
                    scope_type, scope_id = scope
                    where = ["scope_type = ?", "scope_id = ?", "lifecycle = 'active'"]
                    params_p: list[Any] = [scope_type, scope_id]
                    if payload.get("name"):
                        where.append("name = ?")
                        params_p.append(str(payload["name"]).strip())
                    where_sql = " WHERE " + " AND ".join(where)
                    params_p.append(limit)
                    c.execute(
                        "SELECT id, scope_type, scope_id, name, steps, evidence_id, "
                        "lifecycle, supersedes, created_at "
                        f"FROM procedures{where_sql} ORDER BY id DESC LIMIT ?",
                        params_p,
                    )
                elif table == "artifacts":
                    from ancilla_bot.runtime.persona import memory_class_allowed

                    if not memory_class_allowed("artifact", write=False):
                        return "Error: artifacts read is denied for the active persona."
                    has_scope_type = "scope_type" in payload and str(payload.get("scope_type") or "").strip() != ""
                    has_scope_id = "scope_id" in payload and str(payload.get("scope_id") or "").strip() != ""
                    if not (has_scope_type and has_scope_id):
                        return "Error: scope_type and scope_id are required."
                    scope = _parse_scope(payload, required=True)
                    if isinstance(scope, str):
                        return scope
                    scope_type, scope_id = scope
                    where = ["scope_type = ?", "scope_id = ?", "lifecycle = 'active'"]
                    params_a: list[Any] = [scope_type, scope_id]
                    if payload.get("name"):
                        where.append("name = ?")
                        params_a.append(str(payload["name"]).strip())
                    where_sql = " WHERE " + " AND ".join(where)
                    params_a.append(limit)
                    c.execute(
                        "SELECT id, scope_type, scope_id, name, uri, summary, "
                        "lifecycle, supersedes, created_at "
                        f"FROM artifacts{where_sql} ORDER BY id DESC LIMIT ?",
                        params_a,
                    )
                elif table == "memories":
                    where = []
                    params_mem: list[Any] = []
                    if payload.get("kind"):
                        where.append("kind = ?")
                        params_mem.append(str(payload["kind"]).strip().lower())
                    if payload.get("status"):
                        st = str(payload["status"]).strip().lower()
                        if st in _MEMORY_STATUSES:
                            where.append("status = ?")
                            params_mem.append(st)
                    if payload.get("subject"):
                        where.append("subject = ?")
                        params_mem.append(str(payload["subject"]).strip())
                    has_scope_type = "scope_type" in payload and str(payload.get("scope_type") or "").strip() != ""
                    has_scope_id = "scope_id" in payload and str(payload.get("scope_id") or "").strip() != ""
                    if has_scope_type or has_scope_id:
                        scope = _parse_scope(payload, required=True)
                        if isinstance(scope, str):
                            return scope
                        scope_type, scope_id = scope
                        where.append("scope_type = ?")
                        where.append("scope_id = ?")
                        params_mem.extend([scope_type, scope_id])
                    else:
                        where.append("(scope_type = '' OR scope_type IS NULL)")
                        where.append("(scope_id = '' OR scope_id IS NULL)")
                    lifecycle = str(payload.get("lifecycle") or "active").strip().lower()
                    if lifecycle == "forgotten":  # 利用者が忘れさせた記憶はモデルに見せない
                        return "Table 'memories': no rows."
                    if lifecycle:
                        where.append("lifecycle = ?")
                        params_mem.append(lifecycle)
                    if lifecycle == "active":
                        where.append("(expires_at IS NULL OR expires_at = '' OR expires_at > ?)")
                        params_mem.append(now)
                    where_sql = (" WHERE " + " AND ".join(where)) if where else ""
                    params_mem.append(limit)
                    c.execute(
                        f"SELECT {_MEMORY_COLS} FROM memories{where_sql} ORDER BY id DESC LIMIT ?",
                        params_mem,
                    )
                else:  # audit_log
                    c.execute(
                        "SELECT id, tool_name, args_summary, created_at FROM audit_log ORDER BY id DESC LIMIT ?",
                        (limit,),
                    )
                rows = c.fetchall()
                if not rows:
                    return f"Table '{table}': no rows."
                out = [_row_to_dict(c, r) for r in rows]
                if table == "user_tasks" and any(_task_from_outside(r) for r in out):
                    from ancilla_bot.core.run_context import current_run_id, mark_read_external

                    mark_read_external()
                    mark_run_read_external(current_run_id.get())
                full = json.dumps(out, ensure_ascii=False, indent=0)
                if len(full) <= 4000:
                    return full
                # 4000文字を超える場合は入る件数だけ表示して残りを通知
                truncated: list[dict[str, Any]] = []
                for item in out:
                    candidate = json.dumps(truncated + [item], ensure_ascii=False, indent=0)
                    if len(candidate) > 3800:
                        break
                    truncated.append(item)
                note = (
                    f"\n(注: 全{len(out)}件中{len(truncated)}件を表示。"
                    f"残り{len(out) - len(truncated)}件は limit を減らして再取得してください)"
                )
                return json.dumps(truncated, ensure_ascii=False, indent=0) + note

            if operation == "update":
                row_id = payload.get("id")
                if row_id is None:
                    return "Error: update requires id in payload."
                row_id = int(row_id)
                existing = None
                if table in ("user_tasks", "reminders"):
                    cols = "owner, kind"
                    c.execute(f"SELECT {cols} FROM {table} WHERE id = ?", (row_id,))
                    found = c.fetchone()
                    if not found:
                        return "Error: row not found."
                    if table == "user_tasks":
                        if found[1] in ("job", "handoff"):
                            return f"Error: {found[1]}s cannot be changed here. Use task_update."
                        if "completed" in payload:
                            return "Error: use task_update (status completed or cancelled) to finish a task."
                    existing = {"owner": found[0]}
                    if table == "reminders":
                        existing["kind"] = found[1]
                    err = _guard_owned_write(table, "update", payload, existing)
                    if err:
                        return err
                memory_meta: tuple[str, str, int | None] | None = None
                if table == "memories":
                    c.execute(
                        "SELECT status, source_type, evidence_id FROM memories WHERE id = ? AND lifecycle <> 'forgotten'",
                        (row_id,),
                    )
                    found = c.fetchone()
                    if not found:
                        return "Error: row not found."
                    existing_mem = {
                        "status": found[0],
                        "source_type": found[1],
                        "evidence_id": found[2],
                    }
                    meta = _memory_meta_for_update(payload, existing_mem)
                    if isinstance(meta, str):
                        return meta
                    memory_meta = meta
                allowed_cols = (
                    {"completed", "scheduled_at", "content", "source", "status", "persona", "task_key"} if table == "agent_tasks"
                    else {"completed", "scheduled_at", "content", "owner", "source", "kind", "task_key"} if table == "reminders"
                    else {"scheduled_at", "content", "owner", "source"} if table == "user_tasks"
                    else {"amount", "category", "memo", "date"} if table == "finances"
                    else {"name", "description", "status", "url"} if table == "interests"
                    else {"kind", "subject", "content", "status"} if table == "idle_memory"
                    else {
                        "task_key",
                        "goal",
                        "state",
                        "next_actions",
                        "resources",
                        "status",
                    } if table == "working_memory"
                    else {
                        "kind",
                        "subject",
                        "predicate",
                        "content",
                        "confidence",
                        "importance",
                        "lifecycle",
                        "supersedes",
                        "expires_at",
                        "memory_key",
                        "scope_type",
                        "scope_id",
                        "valid_from",
                    } if table == "memories"
                    else set()
                )
                if not allowed_cols:
                    return f"Error: {table} does not support update."
                if table == "working_memory":
                    from ancilla_bot.runtime.persona import memory_class_allowed

                    if not memory_class_allowed("working", write=True):
                        return "Error: working_memory write is denied for the active persona."
                sets = []
                params: list[Any] = []
                for k, v in payload.items():
                    if k == "id":
                        continue
                    if k in allowed_cols:
                        sets.append(f"{k} = ?")
                        if k == "completed" and isinstance(v, bool):
                            params.append(1 if v else 0)
                        elif k == "scheduled_at":
                            scheduled_at = _normalize_scheduled_at(str(v))
                            past_err = _past_scheduled_at_error(scheduled_at)
                            if past_err:
                                return past_err
                            params.append(scheduled_at)
                            if table == "user_tasks":
                                sets.append("notified_at = ''")  # 期日を変えたらまた知らせる
                        else:
                            if k == "kind" and table == "memories" and str(v).strip().lower() not in _MEMORY_KINDS:
                                return "Error: memories kind must be profile, fact, goal, or note."
                            if k == "lifecycle" and table == "memories":
                                lc = str(v).strip().lower()
                                if lc not in ("active", "archived"):
                                    return "Error: lifecycle must be active or archived."
                                params.append(lc)
                                continue
                            if k == "status" and table == "working_memory":
                                st = str(v).strip().lower()
                                if st not in ("open", "done"):
                                    return "Error: working_memory status must be open or done."
                                params.append(st)
                                continue
                            if k == "persona" and table == "agent_tasks":
                                persona = str(v or "").strip()
                                if persona:
                                    from ancilla_bot.runtime.persona import list_persona_names

                                    if persona not in list_persona_names():
                                        return f"Error: unknown persona: {persona}."
                                params.append(persona)
                                continue
                            if k == "task_key" and table in ("agent_tasks", "reminders"):
                                params.append(str(v or "").strip()[:200])
                                continue
                            params.append(v)
                if not sets and not (table == "memories" and payload.get("evidence_id") is not None):
                    return "Error: no updatable fields in payload."
                if table == "working_memory":
                    current = c.execute(
                        "SELECT scope_type, scope_id, task_key, status FROM working_memory WHERE id = ?",
                        (row_id,),
                    ).fetchone()
                    if current:
                        next_key = payload["task_key"] if "task_key" in payload else current[2]
                        next_status = (
                            str(payload["status"]).strip().lower()
                            if "status" in payload
                            else current[3]
                        )
                        if next_status == "open":
                            clash = c.execute(
                                "SELECT id FROM working_memory WHERE scope_type = ? AND scope_id = ? "
                                "AND task_key = ? AND status = 'open' AND id != ?",
                                (current[0], current[1], next_key, row_id),
                            ).fetchone()
                            if clash:
                                return (
                                    "Error: open working_memory already exists for this "
                                    "scope and task_key; update it instead."
                                )
                if table in ("idle_memory", "working_memory"):
                    sets.append("updated_at = ?")
                    params.append(now)
                if table == "memories" and memory_meta is not None:
                    status, source_type, evidence_id = memory_meta
                    sets.append("status = ?")
                    params.append(status)
                    sets.append("source_type = ?")
                    params.append(source_type)
                    sets.append("evidence_id = ?")
                    params.append(evidence_id)
                    sets.append("updated_at = ?")
                    params.append(now)
                params.append(row_id)
                c.execute(f"UPDATE {table} SET {', '.join(sets)} WHERE id = ?", params)
                if table == "memories":
                    conn.commit()
                    from ancilla_bot.memory.store import project_memories

                    project_memories()
                return f"Updated {table} id={row_id}."

            if operation == "delete":
                row_id = payload.get("id")
                if row_id is None:
                    return "Error: delete requires id in payload."
                row_id = int(row_id)
                if table == "working_memory":
                    from ancilla_bot.runtime.persona import memory_class_allowed

                    if not memory_class_allowed("working", write=True):
                        return "Error: working_memory write is denied for the active persona."
                if table in ("procedures", "artifacts"):
                    return f"Error: {table} is append-only."
                if table in ("user_tasks", "reminders"):
                    cols = "owner, kind"
                    c.execute(f"SELECT {cols} FROM {table} WHERE id = ?", (row_id,))
                    found = c.fetchone()
                    if not found:
                        return "Error: row not found."
                    if table == "user_tasks" and found[1] in ("job", "handoff"):
                        return f"Error: {found[1]}s cannot be deleted here. Use task_update (status cancelled)."
                    existing = {"owner": found[0]}
                    if table == "reminders":
                        existing["kind"] = found[1]
                    err = _guard_owned_write(table, "delete", payload, existing)
                    if err:
                        return err
                if table == "memories":
                    c.execute(
                        "SELECT status FROM memories WHERE id = ?",
                        (row_id,),
                    )
                    found = c.fetchone()
                    if not found:
                        return "Error: row not found."
                    from ancilla_bot.core.run_context import is_autonomous

                    if is_autonomous() and str(found[0]) == "user":
                        return "Error: autonomous runs cannot delete user-status memories."
                c.execute(f"DELETE FROM {table} WHERE id = ?", (row_id,))
                if table == "memories":
                    conn.commit()
                    from ancilla_bot.memory.store import project_memories

                    project_memories()
                return f"Deleted {table} id={row_id}."
    except (ValueError, TypeError, sqlite3.Error) as e:
        return f"Error: {e!s}"
    
