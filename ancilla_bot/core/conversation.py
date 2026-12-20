"""会話の入口。どのチャネルのメッセージも handle_chat を通る。"""

from __future__ import annotations

import functools
import threading
import time
from typing import Any

from ancilla_bot.core.agent_loop import run_agent_loop_with_tools
from ancilla_bot.core.execution import ConversationBusy, FIRST_REPLY_SEC, AgentRuntime, get_runtime
from ancilla_bot.core.state import STATE
from ancilla_bot.llm.context_window import resolve_max_history_chars
from ancilla_bot.llm.ollama_client import VISION_ENABLED
from ancilla_bot.memory.compress import compress_once, should_compress
from ancilla_bot.memory.conversation_store import append_overflow, load_active_history, save_active_history
from ancilla_bot.memory.short_term import append_and_trim
from ancilla_bot.notifications import append_notification

TEXT_CHANNELS = ("api", "cli", "discord", "slack", "webui")


# 履歴最大文字数（未設定時は LLM の n_ctx から自動算出）。
# n_ctx 取得は LLM が無いと遅いので import 時ではなく初回使用時に行う（ancilla node 等に影響させない）
@functools.cache
def _max_history_chars() -> int:
    return resolve_max_history_chars()


def handle_chat(
    message: str,
    *,
    channel: str = "api",
    images: list[str] | None = None,
    runtime: AgentRuntime | None = None,
    on_turn: Any = None,
    parent_run_id: str | None = None,
) -> str:
    if channel not in TEXT_CHANNELS:
        raise ValueError(f"unknown channel: {channel!r}")
    history = STATE.shared_history
    if history is None:
        history = STATE.shared_history = load_active_history()
    max_chars = _max_history_chars()

    STATE.last_user_input_time = time.time()
    if (message or "").strip():
        STATE.user_has_interacted = True

    if not (message or "").strip() and not images:
        return "メッセージが空です。"

    runtime = runtime or get_runtime()
    if runtime.current_kind() == "interactive":
        raise ConversationBusy

    runtime.preempt_for_interactive()
    result_holder: list[str] = []

    def work() -> None:
        try:
            result = _process(
                message,
                history,
                max_chars=max_chars,
                on_turn=on_turn,
                images=images,
                source=channel,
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
                args=(history, max_chars, runtime),
                daemon=True,
                name="compress",
            ).start()

    t = threading.Thread(target=work, daemon=True, name="interactive")
    t.start()
    text = runtime.wait_first_reply(FIRST_REPLY_SEC)
    return text or (result_holder[0] if result_holder else "")


def _process(
    user_input: str,
    conversation_history: list[dict[str, str]],
    *,
    max_chars: int,
    on_turn: Any,
    images: list[str] | None,
    source: str,
    parent_run_id: str | None,
) -> str:
    """Lock を取得済みであることを前提に、1 メッセージ分の処理を行う。"""
    from ancilla_bot.runtime.approval import try_handle_approval_command

    handled = try_handle_approval_command(user_input, source)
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
    """会話履歴が閾値を超えていれば古い部分を要約に置き換えることを繰り返す。"""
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
