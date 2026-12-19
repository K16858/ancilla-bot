"""Slow/Fast ハートビートと proactive 実行。"""

from __future__ import annotations

import os
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Final

from loguru import logger

from ancilla_bot.api.ws_server import is_device_connected, is_edge_session
from ancilla_bot.ambient.aggregator import collect_context_snapshot
from ancilla_bot.core.agent_loop import SUSPENDED_REPLY, run_agent_loop_with_tools
from ancilla_bot.core.cancel import is_cancelled
from ancilla_bot.core.execution import AgentRuntime
from ancilla_bot.core.state import STATE
from ancilla_bot.heartbeat import retry as heartbeat_retry
from ancilla_bot.heartbeat.db import (
    ensure_open_working_memory,
    get_due_reminders,
    get_due_tasks,
    has_due_work,
    mark_agent_tasks_completed,
    mark_reminders_completed,
    mark_user_tasks_completed,
    settle_agent_task_after_run,
    wakeup_resume,
)
from ancilla_bot.llm.errors import LLM_ERROR_PREFIX
from ancilla_bot.memory.conversation_store import load_active_history
from ancilla_bot.notifications import append_notification

HEARTBEAT_TIME_STR = os.getenv("ANCILLA_HEARTBEAT_TIME", "03:00")
HEARTBEAT_INTERVAL_SEC = 60
DEFAULT_CONVERSATION_DIR = Path(os.getenv("ANCILLA_CONVERSATION_DIR", "data/conversation"))

# エージェント応答がエラーとみなされるプレフィックス（ハートビート完了判定用）
_AGENT_ERROR_PREFIXES: Final[tuple[str, ...]] = (
    "内部エラー",
    "処理を完了できませんでした",
    "バックグラウンド処理中",
    "応答の解析に失敗",
    LLM_ERROR_PREFIX,
    "処理をキャンセル",
)


def is_agent_success(response: str) -> bool:
    """エージェント応答が有効（エラーでない）かどうか判定する。"""
    if not response or len(response) < 5:
        return False
    if response.strip() == SUSPENDED_REPLY:
        return False
    for prefix in _AGENT_ERROR_PREFIXES:
        if response.startswith(prefix):
            return False
    # 生 JSON がそのまま返ってきた場合も失敗扱い
    stripped = response.strip()
    if stripped.startswith("{") and stripped.endswith("}"):
        return False
    return True


def _is_heartbeat_interrupted(response: str) -> bool:
    if not response:
        return False
    if response.strip() == SUSPENDED_REPLY:
        return True
    return response.startswith("処理をキャンセル")


def _complete_due_rows(rows: list[dict[str, Any]]) -> None:
    user_ids = [t["id"] for t in rows if t.get("_table") == "user_tasks"]
    reminder_ids = [t["id"] for t in rows if t.get("_table") == "reminders"]
    agent_ids = []
    for t in rows:
        if t.get("_table") != "agent_tasks":
            continue
        key = str(t.get("task_key") or "").strip()
        if key:
            settle_agent_task_after_run(int(t["id"]), key)
        else:
            agent_ids.append(t["id"])
    mark_user_tasks_completed(user_ids)
    mark_agent_tasks_completed(agent_ids)
    mark_reminders_completed(reminder_ids)


def _poison_due_rows(rows: list[dict[str, Any]], response: str) -> None:
    if not rows:
        return
    _complete_due_rows(rows)
    ids = [r["id"] for r in rows]
    append_notification(
        f"ハートビートが繰り返し失敗したため完了にしました: {ids}",
        source="system",
        level="warning",
        detail=(response or "")[:200],
    )
    logger.warning("fast heartbeat: poisoned ids={}", ids)


def _parse_heartbeat_time(s: str) -> tuple[int, int]:
    """ANCILLA_HEARTBEAT_TIME を (hour, minute) にパース。デフォルト (3, 0)。"""
    s = (s or "03:00").strip()
    try:
        parts = s.split(":")
        hour = int(parts[0]) % 24
        minute = int(parts[1]) if len(parts) > 1 else 0
        return (hour, minute)
    except (ValueError, IndexError):
        return (3, 0)


