"""時刻・タイマー・ルーチンのツール。"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from ancilla_bot.assistant.timers import (
    tool_timer_cancel,
    tool_timer_list,
    tool_timer_set,
    tool_timer_stop,
    tool_timer_update,
)
from ancilla_bot.autonomy.routines import tool_routine_create, tool_routine_list, tool_routine_stop
from ancilla_bot.core.events import routine_events
from ancilla_bot.tools.schemas import _EMPTY_OBJECT, _schema
from ancilla_bot.tools.spec import ToolSpec, register


def get_time(**kwargs: Any) -> str:
    """現在の日時を返す。"""
    _ = kwargs
    now = datetime.now()
    return f"{now.strftime('%Y-%m-%d %A %H:%M:%S')}"


register(ToolSpec(
    "get_time",
    "Return current date/time.",
    _EMPTY_OBJECT,
    "local_read", "os",
    get_time,
))

register(ToolSpec(
    "routine_create",
    "Create a recurring routine: the agent runs `prompt` on a schedule in the background and notifies the result. "
    "The final answer of each run is delivered as the notification, so `prompt` should not ask to send notifications. "
    "Times are local time. kind: daily (needs time), weekly (needs time and weekdays, 0=Mon..6=Sun), "
    "interval (needs every_min >= 5), event (needs event; optional match). "
    "An event routine runs when that event happens, at most once per 10 minutes (several events are combined into one run), "
    "and the matching events are appended to `prompt`. Events: "
    + "; ".join(f"{k} = {v}" for k, v in routine_events(all_known=True).items())  # import のときに設定を読まない（.env はまだ）
    + ". Only events of features that are set up can be used (otherwise the error lists the usable ones). "
    "match: only events whose subject or payload contains this text.",
    _schema(
        {
            "title": {"type": "string", "description": "Short routine title"},
            "prompt": {"type": "string", "description": "What to do each time, written as an instruction to yourself"},
            "kind": {"type": "string", "enum": ["daily", "weekly", "interval", "event"]},
            "event": {"type": "string", "enum": list(routine_events(all_known=True)), "description": "Event kind (event only)"},
            "match": {"type": "string", "description": "Optional substring filter on the event's subject/payload (event only)"},
            "time": {"type": "string", "description": "Local time HH:MM (daily/weekly)"},
            "weekdays": {
                "type": "array",
                "items": {"type": "integer"},
                "description": "Weekdays 0=Mon..6=Sun (weekly only)",
            },
            "every_min": {"type": "integer", "description": "Interval in minutes, >= 5 (interval only)"},
            "steps": {
                "type": "object",
                "description": (
                    "Optional fixed steps run WITHOUT the LLM (then `prompt` is only a short description). "
                    '{"steps": [{"tool": name, "args": {...}, "save_as": "file"?} | {"script": "sh", "runner": "sandbox"|"host"}], '
                    '"page": {"slug", "title"}?}. At most 10 steps. Tool steps: read-only tools only; output saved to '
                    "sandbox/routines/<id>/<save_as>. sandbox scripts run in Docker (no approval); host scripts need the user's "
                    "approval first (ancilla drafts). The last step's output is the notification (and the page, if given)."
                ),
            },
        },
        required=["title", "prompt", "kind"],
    ),
    "local_write", "assistant",
    tool_routine_create,
))

register(ToolSpec(
    "routine_list",
    "List routines (disabled ones hidden by default).",
    _schema({"include_disabled": {"type": "boolean", "description": "Include stopped routines"}}),
    "local_read", "assistant",
    tool_routine_list,
))

register(ToolSpec(
    "routine_stop",
    "Stop (disable) a routine.",
    _schema(
        {"routine_id": {"type": "integer", "description": "Routine ID to stop"}},
        required=["routine_id"],
    ),
    "local_write", "assistant",
    tool_routine_stop,
))

register(ToolSpec(
    "timer_set",
    "Create a countdown timer in seconds.",
    _schema(
        {
            "duration_sec": {"type": "integer", "description": "Timer duration in seconds (1..604800)"},
            "label": {"type": "string", "description": "Optional timer label"},
        },
        required=["duration_sec"],
    ),
    "local_write", "assistant",
    tool_timer_set,
))

register(ToolSpec(
    "timer_list",
    "List active countdown timers (and optionally finished ones).",
    _schema(
        {"include_finished": {"type": "boolean", "description": "Include stopped/cancelled timers"}},
    ),
    "local_read", "assistant",
    tool_timer_list,
))

register(ToolSpec(
    "timer_update",
    "Update a running timer's duration, add/subtract seconds, or rename its label.",
    _schema(
        {
            "timer_id": {"type": "string", "description": "Timer ID, e.g. TMR-0001"},
            "duration_sec": {"type": "integer", "description": "New remaining duration in seconds"},
            "add_sec": {"type": "integer", "description": "Seconds to add (negative to shorten)"},
            "label": {"type": "string", "description": "New timer label"},
        },
        required=["timer_id"],
    ),
    "local_write", "assistant",
    tool_timer_update,
))

register(ToolSpec(
    "timer_stop",
    "Stop a firing (ringing) timer alarm. Omit timer_id to stop all firing timers.",
    _schema(
        {"timer_id": {"type": "string", "description": "Timer ID to stop (omit to stop all firing timers)"}},
    ),
    "local_write", "assistant",
    tool_timer_stop,
))

register(ToolSpec(
    "timer_cancel",
    "Cancel a running or firing timer.",
    _schema(
        {"timer_id": {"type": "string", "description": "Timer ID to cancel, e.g. TMR-0001"}},
        required=["timer_id"],
    ),
    "local_write", "assistant",
    tool_timer_cancel,
))
