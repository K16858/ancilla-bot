"""アイドル時の自律内省（Idle Reflection）。"""

from __future__ import annotations

import os
import threading
import time
from typing import Final

from loguru import logger

from ancilla_bot.api.ws_server import is_device_connected, is_edge_session
from ancilla_bot.core.agent_loop import run_agent_loop_with_tools
from ancilla_bot.core.execution import AgentRuntime
from ancilla_bot.core.state import STATE
from ancilla_bot.heartbeat.db import get_due_reminders, manage_state as db_manage_state
from ancilla_bot.memory.conversation_store import load_active_history

# Idle Reflection 設定（環境変数で上書き可）
IDLE_THRESHOLD_SEC: Final[int] = int(os.getenv("ANCILLA_IDLE_THRESHOLD_MIN", "30")) * 60
IDLE_COOLDOWN_SEC: Final[int] = int(os.getenv("ANCILLA_IDLE_COOLDOWN_MIN", "60")) * 60
IDLE_POLL_SEC: Final[int] = 60  # アイドル監視のポーリング間隔（秒）
IDLE_MAX_TOOL_TURNS: Final[int] = int(os.getenv("ANCILLA_IDLE_MAX_TOOL_TURNS", "8"))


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


def idle_reflection_loop(runtime: AgentRuntime, stop: threading.Event) -> None:
    """
    アイドル時間を監視し、閾値を超えたら Idle Reflection を実行する。
    ANCILLA_IDLE_THRESHOLD_MIN（デフォルト30分）以上入力がなく、
    かつ ANCILLA_IDLE_COOLDOWN_MIN（デフォルト60分）以上前に最後の reflection が実行されていれば発動。
    """
    while not stop.is_set():
        stop.wait(IDLE_POLL_SEC)
        if stop.is_set():
            break
        try:
            if is_edge_session():
                continue
            now = time.time()
            idle_sec = now - STATE.last_user_input_time
            since_last = now - STATE.last_idle_reflection_time
            if idle_sec < IDLE_THRESHOLD_SEC:
                continue
            if since_last < IDLE_COOLDOWN_SEC:
                continue
            if not runtime.try_begin("autonomous"):
                continue
            try:
                idle_min = int(idle_sec / 60)
                msg = _build_idle_reflection_message(idle_min)
                history = STATE.shared_history if STATE.shared_history is not None else load_active_history()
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
                STATE.last_idle_reflection_time = time.time()
                logger.info("idle reflection triggered after {} min idle", idle_min)
            except Exception as e:
                logger.warning("idle reflection failed: {}", e)
            finally:
                runtime.end()
        except Exception as e:
            logger.warning("idle reflection loop error: {}", e)
