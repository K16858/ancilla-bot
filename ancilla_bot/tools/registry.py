"""
ツールレジストリ
"""

from typing import Any

from ancilla_bot.heartbeat.db import manage_state as heartbeat_manage_state
from ancilla_bot.memory.core import build_core_memory
from ancilla_bot.tools.notify_user import notify_user
from ancilla_bot.tools.defs import get_time, load_skill  # noqa: F401  (tools/__init__ が再公開。defs全体を読み込む)
from ancilla_bot.tools.spec import TOOL_DESCRIPTIONS, TOOL_REGISTRY

# TOOL_DESCRIPTIONS は catalog 生成の説明文。
TOOL_DESCRIPTIONS.update({
    # ── Information retrieval ─────────────────────────────────────────────
    # ── File operations ───────────────────────────────────────────────────
    # ── Memory / state ────────────────────────────────────────────────────
    "search_memory": (
        "Search scoped memory rows. "
        "Requires memory_class (semantic|procedural|artifact), scope_type, scope_id, and query. "
        "Matches tokens in the scoped active rows; order is match count then newer id. "
        "action_input: {\"query\": \"...\", \"memory_class\": \"semantic\", "
        "\"scope_type\": \"user\", \"scope_id\": \"default\", \"max_results\": 3}."
    ),
    "manage_state": (
        "CRUD on user_tasks, agent_tasks, reminders, finances, interests, audit_log, idle_memory, "
        "memories, working_memory, procedures, artifacts. "
        "audit_log is select-only (insert/update/delete are rejected). "
        "action_input: {\"table\": \"reminders\", \"operation\": \"select|insert|update|delete\", "
        "\"payload\": {}}. select: optional completed/limit. update/delete: payload.id required. "
        "insert: reminders/tasks need scheduled_at+content; finances need amount+category; interests need name; "
        "memories need kind (profile|fact|goal|note), content, scope_type, and scope_id; "
        "optional subject, predicate, memory_key, evidence_id, valid_from. "
        "Same memory_key supersedes; without memory_key rows append. "
        "working_memory needs scope_type, scope_id, task_key; optional goal, state, next_actions, resources, status. "
        "procedures need scope_type, scope_id, name, steps; optional evidence_id. Append-only; update and delete are rejected. "
        "artifacts need scope_type, scope_id, name, uri; optional summary. Append-only; update and delete are rejected. "
        "status/source_type are set by the write path. Durable facts need evidence_id. "
        "Reminders: owner=user|agent, kind=user_reminder|agent_wakeup. Idle cannot create user-owned rows."
    ),
    # ── Notifications ─────────────────────────────────────────────────────
    "notify_user": (
        "Send a proactive notification. "
        "action_input: {\"message\": \"...\", \"intent\": \"inform|suggest|remind|request_action|warning\"}. "
        "remind/request_action require commitment_id of a user-owned reminder or user_task. "
        "Optional: title, source, level, subject (dedupe key for inform/suggest/warning)."
    ),
    "finish": (
        "End the turn and send the user-facing reply. "
        "action_input: {\"message\": \"...\"}."
    ),
})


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


TOOL_REGISTRY.update({
    "search_memory": search_memory,
    "manage_state": manage_state,
    "notify_user": notify_user,
    "finish": finish,
})

from ancilla_bot.mcp.bridge import register_meta_tools

register_meta_tools()


def _short_tool_description(desc: str) -> str:
    head = desc.split("action_input:", 1)[0].strip()
    return head.rstrip(".") + "."


def build_tools_system_prompt() -> str:
    """
    ツール呼び出し用の System メッセージを組み立てる。
    """
    from ancilla_bot.runtime.capability import format_tools_block

    return build_core_memory(format_tools_block())
