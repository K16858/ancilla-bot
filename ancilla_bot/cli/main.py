"""
Ancilla-Bot CLIエントリーポイント
"""

from __future__ import annotations

import argparse
import functools
import os
import signal
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Final

import httpx
from dotenv import load_dotenv
from loguru import logger

from ancilla_bot.core.agent_loop import SUSPENDED_REPLY, is_exit_command, run_agent_loop_with_tools
from ancilla_bot.core.cancel import is_cancelled, reset_cancel, request_cancel
from ancilla_bot.core.execution import ConversationBusy, FIRST_REPLY_SEC, AgentRuntime, get_runtime
from ancilla_bot.llm import send_chat
from ancilla_bot.llm.errors import LLM_ERROR_PREFIX
from ancilla_bot.llm.context_window import resolve_max_history_chars
from ancilla_bot.llm.ollama_client import VISION_ENABLED
from ancilla_bot.memory.core import build_character_prompt
from ancilla_bot.heartbeat import retry as heartbeat_retry
from ancilla_bot.heartbeat.db import (
    ensure_open_working_memory,
    get_due_reminders,
    get_due_tasks,
    get_agent_run,
    has_due_work,
    list_agent_run_steps,
    list_agent_runs,
    manage_state as db_manage_state,
    mark_reminders_completed,
    mark_agent_tasks_completed,
    mark_user_tasks_completed,
    settle_agent_task_after_run,
    wakeup_resume,
)
from ancilla_bot.ambient.aggregator import collect_context_snapshot
from ancilla_bot.api.server import run_server
from ancilla_bot.assistant import companion_session
from ancilla_bot.api.ws_server import (
    ObservationConfig,
    is_device_connected,
    is_edge_session,
    run_ws_server,
)
from ancilla_bot.memory.compress import compress_once, should_compress
from ancilla_bot.memory.conversation_store import append_overflow, load_active_history, load_overflow, save_active_history
from ancilla_bot.memory.short_term import append_and_trim
from ancilla_bot.notifications import append_notification
from ancilla_bot.utils.logging_config import init_logging

load_dotenv()

REASONING_THOUGHT_MAX = 200
REASONING_OBSERVATION_MAX = 100
DIM = "\033[2m"
RESET = "\033[0m"

# 履歴最大文字数（未設定時は LLM の n_ctx から自動算出）。
# n_ctx 取得は LLM が無いと遅いので import 時ではなく初回使用時に行う（ancilla node 等に影響させない）
@functools.cache
def _max_history_chars() -> int:
    return resolve_max_history_chars()

HEARTBEAT_TIME_STR = os.getenv("ANCILLA_HEARTBEAT_TIME", "03:00")
HEARTBEAT_INTERVAL_SEC = 60
DEFAULT_CONVERSATION_DIR = Path(os.getenv("ANCILLA_CONVERSATION_DIR", "data/conversation"))

# メッセージ待ち行列
PENDING_MESSAGES: list[dict[str, Any]] = []

# Fast Heartbeat 用の直近日付（YYYY-MM-DD）。プロセス内でのみ保持する。
_LAST_HEARTBEAT_DATE: str | None = None

# エージェント応答がエラーとみなされるプレフィックス（ハートビート完了判定用）
_AGENT_ERROR_PREFIXES: Final[tuple[str, ...]] = (
    "内部エラー",
    "処理を完了できませんでした",
    "バックグラウンド処理中",
    "応答の解析に失敗",
    LLM_ERROR_PREFIX,
    "処理をキャンセル",
)


def _is_agent_success(response: str) -> bool:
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

# Idle Reflection: 最終ユーザー入力時刻・最終 reflection 実行時刻（epoch 秒）。
_last_user_input_time: float = time.time()
_last_proactive_dt: datetime | None = None
_user_has_interacted: bool = False
_last_idle_reflection_time: float = 0.0

# 常駐モードで管理するインメモリ会話履歴。WS/API/REPL 全経路で共有。
# None のうちは未初期化（常駐モード未起動）。
_shared_history: list[dict[str, Any]] | None = None

# Idle Reflection 設定（環境変数で上書き可）
IDLE_THRESHOLD_SEC: Final[int] = int(os.getenv("ANCILLA_IDLE_THRESHOLD_MIN", "30")) * 60
IDLE_COOLDOWN_SEC: Final[int] = int(os.getenv("ANCILLA_IDLE_COOLDOWN_MIN", "60")) * 60
IDLE_POLL_SEC: Final[int] = 60  # アイドル監視のポーリング間隔（秒）
IDLE_MAX_TOOL_TURNS: Final[int] = int(os.getenv("ANCILLA_IDLE_MAX_TOOL_TURNS", "8"))


def _reasoning_line(text: str, dim: bool) -> str:
    if dim and sys.stderr.isatty():
        return f"{DIM}{text}{RESET}"
    return text


def _print_reasoning(
    thought: str,
    action: str | None,
    action_input: dict[str, Any] | None,
    observation: str | None,
) -> None:
    dim = True
    t = (thought or "")[:REASONING_THOUGHT_MAX]
    if len(thought or "") > REASONING_THOUGHT_MAX:
        t += "..."
    if t:
        print(_reasoning_line(f"  thought: {t}", dim))
    if action is not None:
        args_str = str(action_input or {})[:80]
        if len(str(action_input or {})) > 80:
            args_str += "..."
        line = f"  action: {action} ({args_str})"
        if observation:
            obs = observation.replace("Observation: ", "", 1)[:REASONING_OBSERVATION_MAX]
            if len(observation) > REASONING_OBSERVATION_MAX + 12:
                obs += "..."
            line += f" → Observation: {obs}"
        print(_reasoning_line(line, dim))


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


def _slow_heartbeat_loop(runtime: AgentRuntime, stop: threading.Event) -> None:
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
    global _last_proactive_dt
    from ancilla_bot.personal_model import load as load_personal_model
    from ancilla_bot.proactive import can_interrupt, evaluate, note_interrupt

    rules = _load_proactive_rules()
    if not rules or not _user_has_interacted:
        return
    last_interaction = (
        datetime.fromtimestamp(_last_user_input_time)
        if _last_user_input_time > 0
        else datetime.now()
    )
    action = evaluate(snapshot, load_personal_model(), rules, last_interaction)
    if action is None or not can_interrupt(action, _last_proactive_dt):
        return
    if not runtime.try_begin("autonomous"):
        return
    note_interrupt()
    try:
        pseudo = f"[SYSTEM_EVENT:PROACTIVE:{action.trigger}] {action.content}"
        history = _shared_history if _shared_history is not None else load_active_history()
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
        _last_proactive_dt = datetime.now()
        logger.info("proactive action triggered: {}", action.trigger)
    except Exception as e:
        logger.warning("proactive run failed: {}", e)
    finally:
        runtime.end()


