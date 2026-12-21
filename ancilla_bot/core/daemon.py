"""常駐 Core サービス（API/MCP とハートビート・アイドルの起動）。"""

from __future__ import annotations

import argparse
import os
import signal
import threading
from typing import Any

from loguru import logger

from ancilla_bot import settings
from ancilla_bot.api.server import run_server
from ancilla_bot.autonomy.heartbeat import fast_heartbeat_loop
from ancilla_bot.autonomy.idle import idle_cooldown_sec, idle_reflection_loop, idle_threshold_sec
from ancilla_bot.autonomy.job_runner import job_loop
from ancilla_bot.autonomy.routine_runner import routine_loop
from ancilla_bot.core.agent_loop import run_agent_loop_with_tools
from ancilla_bot.core.cancel import request_cancel
from ancilla_bot.core.resume_prompt import build_resume_prompt
from ancilla_bot.core import events
from ancilla_bot.core.conversation import companion_chat, end_session, handle_chat
from ancilla_bot.core.execution import get_runtime
from ancilla_bot.core.state import STATE
from ancilla_bot.heartbeat.db import get_agent_run, list_agent_run_steps
from ancilla_bot.memory.conversation_store import load_active_history, save_active_history

# 再開しない出所。routine/heartbeat は期限のまま残り次の周期でやり直す。job は実行役が続きから再開する。
# event（homelab の診断）は中断されると自分で待ち行列に戻る。
_NO_RESUME_SOURCES = frozenset({"routine", "job", "heartbeat", "event"})


def record_incident_event(incident_id: str, reopened: bool) -> None:
    events.emit("homelab.incident", source="homelab", subject=incident_id, payload={"reopened": reopened})


def _resumable(run: dict[str, Any] | None) -> bool:
    return run is not None and run.get("source") not in _NO_RESUME_SOURCES


def run_core(args: argparse.Namespace) -> None:
    runtime = get_runtime()
    stop = threading.Event()
    conversation_history = load_active_history()
    STATE.shared_history = conversation_history  # 全スレッドで共有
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
        if not _resumable(run):  # 実行役や次の周期がやり直す
            return
        history = STATE.shared_history if STATE.shared_history is not None else load_active_history()
        runtime.begin("autonomous")
        try:
            prompt = build_resume_prompt(run, list_agent_run_steps(run_id))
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
        "MCP_HTTP": settings.get("ANCILLA_MCP_HTTP_HOST"),
    }
    if node_ssl is None:  # TLS なしの平文 ws はループバック外なら ANCILLA_INSECURE_BIND=1 が必要
        bind_hosts["NODE"] = node_host
    check_bind_hosts(bind_hosts)
    if api_host.strip().strip("[]").lower() not in ("localhost", "127.0.0.1", "::1"):
        logger.info("API をループバック外 ({}) で待ち受けます。/api/v1 と非ループバックからの操作にはトークンが必要です", api_host)
    write_pid("core", os.getpid())

    def chat_handler(msg: str, imgs: list[str] | None = None, channel: str = "api", thread_id: int = 1) -> str:
        return handle_chat(msg, channel=channel, images=imgs, runtime=runtime, thread_id=thread_id).text

    def companion_handler(
        msg: str,
        *,
        session_id: str = "default",
        reset_pending: bool = False,
    ) -> dict[str, Any]:
        return companion_chat(
            msg,
            session_id=session_id,
            reset_pending=reset_pending,
            runtime=runtime,
        )

    api_thread = threading.Thread(
        target=lambda: run_server(
            api_host,
            api_port,
            chat_handler,
            cancel_handler=lambda: runtime.cancel("interactive"),
            job_cancel_handler=lambda: runtime.cancel("autonomous"),
            companion_handler=companion_handler,
            companion_end_handler=lambda sid: end_session(),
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

    homelab_incidents.subscribe_created(record_incident_event)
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

    mcp_http_host = settings.get("ANCILLA_MCP_HTTP_HOST")
    mcp_http_port = settings.get("ANCILLA_MCP_HTTP_PORT")
    from ancilla_bot.mcp.server import run_http

    mcp_http_thread = threading.Thread(
        target=run_http,
        kwargs={"host": mcp_http_host, "port": mcp_http_port},
        daemon=True,
        name="mcp-http",
    )
    mcp_http_thread.start()

    threading.Thread(
        target=run_node_server, args=(node_host, node_port, node_ssl), daemon=True, name="node"
    ).start()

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
    job_thread = threading.Thread(target=job_loop, args=(runtime, stop), daemon=True, name="jobs")
    idle_thread = threading.Thread(
        target=idle_reflection_loop,
        args=(runtime, stop),
        daemon=True,
        name="idle_reflection",
    )
    if preflight_error is None:
        fast_thread.start()
        routine_thread.start()
        job_thread.start()
        idle_thread.start()
        logger.info(
            "idle reflection: threshold={}min cooldown={}min",
            idle_threshold_sec() // 60,
            idle_cooldown_sec() // 60,
        )
    else:
        logger.error("heartbeat and idle disabled: {}", preflight_error)
    previous_sigterm = signal.getsignal(signal.SIGTERM)

    def _request_resident_stop(signum: int, frame: Any) -> None:
        _ = signum, frame
        stop.set()
        events.wake()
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
        events.wake()
        request_cancel()
        from ancilla_bot.mcp.manager import get_manager

        get_manager().shutdown()
        if preflight_error is None:
            fast_thread.join(timeout=3)
            routine_thread.join(timeout=3)
            job_thread.join(timeout=3)
            idle_thread.join(timeout=3)
        from ancilla_bot.cli import process as cli_process

        if cli_process.read_pid("core") == os.getpid():
            cli_process.clear_pid("core")
