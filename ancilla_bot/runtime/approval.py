"""Human-in-the-loop approval for gated tool calls."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import quote

from ancilla_bot import packs, settings
from ancilla_bot.heartbeat.db import (
    add_job_note,
    create_pending_approval,
    get_agent_run,
    claim_pending_approval,
    get_pending_approval,
    list_pending_approvals,
    pending_approvals_signature,
    resolve_pending_approval,
    update_agent_run_status,
)

_APPROVE_RE = re.compile(r"^\s*(?:/)?approve\s+(\S+)\s*$", re.IGNORECASE)
_REJECT_RE = re.compile(r"^\s*(?:/)?reject\s+(\S+)\s*$", re.IGNORECASE)


def approval_request_message(run_id: str, tool_name: str, args: dict[str, Any]) -> str:
    detail = packs.approval_detail(tool_name, args)
    args = {k: v for k, v in args.items() if k != "_card"}
    return (
        f"承認が必要です (run_id={run_id})\n"
        f"tool: {tool_name}\n"
        f"{detail}"
        f"args: {args}\n"
        f"承認: approve {run_id}\n"
        f"拒否: reject {run_id}"
    )


def job_wait_note(tool_name: str) -> str:
    return f"{tool_name} の承認待ち。承認すると仕事の続きを進める。"


def note_job_approval(run: dict[str, Any], tool_name: str, note: str, *, resume: bool = False) -> None:
    """job の Run の承認が片付いたら、progress の「承認待ち」を書き換える。"""
    if run.get("task_id") is not None:
        add_job_note(run["task_id"], note, replace=job_wait_note(tool_name), resume=resume)


def save_pending_approval(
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
) -> str:
    create_pending_approval(
        run_id=run_id,
        tool_name=tool_name,
        args=args,
        turn_index=turn_index,
        step_id=step_id,
        messages=messages,
        assistant_raw=assistant_raw,
        assistant_message=assistant_message,
        source=source,
    )
    update_agent_run_status(run_id, "awaiting_approval")
    return approval_request_message(run_id, tool_name, args)


def parse_approval_command(text: str) -> tuple[str, str] | None:
    """`approve <id>` / `reject <id>` なら ("approve"|"reject", run_id)、それ以外は None。"""
    raw = (text or "").strip()
    for action, rx in (("approve", _APPROVE_RE), ("reject", _REJECT_RE)):
        m = rx.match(raw)
        if m:
            return action, m.group(1)
    return None


def try_handle_approval_command(text: str, by: str = "chat") -> str | None:
    parsed = parse_approval_command(text)
    if parsed is None:
        return None
    action, run_id = parsed
    return (approve_run if action == "approve" else reject_run)(run_id, by)


def request_core_approval(action: str, run_id: str, via: str) -> str:
    """Discord / Slack / CLI 用: 承認・拒否を Core に頼む（承認したツールは Core 内で動く）。ローカルでは実行しない。"""
    import httpx

    from ancilla_bot.cli.health import AUTH_FAILED_MSG, core_headers, core_url

    try:
        r = httpx.post(
            f"{core_url()}/approvals/{quote(run_id, safe='')}/{action}", json={"via": via}, headers=core_headers(), timeout=90
        )
        if r.status_code in (401, 403):
            return AUTH_FAILED_MSG
        r.raise_for_status()
        return str(r.json().get("message", ""))
    except httpx.ConnectError:
        return "デーモンに接続できません。ancilla start で起動しているか確認してください。"
    except httpx.TimeoutException:
        return "Core の応答がタイムアウトしました。承認したツールはまだ実行中かもしれません。結果は WebUI か `ancilla runs` で確認してください。"
    except (httpx.HTTPError, ValueError) as e:
        return f"承認の依頼に失敗しました: {e}"


def list_pending() -> list[dict[str, Any]]:
    """Client API 用: 承認待ちの一覧（説明文と期限つき）。"""
    from ancilla_bot.runtime.capability import effect_for
    from ancilla_bot.runtime.policy import approval_mode

    ttl = settings.get("ANCILLA_APPROVAL_TTL_HOURS")
    out = []
    for p in list_pending_approvals():
        args = json.loads(p.pop("args_json") or "{}")
        created = datetime.strptime(str(p["created_at"]), "%Y-%m-%d %H:%M:%S")
        detail = packs.approval_detail(p["tool_name"], args, created)
        args.pop("_card", None)
        effect = effect_for(p["tool_name"])
        remember = []
        if p["tool_name"] not in packs.args_tools():  # 引数判定ツールは allow ルールもツール名の許可も効かない
            if effect == "external_write" and approval_mode() == "standard":  # 許可（permit）が効くのはここだけ
                remember.append("task")
            if effect != "privileged":
                remember.append("always")
        out.append({
            "run_id": p["run_id"], "tool": p["tool_name"], "args": args, "description": detail,
            "effect": effect, "remember_options": remember,
            "created_at": p["created_at"], "expires_at": (created + timedelta(hours=ttl)).strftime("%Y-%m-%d %H:%M:%S"),
            "source": p["source"],
        })
    return out


def signature() -> str:
    return hashlib.sha256(repr(pending_approvals_signature()).encode()).hexdigest()


def _expired(pending: dict[str, Any]) -> bool:
    ttl = settings.get("ANCILLA_APPROVAL_TTL_HOURS")
    created = datetime.strptime(str(pending["created_at"]), "%Y-%m-%d %H:%M:%S")
    return datetime.now() - created > timedelta(hours=ttl)


def reject_run(run_id: str, by: str = "cli") -> str:
    run = get_agent_run(run_id)
    if run is None:
        return f"agent_run not found: {run_id}"
    pending = get_pending_approval(run_id)
    if pending is None:
        return f"No pending approval for run: {run_id}"
    if not claim_pending_approval(int(pending["id"]), by):
        return f"No pending approval for run: {run_id}"
    resolve_pending_approval(int(pending["id"]), "rejected")
    update_agent_run_status(run_id, "cancelled", last_error="approval rejected")
    note_job_approval(run, pending["tool_name"], f"{pending['tool_name']} の承認は拒否された。")
    return f"Rejected tool {pending['tool_name']} for run {run_id}."


def approve_run(run_id: str, by: str = "cli") -> str:
    from ancilla_bot.core.agent_loop import continue_after_approval
    from ancilla_bot.core.run_context import approver

    run = get_agent_run(run_id)
    if run is None:
        return f"agent_run not found: {run_id}"
    if run.get("status") != "awaiting_approval":
        return f"Run {run_id} is not awaiting approval (status={run.get('status')})."
    pending = get_pending_approval(run_id)
    if pending is None:
        return f"No pending approval for run: {run_id}"
    if _expired(pending):
        resolve_pending_approval(int(pending["id"]), "rejected")
        update_agent_run_status(run_id, "cancelled", last_error="approval expired")
        note_job_approval(run, pending["tool_name"], f"{pending['tool_name']} の承認は期限切れになった。")
        return f"Approval for run {run_id} expired; rejected."
    if not claim_pending_approval(int(pending["id"]), by):  # 同時承認の負け側は実行しない
        return f"Approval for run {run_id} was already handled."
    token = approver.set(by)
    try:
        answer, _emotion = continue_after_approval(run_id, pending)
    except BaseException:
        resolve_pending_approval(int(pending["id"]), "failed")
        raise
    finally:
        approver.reset(token)
    return answer