def _fast_heartbeat_loop(runtime: AgentRuntime, stop: threading.Event) -> None:
    """該当タスク・リマインダーがあれば擬似メッセージを ReAct に投入"""
    while not stop.is_set():
        try:
            if is_edge_session() or is_cancelled():
                stop.wait(HEARTBEAT_INTERVAL_SEC)
                continue
            now = datetime.now()
            today = now.strftime("%Y-%m-%d")
            global _LAST_HEARTBEAT_DATE
            date_changed = _LAST_HEARTBEAT_DATE is not None and today != _LAST_HEARTBEAT_DATE
            _LAST_HEARTBEAT_DATE = today

            if not date_changed and not has_due_work(at=now):
                snapshot = collect_context_snapshot(_last_user_input_time)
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
                history = _shared_history if _shared_history is not None else load_active_history()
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
                        elif _is_agent_success(response):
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
                        elif _is_agent_success(response):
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


def _load_pending_self_tasks() -> str:
    """source='self' かつ completed=0 の agent_tasks を取得してプロンプト用文字列に変換する。"""
    try:
        import json
        raw = db_manage_state(
            table="agent_tasks",
            operation="select",
            payload={"source": "self", "completed": False, "limit": 20},
        )
        tasks = json.loads(raw) if raw and raw.startswith("[") else []
        if not tasks:
            return ""
        lines = [f"  [{t['id']}] {t['content']}" for t in tasks]
        return "\n".join(lines)
    except Exception:
        return ""


def _load_idle_working_memory() -> str:
    try:
        import json
        raw = db_manage_state(
            table="idle_memory",
            operation="select",
            payload={"status": "open", "limit": 20},
        )
        items = json.loads(raw) if raw and raw.startswith("[") else []
        wakeups = get_due_reminders(kind="agent_wakeup")
        lines: list[str] = []
        for it in items:
            lines.append(f"  [{it.get('id')}][{it.get('kind')}] {it.get('subject')}: {it.get('content')}")
        for w in wakeups:
            lines.append(f"  [wakeup {w['id']}] {w['content']} @ {w['scheduled_at']}")
        return "\n".join(lines)
    except Exception:
        return ""


def _build_idle_reflection_message(idle_min: int = 0) -> str:
    """
    Idle Reflection メッセージを組み立てる。
    idle_min: ユーザーからの最終入力からの経過分数。
    """
    device_note = (
        "\nNote: An edge device (camera/mic) is currently connected."
        " If useful, you may call use_edgedevice to interact with it."
        if is_device_connected()
        else ""
    )
    idle_str = f"{idle_min} minutes" if idle_min > 0 else "a while"

    pending_tasks_str = _load_pending_self_tasks()
    idle_mem_str = _load_idle_working_memory()
    if pending_tasks_str:
        pending_block = (
            "\n\n[Your pending self-tasks (source=self, completed=0) — loaded automatically]:\n"
            + pending_tasks_str
            + "\nResume or complete these before starting new work."
        )
    else:
        pending_block = ""
    if idle_mem_str:
        pending_block += (
            "\n\n[Idle working memory (open) and due agent_wakeups]:\n"
            + idle_mem_str
        )

    return (
        f"[SYSTEM_EVENT: IDLE_REFLECTION] No user input for {idle_str}.\n\n"
        "Use this idle time proactively and freely.\n\n"
        "Style:\n"
        "  - You may act autonomously and creatively.\n"
        "  - Casual chat, small updates, and mood-based check-ins are welcome.\n"
        "  - You do not need to be overly formal or task-only.\n\n"
        "Guidance:\n"
        "1) Avoid repetitive behavior.\n"
        "  - Do not keep repeating the same topic in consecutive idle cycles.\n"
        "  - If your current idea is too similar to what you recently did, switch topics or angle.\n\n"
        "2) Preserve freedom.\n"
        "  - You can choose any useful action: research, note updates, cleanup, reminders, brainstorming, or light conversation.\n"
        "  - If there are pending tasks, you may handle them first, but side exploration is allowed.\n\n"
        "3) Keep notifications pleasant.\n"
        "  - You may notify the user casually.\n"
        "  - Avoid notifications with essentially the same content as recent ones.\n\n"
        "4) Prefer novelty when possible.\n"
        "  - If new information is weak, pivot to another interest, unfinished item, or a small improvement.\n\n"
        "Operational hints:\n"
        "  - Check your pending self-tasks and relevant state as needed.\n"
        "  - Update your task status when you make progress.\n"
        "  - If nothing meaningful is found, finish with a brief final answer."
        f"{pending_block}"
        f"{device_note}"
    )


def _idle_reflection_loop(runtime: AgentRuntime, stop: threading.Event) -> None:
    """
    アイドル時間を監視し、閾値を超えたら Idle Reflection を実行する。
    ANCILLA_IDLE_THRESHOLD_MIN（デフォルト30分）以上入力がなく、
    かつ ANCILLA_IDLE_COOLDOWN_MIN（デフォルト60分）以上前に最後の reflection が実行されていれば発動。
    """
    global _last_idle_reflection_time
    while not stop.is_set():
        stop.wait(IDLE_POLL_SEC)
        if stop.is_set():
            break
        try:
            if is_edge_session():
                continue
            now = time.time()
            idle_sec = now - _last_user_input_time
            since_last = now - _last_idle_reflection_time
            if idle_sec < IDLE_THRESHOLD_SEC:
                continue
            if since_last < IDLE_COOLDOWN_SEC:
                continue
            if not runtime.try_begin("autonomous"):
                continue
            try:
                idle_min = int(idle_sec / 60)
                msg = _build_idle_reflection_message(idle_min)
                history = _shared_history if _shared_history is not None else load_active_history()
                run_agent_loop_with_tools(
                    msg,
                    history,
                    on_turn=None,
                    max_turns=IDLE_MAX_TOOL_TURNS,
                    nag_interval=3,
                    nag_message="Check and update your agent_tasks (source=self) to track progress.",
                    source="idle_reflection",
                )
                # SYSTEM_EVENT 往復は共有履歴/overflow に残さない（要約肥大化を防ぐ）
                _last_idle_reflection_time = time.time()
                logger.info("idle reflection triggered after {} min idle", idle_min)
            except Exception as e:
                logger.warning("idle reflection failed: {}", e)
            finally:
                runtime.end()
        except Exception as e:
            logger.warning("idle reflection loop error: {}", e)