def slow_heartbeat_loop(runtime: AgentRuntime, stop: threading.Event) -> None:
    """1分ごとに時刻を確認し、設定時刻かつ未実行なら run_summarize を実行。"""
    hour_target, minute_target = _parse_heartbeat_time(HEARTBEAT_TIME_STR)
    last_run_path = Path(os.getenv("ANCILLA_CONVERSATION_DIR", str(DEFAULT_CONVERSATION_DIR))) / "heartbeat_last_run.txt"
    last_run_path.parent.mkdir(parents=True, exist_ok=True)

    while not stop.is_set():
        try:
            now = datetime.now()
            today = now.strftime("%Y-%m-%d")
            if last_run_path.exists():
                try:
                    last = last_run_path.read_text(encoding="utf-8").strip()
                    if last == today:
                        stop.wait(HEARTBEAT_INTERVAL_SEC)
                        continue
                except OSError:
                    pass
            if now.hour == hour_target and now.minute == minute_target:
                if is_edge_session():
                    stop.wait(HEARTBEAT_INTERVAL_SEC)
                    continue
                if runtime.try_begin("maintenance"):
                    try:
                        from ancilla_bot.batch.summarize import run_summarize

                        # その日の要約・ベクトル化
                        run_summarize()
                        last_run_path.write_text(today, encoding="utf-8")
                        logger.info("run_summarize done for {}", today)
                    except Exception as e:
                        logger.warning("run_summarize failed: {}", e)
                    finally:
                        runtime.end()
        except Exception as e:
            logger.warning("loop error: {}", e)
        stop.wait(HEARTBEAT_INTERVAL_SEC)


def _build_fast_heartbeat_message(
    tasks: list,
    reminders: list,
    *,
    date_changed: bool,
    today: str,
) -> str:
    """取得したタスク・リマインダーと日付変更イベントから擬似メッセージを組み立てる。"""
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    if date_changed:
        parts = [
            f"[SYSTEM_EVENT] 日付が {today} に変更されました。現在時刻は{now_str}です。"
        ]
    else:
        parts = [f"[SYSTEM_EVENT] 現在時刻は{now_str}です。"]
    if is_device_connected():
        parts.append(
            "[エッジデバイス接続中] カメラ・マイク付きのデバイスが現在接続されています。"
            "必要と判断した場合は use_edgedevice ツールでデバイスとやりとりできます。"
        )
    for t in tasks:
        parts.append(f"タスクID #{t['id']}: {t['content']}（予定: {t['scheduled_at']}）")
    for r in reminders:
        parts.append(f"リマインダーID #{r['id']}: {r['content']}（予定: {r['scheduled_at']}）")
    parts.append("ユーザーに適切な通知を行い、タスクを完了状態にしてください。")
    return "\n".join(parts)


def _build_agent_wakeup_message(wakeups: list) -> str:
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    parts = [
        f"[SYSTEM_EVENT: AGENT_WAKEUP] 現在時刻は{now_str}です。",
        "これらは Ancilla 自身の再開予約です。ユーザーへの行動要求やリマインド通知はしないでください。",
    ]
    for r in wakeups:
        parts.append(f"wakeup #{r['id']}: {r['content']}（予定: {r['scheduled_at']}）")
    parts.append("作業を再開し、完了したら当該 wakeup を completed にしてください。")
    return "\n".join(parts)


def _load_proactive_rules() -> list[dict[str, Any]]:
    import yaml

    path = Path(os.getenv("ANCILLA_PROACTIVE_RULES_PATH", "data/proactive_rules.yaml"))
    if not path.exists():
        return []
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    rules = data.get("rules") or []
    return [r for r in rules if isinstance(r, dict)]


def _maybe_run_proactive(snapshot: dict[str, Any], runtime: AgentRuntime) -> None:
    from ancilla_bot.personal_model import load as load_personal_model
    from ancilla_bot.proactive import can_interrupt, evaluate, note_interrupt

    rules = _load_proactive_rules()
    if not rules or not STATE.user_has_interacted:
        return
    last_interaction = (
        datetime.fromtimestamp(STATE.last_user_input_time)
        if STATE.last_user_input_time > 0
        else datetime.now()
    )
    action = evaluate(snapshot, load_personal_model(), rules, last_interaction)
    if action is None or not can_interrupt(action, STATE.last_proactive_dt):
        return
    if not runtime.try_begin("autonomous"):
        return
    note_interrupt()
    try:
        pseudo = f"[SYSTEM_EVENT:PROACTIVE:{action.trigger}] {action.content}"
        history = STATE.shared_history if STATE.shared_history is not None else load_active_history()
        response, _emotion = run_agent_loop_with_tools(
            pseudo, history, on_turn=None, source="proactive"
        )
        if response.strip():
            append_notification(
                response.strip(),
                source="system",
                level="info",
                detail=f"proactive={action.trigger}",
            )
        # SYSTEM_EVENT 往復は共有履歴/overflow に残さない
        STATE.last_proactive_dt = datetime.now()
        logger.info("proactive action triggered: {}", action.trigger)
    except Exception as e:
        logger.warning("proactive run failed: {}", e)
    finally:
        runtime.end()


