"""常駐 Core サービス（API/WS/MCP とハートビート・アイドルの起動）。"""

from __future__ import annotations

import argparse
import functools
import os
import signal
import threading
import time
from typing import Any

from loguru import logger

from ancilla_bot.api.server import run_server
from ancilla_bot.api.ws_server import ObservationConfig, run_ws_server
from ancilla_bot.assistant import companion_session
from ancilla_bot.autonomy.heartbeat import fast_heartbeat_loop, slow_heartbeat_loop
from ancilla_bot.autonomy.idle import IDLE_COOLDOWN_SEC, IDLE_THRESHOLD_SEC, idle_reflection_loop
from ancilla_bot.autonomy.routine_runner import routine_loop
from ancilla_bot.core.agent_loop import run_agent_loop_with_tools
from ancilla_bot.core.cancel import request_cancel, reset_cancel
from ancilla_bot.core.execution import ConversationBusy, FIRST_REPLY_SEC, AgentRuntime, get_runtime
from ancilla_bot.core.state import STATE
from ancilla_bot.heartbeat.db import get_agent_run, list_agent_run_steps
from ancilla_bot.llm import send_chat
from ancilla_bot.llm.context_window import resolve_max_history_chars
from ancilla_bot.llm.ollama_client import VISION_ENABLED
from ancilla_bot.memory.compress import compress_once, should_compress
from ancilla_bot.memory.conversation_store import append_overflow, load_active_history, load_overflow, save_active_history
from ancilla_bot.memory.core import build_character_prompt
from ancilla_bot.memory.short_term import append_and_trim
from ancilla_bot.notifications import append_notification

# 履歴最大文字数（未設定時は LLM の n_ctx から自動算出）。
# n_ctx 取得は LLM が無いと遅いので import 時ではなく初回使用時に行う（ancilla node 等に影響させない）
@functools.cache
def _max_history_chars() -> int:
    return resolve_max_history_chars()


# メッセージ待ち行列
PENDING_MESSAGES: list[dict[str, Any]] = []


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
    STATE.last_user_input_time = time.time()
    if (user_input or "").strip():
        STATE.user_has_interacted = True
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


def _clip(text: object, limit: int = 80) -> str:
    s = str(text or "").replace("\n", " ")
    return s if len(s) <= limit else s[: limit - 3] + "..."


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


def run_core(args: argparse.Namespace) -> None:
    runtime = get_runtime()
    stop = threading.Event()
    conversation_history = load_active_history()
    STATE.shared_history = conversation_history  # 全スレッドで共有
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
        if run is None or run.get("source") == "routine":  # ルーチンは期限のまま残り、次の確認でやり直す
            return
        history = STATE.shared_history if STATE.shared_history is not None else load_active_history()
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
        STATE.last_user_input_time = time.time()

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
        target=slow_heartbeat_loop,
        args=(runtime, stop),
        daemon=True,
        name="slow_heartbeat",
    )
    fast_thread = threading.Thread(
        target=fast_heartbeat_loop,
        args=(runtime, stop),
        daemon=True,
        name="fast_heartbeat",
    )
    routine_thread = threading.Thread(
        target=routine_loop,
        args=(runtime, stop),
        daemon=True,
        name="routines",
    )
    idle_thread = threading.Thread(
        target=idle_reflection_loop,
        args=(runtime, stop),
        daemon=True,
        name="idle_reflection",
    )
    if preflight_error is None:
        slow_thread.start()
        fast_thread.start()
        routine_thread.start()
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
        logger.info("resident mode started without REPL")
        while not stop.wait(1):
            pass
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
            routine_thread.join(timeout=3)
            idle_thread.join(timeout=3)
        from ancilla_bot.cli import process as cli_process

        if cli_process.read_pid("core") == os.getpid():
            cli_process.clear_pid("core")