def _handle_message(
    user_input: str,
    conversation_history: list[dict[str, str]],
    agent_runtime: AgentRuntime | None,
    max_chars: int,
    on_turn: Any,
    images: list[str] | None = None,
    *,
    source: str | None = None,
    parent_run_id: str | None = None,
) -> str:
    global _last_user_input_time, _user_has_interacted
    _last_user_input_time = time.time()
    if (user_input or "").strip():
        _user_has_interacted = True
    reset_cancel()

    if not (user_input or "").strip() and not images:
        return "メッセージが空です。"

    runtime = agent_runtime or get_runtime()
    if runtime.current_kind() == "interactive":
        PENDING_MESSAGES.append(
            {"input": user_input, "images": images, "source": source or "unknown"}
        )
        raise ConversationBusy

    runtime.preempt_for_interactive()
    detach = (source or "") in ("api", "mcp")
    result_holder: list[str] = []

    def work() -> None:
        try:
            result = _process_message_core(
                user_input,
                conversation_history,
                max_chars=max_chars,
                on_turn=on_turn,
                images=images,
                source=source or "unknown",
                parent_run_id=parent_run_id,
            )
            result_holder.append(result)
            runtime.offer_first_reply(result)
            if runtime._returned_early and (result or "").strip():
                append_notification(
                    result.strip(),
                    source="system",
                    level="info",
                    detail="final",
                )
        finally:
            runtime.end()
            threading.Thread(
                target=_run_compress_with_lock,
                args=(conversation_history, max_chars, runtime),
                daemon=True,
                name="compress",
            ).start()
            threading.Thread(
                target=_run_summarize_with_lock,
                args=(runtime,),
                daemon=True,
                name="summarize",
            ).start()

    if detach:
        t = threading.Thread(target=work, daemon=True, name="interactive")
        t.start()
        text = runtime.wait_first_reply(FIRST_REPLY_SEC)
        return text or (result_holder[0] if result_holder else "")

    work()
    return result_holder[0] if result_holder else ""


def _process_message_core(
    user_input: str,
    conversation_history: list[dict[str, str]],
    *,
    max_chars: int,
    on_turn: Any,
    images: list[str] | None = None,
    source: str = "unknown",
    parent_run_id: str | None = None,
) -> str:
    """
    Lock を取得済みであることを前提に、1 メッセージ分の処理を行う。
    """
    from ancilla_bot.runtime.approval import try_handle_approval_command

    handled = try_handle_approval_command(user_input, "cli")
    if handled is not None:
        return handled
    if images and not VISION_ENABLED:
        return "画像処理は無効です。.env で OLLAMA_VISION_ENABLED=true にしてください（メインモデルが視覚対応の場合）。"
    response, _emotion = run_agent_loop_with_tools(
        user_input,
        conversation_history,
        on_turn=on_turn,
        images=images,
        source=source,
        parent_run_id=parent_run_id,
    )
    user_msg = {"role": "user", "content": user_input}
    assistant_msg = {"role": "assistant", "content": response}
    dropped = append_and_trim(
        conversation_history,
        [user_msg, assistant_msg],
        max_chars=max_chars,
    )
    if dropped:
        append_overflow(dropped)
    save_active_history(conversation_history)
    return response


def _run_compress_loop(history: list[dict[str, str]], max_chars: int) -> None:
    """会話履歴が閾値を超えていれば要約・長期記憶書き込みを繰り返す。"""
    while should_compress(history, max_chars):
        compress_once(history, max_chars)


def _run_compress_with_lock(
    history: list[dict[str, str]], max_chars: int, runtime: AgentRuntime
) -> None:
    """maintenance として圧縮する。"""
    runtime.begin("maintenance")
    try:
        _run_compress_loop(history, max_chars)
    finally:
        runtime.end()


def _run_summarize_with_lock(runtime: AgentRuntime) -> None:
    """overflow が十分たまったらバッチ要約を実行する（バックグラウンド用）。"""
    from ancilla_bot.batch.summarize import TURNS_PER_BLOCK, run_summarize

    if len(load_overflow()) < 2 * TURNS_PER_BLOCK:
        return
    runtime.begin("maintenance")
    try:
        run_summarize()
    except Exception as e:
        logger.warning("batch summarize failed: {}", e)
    finally:
        runtime.end()


def _run_repl(
    args: argparse.Namespace,
    *,
    agent_runtime: AgentRuntime | None = None,
    conversation_history: list[dict[str, str]] | None = None,
) -> None:
    level = "DEBUG" if args.verbose else os.getenv("ANCILLA_LOG_LEVEL", "INFO")
    log_file = args.log_file or os.getenv("ANCILLA_LOG_FILE") or None
    init_logging(level=level, log_file=log_file)

    print("Ancilla CLI を起動しました。終了するには 'exit', 'quit', ':q' のいずれかを入力してください。")
    history = conversation_history if conversation_history is not None else load_active_history()
    on_turn = _print_reasoning if args.show_reasoning else None

    try:
        while True:
            while PENDING_MESSAGES:
                runtime = agent_runtime or get_runtime()
                if runtime.current_kind() == "interactive":
                    break
                pending = PENDING_MESSAGES.pop(0)
                pending_input = (pending.get("input") or "").strip()
                pending_images = pending.get("images")
                if not pending_input and not pending_images:
                    continue
                try:
                    response = _handle_message(
                        pending_input,
                        history,
                        agent_runtime,
                        _max_history_chars(),
                        on_turn,
                        pending_images,
                        source=str(pending.get("source") or "queued"),
                    )
                except ConversationBusy:
                    break
                if response:
                    print(f"Ancilla (queued): {response}")

            try:
                user_input = input("Ancilla CLI > ")
            except (EOFError, KeyboardInterrupt):
                print("\n終了します。")
                break

            if is_exit_command(user_input):
                print("終了コマンドが入力されたため、REPL を終了します。")
                break

            try:
                response = _handle_message(
                    user_input,
                    history,
                    agent_runtime,
                    _max_history_chars(),
                    on_turn,
                    source="repl",
                )
            except ConversationBusy:
                continue
            if response:
                print(f"Ancilla: {response}")
    finally:
        if conversation_history is None:
            save_active_history(history)