def fast_heartbeat_loop(runtime: AgentRuntime, stop: threading.Event) -> None:
    """該当タスク・リマインダーがあれば擬似メッセージを ReAct に投入"""
    while not stop.is_set():
        try:
            if is_edge_session() or is_cancelled():
                stop.wait(HEARTBEAT_INTERVAL_SEC)
                continue
            now = datetime.now()
            today = now.strftime("%Y-%m-%d")
            date_changed = STATE.last_heartbeat_date is not None and today != STATE.last_heartbeat_date
            STATE.last_heartbeat_date = today

            if not date_changed and not has_due_work(at=now):
                snapshot = collect_context_snapshot(STATE.last_user_input_time)
                if snapshot:
                    logger.debug("ambient snapshot keys={}", list(snapshot.keys()))
                    threading.Thread(
                        target=_maybe_run_proactive,
                        args=(snapshot, runtime),
                        daemon=True,
                        name="proactive",
                    ).start()
                stop.wait(HEARTBEAT_INTERVAL_SEC)
                continue
            tasks = heartbeat_retry.actionable(get_due_tasks(at=now))
            reminders = heartbeat_retry.actionable(get_due_reminders(at=now, kind="user_reminder"))
            wakeups = heartbeat_retry.actionable(get_due_reminders(at=now, kind="agent_wakeup"))
            if not date_changed and not tasks and not reminders and not wakeups:
                stop.wait(HEARTBEAT_INTERVAL_SEC)
                continue
            if not runtime.try_begin("autonomous"):
                stop.wait(HEARTBEAT_INTERVAL_SEC)
                continue
            try:
                history = STATE.shared_history if STATE.shared_history is not None else load_active_history()
                from ancilla_bot.runtime.persona import begin_temporary_persona, end_temporary_persona

                if date_changed or tasks or reminders:
                    personas = {
                        str(t.get("persona") or "").strip()
                        for t in tasks
                        if t.get("_table") == "agent_tasks" and str(t.get("persona") or "").strip()
                    }
                    tmp_persona = next(iter(personas)) if len(personas) == 1 else ""
                    keyed = [
                        t
                        for t in tasks
                        if t.get("_table") == "agent_tasks" and str(t.get("task_key") or "").strip()
                    ]
                    keys = {str(t.get("task_key") or "").strip() for t in keyed}
                    run_task_key = next(iter(keys)) if len(keys) == 1 else ""
                    try:
                        if tmp_persona:
                            begin_temporary_persona(tmp_persona)
                        for t in keyed:
                            created = ensure_open_working_memory(
                                str(t.get("task_key") or ""),
                                goal=str(t.get("content") or ""),
                            )
                            if created.startswith("Error:"):
                                logger.warning(
                                    "working memory for {}: {}",
                                    t.get("task_key"),
                                    created,
                                )
                        pseudo = _build_fast_heartbeat_message(
                            tasks,
                            reminders,
                            date_changed=date_changed,
                            today=today,
                        )
                        response, _emotion = run_agent_loop_with_tools(
                            pseudo,
                            history,
                            on_turn=None,
                            source="heartbeat",
                            task_key=run_task_key,
                        )
                        due_rows = tasks + reminders
                        if _is_heartbeat_interrupted(response):
                            logger.info("fast heartbeat: interrupted")
                        elif is_agent_success(response):
                            _complete_due_rows(due_rows)
                            heartbeat_retry.record_success(due_rows)
                            if response.strip():
                                append_notification(
                                    response.strip(),
                                    source="system",
                                    level="info",
                                    detail=f"tasks={len(tasks)}, reminders={len(reminders)}",
                                    category="reminder" if reminders else "system",
                                )
                            logger.info("fast heartbeat: processed {} tasks, {} reminders", len(tasks), len(reminders))
                        else:
                            logger.warning(
                                "fast heartbeat: agent response looks like an error, NOT marking completed. response={!r}",
                                response[:120],
                            )
                            _poison_due_rows(heartbeat_retry.record_failure(due_rows, response), response)
                    finally:
                        end_temporary_persona()
                if wakeups:
                    persona_name, run_task_key = wakeup_resume(wakeups)
                    try:
                        if persona_name:
                            begin_temporary_persona(persona_name)
                        pseudo = _build_agent_wakeup_message(wakeups)
                        response, _emotion = run_agent_loop_with_tools(
                            pseudo,
                            history,
                            on_turn=None,
                            source="heartbeat",
                            task_key=run_task_key,
                        )
                        if _is_heartbeat_interrupted(response):
                            logger.info("agent wakeup: interrupted")
                        elif is_agent_success(response):
                            mark_reminders_completed([r["id"] for r in wakeups])
                            heartbeat_retry.record_success(wakeups)
                            logger.info("agent wakeup: processed {}", len(wakeups))
                        else:
                            logger.warning(
                                "agent wakeup: agent response looks like an error, NOT marking completed. response={!r}",
                                response[:120],
                            )
                            _poison_due_rows(heartbeat_retry.record_failure(wakeups, response), response)
                    finally:
                        end_temporary_persona()
            except Exception as e:
                logger.warning("fast heartbeat run failed: {}", e)
            finally:
                runtime.end()
        except Exception as e:
            logger.warning("fast heartbeat loop error: {}", e)
        stop.wait(HEARTBEAT_INTERVAL_SEC)

