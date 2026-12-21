"""記憶・状態・通知・finish のツール。"""

from __future__ import annotations

from typing import Any

from ancilla_bot.heartbeat.db import manage_state as heartbeat_manage_state
from ancilla_bot.tools.notify_user import notification_digest, notify_user
from ancilla_bot.tools.schemas import _schema
from ancilla_bot.tools.spec import ToolSpec, register


def search_memory(
    query: str,
    memory_class: str = "",
    scope_type: str = "",
    scope_id: str = "",
    max_results: int = 3,
    **kwargs: Any,
) -> str:
    """スコープ付き記憶をクラス指定で検索する。要約検索とは混ぜない。"""
    _ = kwargs
    from ancilla_bot.heartbeat.db import search_artifacts, search_memories, search_procedures
    from ancilla_bot.runtime.persona import memory_class_allowed

    cls = (memory_class or "").strip().lower()
    if cls not in ("semantic", "procedural", "artifact"):
        return "Error: memory_class must be semantic, procedural, or artifact."
    if not memory_class_allowed(cls, write=False):
        return f"Error: memory_class '{cls}' is not readable for the active persona."
    st = (scope_type or "").strip()
    sid = (scope_id or "").strip()
    if not st or not sid:
        return "Error: scope_type and scope_id are required."
    n = max(1, int(max_results or 3))
    if cls == "semantic":
        hits = search_memories(query, scope_type=st, scope_id=sid, n_results=n)
    elif cls == "procedural":
        hits = search_procedures(query, scope_type=st, scope_id=sid, n_results=n)
    else:
        hits = search_artifacts(query, scope_type=st, scope_id=sid, n_results=n)
    if not hits:
        return "No matching memories found."
    parts = []
    for i, item in enumerate(hits, 1):
        doc = item.get("document") or ""
        source = item.get("source") or cls
        parts.append(f"[{i}][{source}] {doc}")
    return "\n\n".join(parts)


def manage_state(table: str, operation: str, payload: dict[str, Any] | None = None, **kwargs: Any) -> str:
    """SQLite の CRUD。table, operation, payload でテーブル・操作・引数を指定。"""
    _ = kwargs
    return heartbeat_manage_state(table=table, operation=operation, payload=payload or {})


def finish(message: str, **kwargs: Any) -> str:
    _ = kwargs
    return str(message or "").strip()


register(ToolSpec(
    "search_memory",
    "Search scoped memory rows. "
    "Requires memory_class (semantic|procedural|artifact), scope_type, scope_id, and query. "
    "Matches tokens in the scoped active rows; order is match count then newer id.",
    _schema(
        {
            "query": {"type": "string", "description": "Search query"},
            "memory_class": {
                "type": "string",
                "enum": ["semantic", "procedural", "artifact"],
                "description": "Memory class to search",
            },
            "scope_type": {"type": "string", "description": "Scope type"},
            "scope_id": {"type": "string", "description": "Scope id"},
            "max_results": {"type": "integer", "description": "Max results"},
        },
        required=["query", "memory_class", "scope_type", "scope_id"],
    ),
    "local_read", "memory",
    search_memory,
))


