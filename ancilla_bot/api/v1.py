"""クライアント API（/api/v1）の参照系。参照系のうち HomeLab などの機能は Pack（api_get）が返す。

route(path, query) -> (status, body)。観測時刻は evidence[].observed_at / evaluated_at / last_seen などに載る。
"""

from __future__ import annotations

from typing import Any

from ancilla_bot import packs
from ancilla_bot.assistant import timers
from ancilla_bot.notifications import store as notif_store


def route(path: str, q: dict[str, str]) -> tuple[int, Any]:
    parts = [p for p in path[len("/api/v1"):].split("/") if p]
    if parts == ["features"]:
        from ancilla_bot.api.onboarding_api import redact_urls
        from ancilla_bot.cli.commands.doctor import collect_checks

        return 200, [{**c, "detail": redact_urls(c["detail"])} for c in collect_checks(include_core=False)]
    if parts == ["approvals"]:
        from ancilla_bot.runtime import approval
        return 200, approval.list_pending()
    if parts == ["timers"]:
        inc = (q.get("all") or "").strip().lower() in ("1", "true", "yes")
        return 200, timers.list_timers_payload(include_finished=inc)
    if len(parts) == 2 and parts[0] == "timers":
        item = timers.get_timer(parts[1])
        return (200, item) if item else (404, {"error": "not found"})
    if parts == ["notifications"]:
        try:
            since_id = int(q.get("since_id") or 0)
            limit = int(q.get("limit") or 50)
        except ValueError:
            return 400, {"error": "since_id / limit は整数で指定してください"}
        return 200, notif_store.list_notifications(since_id=since_id, limit=limit)
    if (r := packs.api_get(parts, q)) is not None:  # HomeLab など Pack の GET（nodes / events / incidents / hosts ...）
        return r
    return 404, {"error": "not found"}
