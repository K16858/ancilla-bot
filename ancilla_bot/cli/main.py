"""
Ancilla-Bot CLIエントリーポイント
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import Any

import httpx
from dotenv import load_dotenv

from ancilla_bot.core.agent_loop import is_exit_command
from ancilla_bot.core.daemon import (
    PENDING_MESSAGES,
    _build_resume_prompt,
    _clip,
    _handle_message,
    _max_history_chars,
    _process_message_core,
    run_core,
)
from ancilla_bot.core.execution import ConversationBusy, AgentRuntime, get_runtime
from ancilla_bot.heartbeat.db import (
    get_agent_run,
    list_agent_run_steps,
    list_agent_runs,
)
from ancilla_bot.memory.conversation_store import load_active_history, save_active_history
from ancilla_bot.utils.logging_config import init_logging

load_dotenv()

REASONING_THOUGHT_MAX = 200
REASONING_OBSERVATION_MAX = 100
DIM = "\033[2m"
RESET = "\033[0m"

# メッセージ待ち行列
PENDING_MESSAGES: list[dict[str, Any]] = []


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
    run_core(args, _run_repl)
    return 0


def run_core_foreground(args: argparse.Namespace) -> int:
    """フォアグラウンドで Core を占有。"""
    level = "DEBUG" if getattr(args, "verbose", False) else "INFO"
    log_file = getattr(args, "log_file", None) or os.getenv("ANCILLA_LOG_FILE")
    init_logging(level=level, log_file=log_file)
    args.no_repl = True
    run_core(args, _run_repl)
    return 0


def _run_batch_summarize() -> None:
    from ancilla_bot.batch.summarize import run_summarize

    run_summarize()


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
    if args.command in ("approve", "reject"):  # 承認したツールは Core 内で動かす（ローカル実行しない）
        from ancilla_bot.runtime.approval import request_core_approval

        print(request_core_approval(args.command, args.run_id, "cli"))
        return 0
    if args.command == "batch":
        if args.batch_command == "summarize":
            _run_batch_summarize()
        return 0

    # 引数なし: Client（Core とはライフサイクル分離）
    return _run_client(args)


if __name__ == "__main__":
    raise SystemExit(main())