def _run_client(args: argparse.Namespace) -> int:
    from ancilla_bot.cli.health import check_health, display_endpoint
    from ancilla_bot.cli.ux import fail

    endpoint = display_endpoint()
    url = f"{endpoint}/chat"
    instance = (os.getenv("ANCILLA_INSTANCE_NAME") or "").strip()

    print("Ancilla CLI")
    print()
    print("Connected to:")
    if instance:
        print(f"  {instance}")
    print(f"  {endpoint}")
    print()
    print("終了: exit / quit / :q")

    if not check_health():
        return fail(
            f"Could not connect to Ancilla Core at {endpoint}.",
            cause="The configured endpoint is unreachable.",
            next_cmds=["ancilla start", "ancilla setup api", "ancilla doctor"],
        )

    while True:
        try:
            user_input = input("Ancilla CLI > ")
        except (EOFError, KeyboardInterrupt):
            print("\n終了します。")
            break
        if is_exit_command(user_input):
            print("終了コマンドが入力されたため、終了します。")
            break
        try:
            resp = httpx.post(url, json={"message": user_input}, timeout=60.0)
            if resp.status_code == 409:
                continue
            resp.raise_for_status()
            data = resp.json()
            text = (data.get("response") or "").strip()
            if text:
                print(f"Ancilla: {text}")
        except httpx.ConnectError:
            return fail(
                f"Could not connect to Ancilla Core at {endpoint}.",
                cause="Connection lost while chatting.",
                next_cmds=["ancilla start", "ancilla status", "ancilla doctor"],
            )
        except Exception as e:
            print(f"Ancilla: エラー {e}")
    return 0


def run_client_repl(args: argparse.Namespace) -> int:
    return _run_client(args)


def run_core_worker(args: argparse.Namespace) -> int:
    """バックグラウンド worker: REPL 無し Core。"""
    level = "DEBUG" if getattr(args, "verbose", False) else "INFO"
    log_file = getattr(args, "log_file", None) or os.getenv("ANCILLA_LOG_FILE")
    init_logging(level=level, log_file=log_file)
    args.no_repl = True
    _run_resident(args)
    return 0


def run_core_foreground(args: argparse.Namespace) -> int:
    """フォアグラウンドで Core を占有。"""
    level = "DEBUG" if getattr(args, "verbose", False) else "INFO"
    log_file = getattr(args, "log_file", None) or os.getenv("ANCILLA_LOG_FILE")
    init_logging(level=level, log_file=log_file)
    args.no_repl = True
    _run_resident(args)
    return 0


def _run_batch_summarize() -> None:
    from ancilla_bot.batch.summarize import run_summarize

    run_summarize()


def _clip(text: object, limit: int = 80) -> str:
    s = str(text or "").replace("\n", " ")
    return s if len(s) <= limit else s[: limit - 3] + "..."


def _run_runs(args: argparse.Namespace) -> None:
    rows = list_agent_runs(limit=args.limit)
    if not rows:
        print("agent_runs: no rows")
        return
    for row in rows:
        print(
            f"{row['id']}  {row['status']}  {row['source']}  "
            f"{row['created_at']}  {_clip(row['user_input'])}"
        )


def _run_trace(args: argparse.Namespace) -> None:
    run = get_agent_run(args.run_id)
    if run is None:
        print(f"agent_run not found: {args.run_id}")
        return
    print(
        f"{run['id']}  {run['status']}  {run['source']}  "
        f"{run['created_at']} -> {run.get('completed_at') or '-'}"
    )
    if run.get("last_error"):
        print(f"error: {run['last_error']}")
    print(f"input: {_clip(run['user_input'], 160)}")
    for step in list_agent_run_steps(args.run_id):
        action = step.get("action") or "-"
        detail = step.get("error") or step.get("observation") or ""
        print(
            f"[{step['turn_index']}] {step['status']}  {action}  "
            f"{_clip(detail, 120)}"
        )


def _build_resume_prompt(run: dict[str, Any], steps: list[dict[str, Any]]) -> str:
    lines = [
        "[RESUME_AGENT_RUN]",
        f"Original run id: {run['id']}",
        f"Original status: {run['status']}",
        f"Original source: {run['source']}",
        "",
        "Original user input:",
        str(run["user_input"]),
        "",
        "Recorded steps:",
    ]
    for step in steps:
        detail = step.get("error") or step.get("observation") or ""
        action = step.get("action") or "-"
        lines.append(
            f"- turn={step['turn_index']} status={step['status']} "
            f"action={action} detail={_clip(detail, 300)}"
        )
    lines.extend(
        [
            "",
            "Continue this run from the recorded state. Use tools if needed.",
        ]
    )
    return "\n".join(lines)


def _run_resume(args: argparse.Namespace) -> None:
    run = get_agent_run(args.run_id)
    if run is None:
        print(f"agent_run not found: {args.run_id}")
        return
    history = load_active_history()
    response = _process_message_core(
        _build_resume_prompt(run, list_agent_run_steps(args.run_id)),
        history,
        max_chars=_max_history_chars(),
        on_turn=None,
        source="resume",
        parent_run_id=args.run_id,
    )
    print(response)


def _run_mcp_stdio(args: argparse.Namespace) -> None:
    level = "DEBUG" if args.verbose else os.getenv("ANCILLA_LOG_LEVEL", "INFO")
    log_file = args.log_file or os.getenv("ANCILLA_LOG_FILE") or None
    init_logging(level=level, log_file=log_file)
    from ancilla_bot.mcp.server import run_stdio

    run_stdio()