register(ToolSpec(
    "manage_state",
    "CRUD on user_tasks, agent_tasks, reminders, finances, interests, audit_log, idle_memory, "
    "memories, working_memory, procedures, artifacts. audit_log is select-only. "
    "select: optional completed/limit. update/delete: payload.id required. "
    "user_tasks: create/finish via task_create/task_update; here only select, and update (content, scheduled_at) "
    "or delete of todos. "
    "insert needs, by table: reminders/agent_tasks scheduled_at+content; finances amount+category; interests name; "
    "memories kind (profile|fact|goal|note), content, scope_type, scope_id "
    "(optional subject, predicate, memory_key, evidence_id, valid_from; same memory_key supersedes, "
    "without memory_key rows append); "
    "working_memory scope_type, scope_id, task_key (optional goal, state, next_actions, resources, status); "
    "procedures scope_type, scope_id, name, steps; artifacts scope_type, scope_id, name, uri (optional summary). "
    "procedures and artifacts are append-only. status/source_type are set by the write path. "
    "Durable facts need evidence_id. Reminders: owner=user|agent, kind=user_reminder|agent_wakeup. "
    "Idle cannot create user-owned rows.",
    _schema(
        {
            "table": {
                "type": "string",
                "enum": [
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
                ],
                "description": "Target table (audit_log is select-only)",
            },
            "operation": {
                "type": "string",
                "enum": ["insert", "select", "update", "delete"],
                "description": "CRUD operation",
            },
            "payload": {
                "type": "object",
                "description": "Operation args (id, content, scheduled_at, completed, limit, ...)",
                "properties": {
                    "id": {"type": "integer"},
                    "content": {"type": "string"},
                    "scheduled_at": {"type": "string"},
                    "completed": {"type": "boolean"},
                    "limit": {"type": "integer"},
                    "source": {"type": "string"},
                    "status": {"type": "string"},
                    "owner": {"type": "string"},
                    "kind": {"type": "string"},
                    "subject": {"type": "string"},
                    "predicate": {"type": "string"},
                    "memory_key": {"type": "string"},
                    "evidence_id": {"type": "integer"},
                    "supersedes": {"type": "integer"},
                    "expires_at": {"type": "string"},
                    "confidence": {"type": "number"},
                    "importance": {"type": "number"},
                    "scope_type": {"type": "string"},
                    "scope_id": {"type": "string"},
                    "valid_from": {"type": "string"},
                    "task_key": {"type": "string"},
                    "goal": {"type": "string"},
                    "state": {"type": "string"},
                    "next_actions": {"type": "string"},
                    "resources": {"type": "string"},
                    "steps": {"type": "string"},
                    "uri": {"type": "string"},
                    "summary": {"type": "string"},
                    "amount": {"type": "number"},
                    "category": {"type": "string"},
                    "memo": {"type": "string"},
                    "date": {"type": "string"},
                    "name": {"type": "string"},
                    "description": {"type": "string"},
                    "url": {"type": "string"},
                },
                "additionalProperties": False,
            },
        },
        required=["table", "operation"],
    ),
    "local_write", "memory",
    manage_state,
))


register(ToolSpec(
    "notify_user",
    "Send a proactive notification. "
    "remind/request_action require commitment_id of a user-owned reminder or user_task. "
    "Optional: title, source, level, subject (dedupe key for inform/suggest/warning).",
    _schema(
        {
            "message": {"type": "string", "description": "Notification body"},
            "intent": {
                "type": "string",
                "enum": ["inform", "suggest", "remind", "request_action", "warning"],
                "description": "Why this notification is sent",
            },
            "title": {"type": "string", "description": "Optional title"},
            "source": {
                "type": "string",
                "enum": ["report", "system", "email"],
                "description": "Notification source",
            },
            "level": {
                "type": "string",
                "enum": ["info", "notice", "warning", "critical"],
                "description": "Severity level",
            },
            "commitment_id": {
                "type": "integer",
                "description": "user-owned reminder or user_task id (required for remind/request_action)",
            },
            "subject": {
                "type": "string",
                "description": "Dedupe key for inform/suggest/warning",
            },
            "urgent": {
                "type": "boolean",
                "description": "Only when the user must see this now (bypasses digest and quiet hours)",
            },
        },
        required=["message", "intent"],
    ),
    "local_write", "os",
    notify_user,
))


register(ToolSpec(
    "finish",
    "End the turn and send the user-facing reply.",
    _schema(
        {"message": {"type": "string", "description": "User-facing reply"}},
        required=["message"],
    ),
    "local_read", "memory",
    finish,
))


register(ToolSpec(
    "notification_digest",
    "Return notifications held back for the digest (oldest first, max 50) and mark them as read. "
    "Use in the morning brief.",
    _schema({}),
    "local_read", "os",
    notification_digest,
))
