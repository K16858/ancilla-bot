"""
Native tool calling 用 JSON Schema（Ollama tools parameters）
"""

from __future__ import annotations

from typing import Any

_EMPTY_OBJECT: dict[str, Any] = {
    "type": "object",
    "properties": {},
    "additionalProperties": False,
}


def _schema(
    properties: dict[str, Any],
    *,
    required: list[str] | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
    }
    if required:
        out["required"] = required
    return out


TOOL_PARAMETERS: dict[str, dict[str, Any]] = {
    "get_time": _EMPTY_OBJECT,
    "web_search": _schema(
        {
            "unknown": {"type": "string", "description": "What to look up (sent to the search API)"},
            "hypothesis": {
                "type": "string",
                "description": "Optional guess; not included in the search query",
            },
            "max_results": {"type": "integer", "description": "Max results (default 5)"},
        },
        required=["unknown"],
    ),
    "fetch_page": _schema(
        {
            "url": {"type": "string", "description": "HTTP or HTTPS URL"},
            "max_chars": {"type": "integer", "description": "Max characters to return"},
        },
        required=["url"],
    ),
    "list_workspace": _schema(
        {
            "path": {"type": "string", "description": "Relative path inside workspace"},
            "max_entries": {"type": "integer", "description": "Max entries (default 100)"},
            "max_depth": {"type": "integer", "description": "Max directory depth (default 4)"},
        },
    ),
    "read_file": _schema(
        {
            "path": {"type": "string", "description": "File path relative to workspace"},
            "max_lines": {"type": "integer", "description": "Max lines to read"},
        },
        required=["path"],
    ),
    "write_file": _schema(
        {
            "path": {"type": "string", "description": "File path relative to workspace"},
            "content": {"type": "string", "description": "Full file content"},
        },
        required=["path", "content"],
    ),
    "edit_file_safe": _schema(
        {
            "path": {"type": "string", "description": "File path relative to workspace"},
            "operation": {
                "type": "string",
                "enum": ["append", "replace"],
                "description": "append or replace",
            },
            "content": {"type": "string", "description": "Content for append"},
            "old": {"type": "string", "description": "String to replace (replace mode)"},
            "new": {"type": "string", "description": "Replacement text"},
            "start_line": {"type": "integer", "description": "Start line for line replace (1-based)"},
            "end_line": {"type": "integer", "description": "End line for line replace (1-based)"},
        },
        required=["path", "operation"],
    ),
    "trash_file": _schema(
        {"path": {"type": "string", "description": "Path to move into .trash/"}},
        required=["path"],
    ),
    "move_file": _schema(
        {
            "src": {"type": "string", "description": "Source path inside workspace"},
            "dest": {"type": "string", "description": "Destination path inside workspace"},
        },
        required=["src", "dest"],
    ),
    "workspace_inventory": _schema(
        {
            "path": {"type": "string", "description": "Relative path inside workspace"},
            "max_entries": {"type": "integer", "description": "Max entries (default 200)"},
        },
    ),
    "bash": _schema(
        {
            "command": {"type": "string", "description": "Shell command to run"},
            "timeout_sec": {"type": "integer", "description": "Timeout in seconds (default 60)"},
            "stdin_text": {"type": "string", "description": "Optional stdin input"},
        },
        required=["command"],
    ),
    "load_skill": _schema(
        {"name": {"type": "string", "description": "Skill name from the catalog"}},
        required=["name"],
    ),
    "set_persona": _schema(
        {
            "name": {"type": "string", "description": "Persona name"},
            "temporary": {
                "type": "boolean",
                "description": "If true, switch only for this run; do not change the saved persona",
            },
        },
        required=["name"],
    ),
    "search_memory": _schema(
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
    "get_user_context": _EMPTY_OBJECT,
    "update_user_goal": _schema(
        {
            "goal": {"type": "string", "description": "Goal text"},
            "term": {
                "type": "string",
                "enum": ["short", "long"],
                "description": "Goal term (default short)",
            },
        },
        required=["goal"],
    ),
    "manage_state": _schema(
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
    "notify_user": _schema(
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
        },
        required=["message", "intent"],
    ),
    "finish": _schema(
        {"message": {"type": "string", "description": "User-facing reply"}},
        required=["message"],
    ),
    "use_edgedevice": _schema(
        {
            "target": {"type": "string", "description": "Optional edge device target"},
            "reason": {"type": "string", "description": "Why edge session is needed"},
        },
    ),
    "end_edge_session": _EMPTY_OBJECT,
    "get_image": _schema(
        {
            "reason": {"type": "string", "description": "Why capture is needed"},
            "timeout_sec": {"type": "integer", "description": "Timeout in seconds (default 60)"},
        },
    ),
    "get_audio": _schema(
        {
            "reason": {"type": "string", "description": "Why capture is needed"},
            "timeout_sec": {"type": "integer", "description": "Timeout in seconds (default 60)"},
        },
    ),
    "homelab_list_hosts": _EMPTY_OBJECT,
    "homelab_list_services": _schema(
        {"host": {"type": "string", "description": "Optional host id to filter by"}},
    ),
    "homelab_inspect": _schema(
        {"id": {"type": "string", "description": "Host id or service id"}},
        required=["id"],
    ),
    "homelab_get_status": _schema(
        {"id": {"type": "string", "description": "Optional host or service id (omit for a summary of all)"}},
    ),
    "homelab_get_metrics": _schema(
        {"id": {"type": "string", "description": "Host id"}},
        required=["id"],
    ),
    "homelab_list_incidents": _schema(
        {
            "all": {"type": "boolean", "description": "Include resolved incidents"},
            "limit": {"type": "integer", "description": "Max incidents (default 20)"},
        },
    ),
    "homelab_get_incident": _schema(
        {"id": {"type": "string", "description": "Incident id, e.g. INC-000001"}},
        required=["id"],
    ),
    "homelab_get_actions": _schema(
        {"target": {"type": "string", "description": "Service id filter"}},
    ),
    "homelab_run_action": _schema(
        {
            "action": {"type": "string", "enum": ["logs", "restart"]},
            "target": {"type": "string", "description": "Service id declared in homelab.yaml"},
            "lines": {"type": "integer", "description": "logs only: number of lines (1-500, default 100)"},
        },
        required=["action", "target"],
    ),
    "homelab_get_events": _schema(
        {
            "subject": {"type": "string", "description": "Host/Service id filter"},
            "since": {"type": "string", "description": "Relative (30m, 24h, 7d) or ISO time"},
            "limit": {"type": "integer", "description": "Max events (default 50)"},
        },
    ),
    "search_arxiv": _schema(
        {
            "query": {"type": "string", "description": "arXiv search query"},
            "max_results": {"type": "integer", "description": "Max papers (default 5)"},
        },
        required=["query"],
    ),
    "routine_create": _schema(
        {
            "title": {"type": "string", "description": "Short routine title"},
            "prompt": {"type": "string", "description": "What to do each time, written as an instruction to yourself"},
            "kind": {"type": "string", "enum": ["daily", "weekly", "interval"]},
            "time": {"type": "string", "description": "Local time HH:MM (daily/weekly)"},
            "weekdays": {
                "type": "array",
                "items": {"type": "integer"},
                "description": "Weekdays 0=Mon..6=Sun (weekly only)",
            },
            "every_min": {"type": "integer", "description": "Interval in minutes, >= 5 (interval only)"},
        },
        required=["title", "prompt", "kind"],
    ),
    "routine_list": _schema(
        {"include_disabled": {"type": "boolean", "description": "Include stopped routines"}},
    ),
    "routine_stop": _schema(
        {"routine_id": {"type": "integer", "description": "Routine ID to stop"}},
        required=["routine_id"],
    ),
    "timer_set": _schema(
        {
            "duration_sec": {"type": "integer", "description": "Timer duration in seconds (1..604800)"},
            "label": {"type": "string", "description": "Optional timer label"},
        },
        required=["duration_sec"],
    ),
    "timer_list": _schema(
        {
            "include_finished": {"type": "boolean", "description": "Include stopped/cancelled timers"},
        },
    ),
    "timer_update": _schema(
        {
            "timer_id": {"type": "string", "description": "Timer ID, e.g. TMR-0001"},
            "duration_sec": {"type": "integer", "description": "New remaining duration in seconds"},
            "add_sec": {"type": "integer", "description": "Seconds to add (negative to shorten)"},
            "label": {"type": "string", "description": "New timer label"},
        },
        required=["timer_id"],
    ),
    "timer_stop": _schema(
        {
            "timer_id": {"type": "string", "description": "Timer ID to stop (omit to stop all firing timers)"},
        },
    ),
    "timer_cancel": _schema(
        {
            "timer_id": {"type": "string", "description": "Timer ID to cancel, e.g. TMR-0001"},
        },
        required=["timer_id"],
    ),
}


def get_native_parameters(tool_name: str) -> dict[str, Any]:
    from ancilla_bot.mcp.bridge import MCP_NATIVE_SCHEMAS

    if tool_name in MCP_NATIVE_SCHEMAS:
        return MCP_NATIVE_SCHEMAS[tool_name]
    return TOOL_PARAMETERS.get(tool_name, _EMPTY_OBJECT)