def _run_resident(args: argparse.Namespace) -> None:
    global _shared_history
    runtime = get_runtime()
    stop = threading.Event()
    conversation_history = load_active_history()
    _shared_history = conversation_history  # 全スレッドで共有
    from ancilla_bot.memory.store import maybe_import_user_md

    maybe_import_user_md()
    from ancilla_bot.cli.health import api_bind_host, api_bind_port, check_bind_hosts
    from ancilla_bot.cli.preflight import run_preflight
    from ancilla_bot.cli.process import reclaim_listen_port, write_pid

    if not reclaim_listen_port(api_bind_port()):
        logger.error("API port {} is in use by another process", api_bind_port())
        raise SystemExit(1)
    preflight_error = run_preflight()
    if preflight_error:
        logger.error("preflight failed: {}", preflight_error)

    def _resume_suspended(run_id: str) -> None:
        run = get_agent_run(run_id)
        if run is None:
            return
        history = _shared_history if _shared_history is not None else load_active_history()
        runtime.begin("autonomous")
        try:
            prompt = _build_resume_prompt(run, list_agent_run_steps(run_id))
            run_agent_loop_with_tools(
                prompt,
                history,
                on_turn=None,
                source=str(run.get("source") or "resume"),
                parent_run_id=run_id,
            )
        except Exception as e:
            logger.warning("resume failed run_id={}: {}", run_id, e)
        finally:
            runtime.end()

    runtime.set_resume_handler(_resume_suspended)
    from ancilla_bot.homelab.channel import node_bind, run_node_server

    api_host = api_bind_host()
    api_port = api_bind_port()
    node_host, node_port, node_ssl = node_bind()
    bind_hosts = {  # API は /api/v1 のトークン認証があるのでガード対象外
        "MCP_HTTP": os.getenv("ANCILLA_MCP_HTTP_HOST", "127.0.0.1"),
        "WS": os.getenv("ANCILLA_WS_HOST", "127.0.0.1"),
    }
    if node_ssl is None:  # TLS なしの平文 ws はループバック外なら ANCILLA_INSECURE_BIND=1 が必要
        bind_hosts["NODE"] = node_host
    check_bind_hosts(bind_hosts)
    if api_host.strip().strip("[]").lower() not in ("localhost", "127.0.0.1", "::1"):
        logger.info("API をループバック外 ({}) で待ち受けます。/api/v1 と非ループバックからの操作にはトークンが必要です", api_host)
    write_pid("core", os.getpid())

    def chat_handler(msg: str, imgs: list[str] | None = None) -> str:
        return _handle_message(
            msg,
            conversation_history,
            runtime,
            _max_history_chars(),
            None,
            images=imgs,
            source="api",
        )

    def companion_handler(
        msg: str,
        *,
        session_id: str = "default",
        reset_pending: bool = False,
    ) -> dict[str, Any]:
        return companion_session.handle_companion_message(
            msg,
            session_id=session_id,
            reset_pending=reset_pending,
            agent_runtime=runtime,
        )

    api_thread = threading.Thread(
        target=lambda: run_server(
            api_host,
            api_port,
            chat_handler,
            cancel_handler=request_cancel,
            companion_handler=companion_handler,
            companion_end_handler=companion_session.end_session,
        ),
        daemon=True,
        name="api",
    )
    api_thread.start()
    from ancilla_bot.homelab import channel as node_channel
    from ancilla_bot.homelab import status as homelab_status

    from ancilla_bot.homelab import events as homelab_events
    from ancilla_bot.homelab import incidents as homelab_incidents

    node_channel.set_telemetry_handler(homelab_status.on_telemetry)
    homelab_events.subscribe(homelab_incidents.handle)
    from ancilla_bot.homelab import diagnose as homelab_diagnose

    homelab_incidents.subscribe_created(homelab_diagnose.enqueue)
    homelab_diagnose.start_worker()
    from ancilla_bot.homelab import autoheal as homelab_autoheal

    homelab_incidents.subscribe_created(homelab_autoheal.enqueue)
    homelab_autoheal.start_worker()
    threading.Thread(target=homelab_status.run_health_loop, daemon=True, name="homelab-health").start()
    from ancilla_bot.assistant import timers as assistant_timers

    assistant_timers.start_timer_watcher()
    logger.info("API http://{}:{}/chat", api_host, api_port)

    from ancilla_bot.mcp.manager import get_manager

    get_manager().start()

    mcp_http_host = os.getenv("ANCILLA_MCP_HTTP_HOST", "127.0.0.1")
    mcp_http_port = int(os.getenv("ANCILLA_MCP_HTTP_PORT", "8767"))
    from ancilla_bot.mcp.server import run_http

    mcp_http_thread = threading.Thread(
        target=run_http,
        kwargs={"host": mcp_http_host, "port": mcp_http_port},
        daemon=True,
        name="mcp-http",
    )
    mcp_http_thread.start()

    ws_host = os.getenv("ANCILLA_WS_HOST", "127.0.0.1")
    ws_port = int(os.getenv("ANCILLA_WS_PORT", "8766"))

    def run_react_ws(text: str, history: list | None = None) -> tuple[str, str | None]:
        """
        WS 用: (answer, emotion) を返す
        """
        global _last_user_input_time
        _last_user_input_time = time.time()

        conv_history: list[dict[str, str]] = history if history is not None else []
        runtime.preempt_for_interactive()
        try:
            answer, emotion = run_agent_loop_with_tools(
                text,
                conv_history,
                on_turn=None,
                images=None,
                source="ws",
            )
            user_msg: dict[str, str] = {"role": "user", "content": text}
            assistant_msg: dict[str, str] = {"role": "assistant", "content": answer}
            if history is not None:
                history.append(user_msg)
                history.append(assistant_msg)
            # WS 会話を main 履歴にも追記してディスクに保存（idle/heartbeat 参照用）
            dropped = append_and_trim(
                conversation_history, [user_msg, assistant_msg], max_chars=_max_history_chars()
            )
            if dropped:
                append_overflow(dropped)
            save_active_history(conversation_history)
            _run_compress_loop(conversation_history, _max_history_chars())
            return answer, emotion
        finally:
            runtime.end()

    def _run_observe_ws(image_b64: str, history: list[dict[str, str]] | None = None) -> str | None:
        """エージェント自律観察: 画像を見て短いコメントを生成する（ReAct なし）。"""
        if not runtime.try_begin("maintenance"):
            return None
        try:
            system_prompt = build_character_prompt()
            recent = (history or [])[-6:]  # 直近6件までをコンテキストとして挿入
            msgs: list[dict] = [{"role": "system", "content": system_prompt}]
            msgs.extend(recent)
            msgs.append({"role": "user", "content": "今の状況を見て、自然に一言どうぞ。"})
            result = send_chat(msgs, images=[image_b64])
            return (result or "").strip() or None
        except Exception as exc:
            logger.warning("observe ws error: {}", exc)
            return None
        finally:
            runtime.end()

    obs_cfg = ObservationConfig(
        enabled=os.getenv("ANCILLA_OBS_ENABLED", "true").strip().lower() in ("1", "true", "yes"),
        poll_interval_sec=float(os.getenv("ANCILLA_OBS_POLL_SEC", "10")),
        min_comment_interval_sec=float(os.getenv("ANCILLA_OBS_MIN_INTERVAL_SEC", "45")),
        max_comment_interval_sec=float(os.getenv("ANCILLA_OBS_MAX_INTERVAL_SEC", "180")),
    )

    ws_thread = threading.Thread(
        target=run_ws_server,
        args=(ws_host, ws_port),
        kwargs={
            "run_react": run_react_ws,
            "run_observe": _run_observe_ws if VISION_ENABLED else None,
            "observe_cfg": obs_cfg,
        },
        daemon=True,
        name="ws",
    )
    ws_thread.start()
    logger.info("WebSocket ws://{}:{}", ws_host, ws_port)

    threading.Thread(
        target=run_node_server, args=(node_host, node_port, node_ssl), daemon=True, name="node"
    ).start()

    slow_thread = threading.Thread(
        target=_slow_heartbeat_loop,
        args=(runtime, stop),
        daemon=True,
        name="slow_heartbeat",
    )
    fast_thread = threading.Thread(
        target=_fast_heartbeat_loop,
        args=(runtime, stop),
        daemon=True,
        name="fast_heartbeat",
    )
    idle_thread = threading.Thread(
        target=_idle_reflection_loop,
        args=(runtime, stop),
        daemon=True,
        name="idle_reflection",
    )
    if preflight_error is None:
        slow_thread.start()
        fast_thread.start()
        idle_thread.start()
        logger.info(
            "idle reflection: threshold={}min cooldown={}min",
            IDLE_THRESHOLD_SEC // 60,
            IDLE_COOLDOWN_SEC // 60,
        )
    else:
        logger.error("heartbeat and idle disabled: {}", preflight_error)
    previous_sigterm = signal.getsignal(signal.SIGTERM)

    def _request_resident_stop(signum: int, frame: Any) -> None:
        _ = signum, frame
        stop.set()
        request_cancel()

    signal.signal(signal.SIGTERM, _request_resident_stop)
    try:
        if args.no_repl:
            logger.info("resident mode started without REPL")
            while not stop.wait(1):
                pass
        else:
            _run_repl(args, agent_runtime=runtime, conversation_history=conversation_history)
    finally:
        signal.signal(signal.SIGTERM, previous_sigterm)
        save_active_history(conversation_history)
        stop.set()
        request_cancel()
        from ancilla_bot.mcp.manager import get_manager

        get_manager().shutdown()
        if preflight_error is None:
            slow_thread.join(timeout=3)
            fast_thread.join(timeout=3)
            idle_thread.join(timeout=3)
        from ancilla_bot.cli import process as cli_process

        if cli_process.read_pid("core") == os.getpid():
            cli_process.clear_pid("core")


