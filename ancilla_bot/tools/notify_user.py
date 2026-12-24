"""
notify_user ツール本体
"""

from __future__ import annotations

from typing import Literal

from ancilla_bot.core.run_context import current_run_id, mark_read_external, run_source
from ancilla_bot.heartbeat.db import mark_run_read_external, try_record_notification_send, user_commitment_exists
from ancilla_bot.notifications import append_notification, append_report, store

_INTENTS = frozenset({"inform", "suggest", "remind", "request_action", "warning"})
_ACTION_INTENTS = frozenset({"remind", "request_action"})


def notify_user(
    message: str,
    *,
    intent: str,
    source: Literal["system", "report", "email"] = "report",
    level: Literal["info", "notice", "warning", "critical"] = "info",
    title: str | None = None,
    commitment_id: int | None = None,
    subject: str | None = None,
    urgent: bool = False,
    **kwargs: object,
) -> str:
    """
    通知を 1 件送る。intent は必須。remind / request_action は user-owned commitment_id が必要。
    """
    _ = kwargs
    if run_source.get() in ("routine", "job"):  # 最後の答えを runner が通知する。ここで送ると二重に届く
        return "Error: ルーチン・頼まれた仕事の実行中は notify_user を使わない。伝えたいことは最後の答えに書く（それが通知になる）。"
    intent_n = str(intent or "").strip().lower()
    if intent_n not in _INTENTS:
        return "Error: intent must be inform, suggest, remind, request_action, or warning."
    if intent_n in _ACTION_INTENTS:
        if commitment_id is None:
            return "Error: remind/request_action requires commitment_id of a user-owned reminder or user_task."
        try:
            cid = int(commitment_id)
        except (TypeError, ValueError):
            return "Error: commitment_id must be an integer."
        if not user_commitment_exists(cid):
            return "Error: commitment_id is not a user-owned reminder or user_task."
        subject_key = f"commitment:{cid}"
    else:
        subject_key = (subject or "").strip()
        cid = None

    if subject_key and not try_record_notification_send(intent_n, subject_key):
        return "Error: already notified for this intent and subject."

    try:
        detail = f"intent={intent_n}"
        if cid is not None:
            detail += f" commitment_id={cid}"
        if source == "report":
            append_report(title=title or "自律報告", message=message, detail=detail, urgent=urgent is True)
        elif source in {"email", "system"}:
            append_notification(
                message=message,
                source=source,
                level=level,
                title=title,
                detail=detail,
                category="reminder" if cid is not None else None,
                urgent=urgent is True,
            )
        else:
            return f"Error: unsupported source '{source}'."
    except Exception as e:
        return f"Error: notify_user failed: {e}"
    return "OK"


def notification_digest(**kwargs: object) -> str:
    """まとめに回した通知（まだ読んでいないもの）を古い順に最大50件返し、読んだ印を付ける。"""
    _ = kwargs
    # ponytail: 読んだ時点で印を付ける。このあとブリーフの実行が失敗すると、その分は次回のまとめに出ない。
    rows = store.take_digest(50)
    if not rows:
        return "まとめに回した通知はありません。"
    mark_read_external()  # 仕事の結果やメールの件名など、外の人が書いた文が入る
    mark_run_read_external(current_run_id.get())
    lines = []
    for r in rows:
        head = r["title"] or r["source"]
        lines.append(f"- {r['created_at'][5:16].replace('T', ' ')} [{head}] {r['message'][:200]}（理由: {r['reason'] or '-'}）")
    return "\n".join(lines)