def main() -> int:
    root = (os.getenv("ANCILLA_ROOT") or "").strip()
    if root:
        try:
            os.chdir(root)
        except OSError:
            pass
    from ancilla_bot.cli.paths import ensure_workspace

    ensure_workspace()

    parser = argparse.ArgumentParser(description="Ancilla-Bot CLI")
    parser.add_argument("-v", "--verbose", action="store_true", help="DEBUG レベルでログを出力")
    parser.add_argument("--log-file", metavar="PATH", help="ログをファイルにも出力（例: data/logs/ancilla.log）")
    parser.add_argument("-r", "--show-reasoning", action="store_true", help="thought とツール呼び出しを薄く表示")
    parser.add_argument("--version", action="store_true", help="バージョンを表示")
    subparsers = parser.add_subparsers(dest="command", help="サブコマンド")

    start_parser = subparsers.add_parser("start", help="マネージドプロセスをバックグラウンド起動（既定: core）")
    start_parser.add_argument(
        "targets",
        nargs="*",
        help="core / discord / slack / all",
    )
    start_parser.add_argument(
        "--foreground",
        action="store_true",
        help="Core をフォアグラウンドで占有（Docker / 開発用）",
    )
    start_parser.add_argument(
        "--cli",
        action="store_true",
        help="Core を確保してから CLI クライアントを起動",
    )

    install_parser = subparsers.add_parser("install", help="コンポーネント初期化")
    install_parser.add_argument("component", choices=["core", "client", "node"])
    install_parser.add_argument("--core", help="node: Core の Node 用 URL（例: wss://core.home.arpa:8768）")
    install_parser.add_argument("--host-id", help="node: homelab.yaml の Host ID")
    install_parser.add_argument("--token", help="node: ancilla homelab node-token で発行したトークン")
    install_parser.add_argument("--allow-restart", help="node: Node が再起動を許す unit/コンテナ名（カンマ区切り）")
    install_parser.add_argument("--allow-logs", help="node: Node がログ取得を許す unit/コンテナ名（カンマ区切り）")
    install_parser.add_argument("--host", help="client: Core ホスト")
    install_parser.add_argument("--port", type=int, help="client: Core ポート")

    setup_parser = subparsers.add_parser("setup", help="設定を対話的に変更")
    setup_parser.add_argument(
        "topic",
        nargs="?",
        default="",
        help="provider / embeddings / search / keys / notify / api / show / set / edit（省略時はメニュー）",
    )
    setup_parser.add_argument(
        "args",
        nargs="*",
        default=[],
        help="setup set 用の KEY=VALUE",
    )
    setup_parser.add_argument(
        "--all",
        action="store_true",
        help="setup show で .env.example の全キーを表示",
    )

    subparsers.add_parser("node", help="Node（HomeLab の状態を Core に送る）をフォアグラウンドで実行")
    subparsers.add_parser("doctor", help="環境診断")
    update_parser = subparsers.add_parser("update", help="ソースと依存を更新")
    update_parser.add_argument("--check", action="store_true", help="更新の有無だけ確認")
    subparsers.add_parser("version", help="バージョン表示")

    stop_parser = subparsers.add_parser("stop", help="マネージドプロセスを停止")
    stop_parser.add_argument("targets", nargs="*", help="core / discord / slack / all")

    restart_parser = subparsers.add_parser("restart", help="マネージドプロセスを再起動")
    restart_parser.add_argument("targets", nargs="*", help="core / discord / slack / all")

    subparsers.add_parser("status", help="マネージドプロセスの状態")

    logs_parser = subparsers.add_parser("logs", help="マネージドプロセスのログ")
    logs_parser.add_argument("target", nargs="?", default="core", help="core / discord / slack")
    logs_parser.add_argument("-f", "--follow", action="store_true", help="追従表示")

    worker_parser = subparsers.add_parser("_worker", help=argparse.SUPPRESS)
    worker_parser.add_argument("worker_name", choices=["core", "discord", "slack"])

    subparsers.add_parser("run", help="常駐モード（REPL + API + Heartbeat）。終了は exit 等。")
    subparsers.add_parser("mcp", help="MCP Server（stdio）。Cursor 等から子プロセスとして起動する。")
    subparsers.add_parser("client", help="API に接続する REPL クライアント。先に ancilla run を起動すること。")
    subparsers.add_parser("discord", help="Discord Bot。先に ancilla run を起動し、DISCORD_BOT_TOKEN を設定すること。")
    subparsers.add_parser("slack", help="Slack Bot（Socket Mode）。先に ancilla run を起動し、SLACK_BOT_TOKEN と SLACK_APP_TOKEN を設定すること。")
    plugin_parser = subparsers.add_parser("plugin", help="同梱プラグイン（stdio MCP サーバー）を起動")
    plugin_parser.add_argument("name", choices=["prometheus", "wazuh"])
    runs_parser = subparsers.add_parser("runs", help="agent_runs を一覧表示")
    runs_parser.add_argument("--limit", type=int, default=20)
    trace_parser = subparsers.add_parser("trace", help="agent_run のステップを表示")
    trace_parser.add_argument("run_id")
    resume_parser = subparsers.add_parser("resume", help="agent_run を再開")
    resume_parser.add_argument("run_id")
    approve_parser = subparsers.add_parser("approve", help="承認待ちの tool call を実行して同一 run を続行")
    approve_parser.add_argument("run_id")
    reject_parser = subparsers.add_parser("reject", help="承認待ちの tool call を拒否して run を終了")
    reject_parser.add_argument("run_id")

    batch_parser = subparsers.add_parser("batch", help="バッチ処理")
    batch_sub = batch_parser.add_subparsers(dest="batch_command", required=True)
    batch_sub.add_parser("summarize", help="会話を結合し summaries に出力")

    persona_parser = subparsers.add_parser("persona", help="実行 Persona を一覧・表示・切替")
    persona_sub = persona_parser.add_subparsers(dest="persona_command")
    persona_sub.add_parser("list", help="Persona 一覧（活性に *）")
    show_p = persona_sub.add_parser("show", help="Persona 詳細")
    show_p.add_argument("name", nargs="?", default="", help="省略時は活性 Persona")
    use_p = persona_sub.add_parser("use", help="活性 Persona を切替")
    use_p.add_argument("name", help="Persona 名")

    homelab_parser = subparsers.add_parser("homelab", help="HomeLab Inventory の照会・検証")
    homelab_sub = homelab_parser.add_subparsers(dest="homelab_command", required=True)
    homelab_sub.add_parser("hosts", help="Host 一覧")
    hs_p = homelab_sub.add_parser("services", help="Service 一覧")
    hs_p.add_argument("--host", default="", help="Host ID で絞り込み")
    hi_p = homelab_sub.add_parser("inspect", help="Host / Service の詳細と影響範囲")
    hi_p.add_argument("id", help="Host ID または Service ID")
    homelab_sub.add_parser("check", help="homelab.yaml の検証のみ")
    nt_p = homelab_sub.add_parser("node-token", help="Node 用トークンを発行（1 回だけ表示）")
    nt_p.add_argument("host", help="Host ID（node: true のもの）")
    nr_p = homelab_sub.add_parser("node-revoke", help="Node のトークンを失効（接続中なら切断）")
    nr_p.add_argument("host", help="Host ID")
    homelab_sub.add_parser("nodes", help="登録済み Node と接続状態")
    st_p = homelab_sub.add_parser("status", help="Host / Service の観測状態")
    st_p.add_argument("id", nargs="?", default="", help="Host ID または Service ID（省略で全体）")
    ev_p = homelab_sub.add_parser("events", help="確定した状態変化 Event")
    ev_p.add_argument("--subject", default="", help="Host ID または Service ID")
    in_p = homelab_sub.add_parser("incidents", help="Incident 一覧（既定は未解決）")
    in_p.add_argument("--all", action="store_true", help="解決済みも含める")
    homelab_sub.add_parser("diagnose", help="Incident を再診断する（同期実行）").add_argument("id", help="例: INC-000001")
    homelab_sub.add_parser("autoheal", help="自動再起動の停止スイッチ").add_argument(
        "switch", choices=["on", "off", "status"], help="off で auto 宣言のサービスも含め、すべての自動再起動を止める")
    for name, h in (("incident", "Incident の詳細"), ("ack", "Incident を確認済みにする"),
                    ("resolve", "Incident を手動で解決する")):
        homelab_sub.add_parser(name, help=h).add_argument("id", help="例: INC-000001")

    api_parser = subparsers.add_parser("api", help="クライアント API（WebUI / Companion）のトークン管理")
    api_tok = api_parser.add_subparsers(dest="api_command", required=True).add_parser("token", help="トークン操作")
    api_tok_sub = api_tok.add_subparsers(dest="token_command", required=True)
    atc = api_tok_sub.add_parser("create", help="トークンを発行（1 回だけ表示。同名は再発行=ローテーション）")
    atc.add_argument("name")
    atc.add_argument("--role", choices=("read", "operate"), required=True)
    api_tok_sub.add_parser("revoke", help="トークンを失効").add_argument("name")
    api_tok_sub.add_parser("list", help="トークン一覧")

    timer_parser = subparsers.add_parser("timer", help="カウントダウンタイマーの操作")
    timer_sub = timer_parser.add_subparsers(dest="timer_command", required=True)
    tl_p = timer_sub.add_parser("list", help="タイマー一覧")
    tl_p.add_argument("--all", action="store_true", help="停止・取消済みも含める")
    ts_p = timer_sub.add_parser("set", help="タイマーを設定")
    ts_p.add_argument("duration_sec", type=int, help="秒数")
    ts_p.add_argument("--label", default="", help="ラベル")
    tst_p = timer_sub.add_parser("stop", help="鳴動中タイマーを停止")
    tst_p.add_argument("id", nargs="?", default="", help="タイマーID（省略で鳴動中すべて）")
    tc_p = timer_sub.add_parser("cancel", help="タイマーを取り消す")
    tc_p.add_argument("id", help="例: TMR-0001")

    skill_parser = subparsers.add_parser("skill", help="workspace Skill の昇格・ロールバック")
    skill_sub = skill_parser.add_subparsers(dest="skill_command", required=True)
    promote_p = skill_sub.add_parser("promote", help="trial Skill を active に昇格")
    promote_p.add_argument("name", help="Skill 名")
    rollback_p = skill_sub.add_parser("rollback", help="直前の昇格を戻して trial にする")
    rollback_p.add_argument("name", help="Skill 名")

    subparsers.choices["run"].add_argument(
        "--no-repl",
        action="store_true",
        help="REPLなしでAPI・Heartbeat・WebSocketだけを常駐させる",
    )

    args = parser.parse_args()

    if getattr(args, "version", False):
        from ancilla_bot.cli.commands import update as update_cmd

        return update_cmd.cmd_version()

    from ancilla_bot.cli.commands import lifecycle

    if args.command == "start":
        return lifecycle.cmd_start(args)
    if args.command == "stop":
        return lifecycle.cmd_stop(args)
    if args.command == "restart":
        return lifecycle.cmd_restart(args)
    if args.command == "status":
        return lifecycle.cmd_status(args)
    if args.command == "logs":
        return lifecycle.cmd_logs(args)
    if args.command == "_worker":
        return lifecycle.cmd_worker(args)
    if args.command == "node":
        from ancilla_bot.node.daemon import run_from_env

        return run_from_env()
    if args.command == "install":
        from ancilla_bot.cli.commands import install as install_cmd

        return install_cmd.cmd_install(args)
    if args.command == "setup":
        from ancilla_bot.cli.commands import setup as setup_cmd

        return setup_cmd.cmd_setup(args)
    if args.command == "doctor":
        from ancilla_bot.cli.commands import doctor as doctor_cmd

        return doctor_cmd.cmd_doctor(args)
    if args.command == "update":
        from ancilla_bot.cli.commands import update as update_cmd

        return update_cmd.cmd_update(args)
    if args.command == "persona":
        from ancilla_bot.cli.commands import persona as persona_cmd

        if not getattr(args, "persona_command", None):
            args.persona_command = "list"
        return persona_cmd.cmd_persona(args)
    if args.command == "homelab":
        from ancilla_bot.cli.commands.homelab import cmd_homelab

        return cmd_homelab(args)
    if args.command == "api":
        from ancilla_bot.cli.commands.api import cmd_api

        return cmd_api(args)
    if args.command == "timer":
        from ancilla_bot.cli.commands.timer import cmd_timer

        return cmd_timer(args)
    if args.command == "skill":
        from ancilla_bot.skills.evolution import promote_skill, rollback_skill

        if args.skill_command == "promote":
            print(promote_skill(args.name))
            return 0
        if args.skill_command == "rollback":
            print(rollback_skill(args.name))
            return 0
        return 1
    if args.command == "version":
        from ancilla_bot.cli.commands import update as update_cmd

        return update_cmd.cmd_version()
    if args.command == "run":
        print(
            "Warning: 'ancilla run' is deprecated.",
            file=sys.stderr,
        )
        if getattr(args, "no_repl", False):
            print("Use: ancilla start --foreground", file=sys.stderr)
            from ancilla_bot.cli.commands import lifecycle

            fg = argparse.Namespace(
                targets=["core"],
                foreground=True,
                cli=False,
                verbose=getattr(args, "verbose", False),
                log_file=getattr(args, "log_file", None),
                show_reasoning=getattr(args, "show_reasoning", False),
            )
            return lifecycle.cmd_start(fg)
        print("Use: ancilla start --cli", file=sys.stderr)
        from ancilla_bot.cli.commands import lifecycle

        cli_args = argparse.Namespace(
            targets=["core"],
            foreground=False,
            cli=True,
            verbose=getattr(args, "verbose", False),
            log_file=getattr(args, "log_file", None),
            show_reasoning=getattr(args, "show_reasoning", False),
        )
        return lifecycle.cmd_start(cli_args)
    if args.command == "mcp":
        _run_mcp_stdio(args)
        return 0
    if args.command == "plugin":
        import importlib

        importlib.import_module(f"ancilla_bot.plugins.{args.name}").run_stdio()
        return 0
    if args.command == "client":
        print(
            "Warning: 'ancilla client' is deprecated. Use: ancilla",
            file=sys.stderr,
        )
        return _run_client(args)
    if args.command == "discord":
        print(
            "Warning: 'ancilla discord' is deprecated. Use: ancilla start discord",
            file=sys.stderr,
        )
        from ancilla_bot.cli.commands import lifecycle

        return lifecycle.cmd_start(
            argparse.Namespace(targets=["discord"], foreground=False, cli=False)
        )
    if args.command == "slack":
        print(
            "Warning: 'ancilla slack' is deprecated. Use: ancilla start slack",
            file=sys.stderr,
        )
        from ancilla_bot.cli.commands import lifecycle

        return lifecycle.cmd_start(
            argparse.Namespace(targets=["slack"], foreground=False, cli=False)
        )
    if args.command == "runs":
        _run_runs(args)
        return 0
    if args.command == "trace":
        _run_trace(args)
        return 0
    if args.command == "resume":
        _run_resume(args)
        return 0
    if args.command == "approve":
        from ancilla_bot.runtime.approval import approve_run

        print(approve_run(args.run_id))
        return 0
    if args.command == "reject":
        from ancilla_bot.runtime.approval import reject_run

        print(reject_run(args.run_id))
        return 0
    if args.command == "batch":
        if args.batch_command == "summarize":
            _run_batch_summarize()
        return 0

    # 引数なし: Client（Core とはライフサイクル分離）
    return _run_client(args)


if __name__ == "__main__":
    raise SystemExit(main())

