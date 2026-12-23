"""HomeLab を Pack として登録する（ancilla_bot.packs の最初の利用者）。重い import は呼ばれるまで遅らせる。"""

from __future__ import annotations

import asyncio
import json
import threading
from dataclasses import asdict
from datetime import datetime, timedelta
from typing import Any, Callable

from loguru import logger

from ancilla_bot import settings
from ancilla_bot.packs import Pack

ACTION_TOOL = "homelab_run_action"


def _register_tools() -> None:
    from ancilla_bot.homelab import tools  # noqa: F401  import するだけで ToolSpec が登録される


def _tool_available(name: str) -> bool | None:
    if not name.startswith("homelab_"):
        return None
    from ancilla_bot.homelab.inventory import inventory_path  # homelab.yaml が無ければ、ツールは「未設定」と返すだけなので見せない

    return inventory_path().is_file()


def _events_available() -> bool:
    from ancilla_bot.homelab.inventory import inventory_path

    return inventory_path().is_file()


def _policy_hook(name: str, args: dict[str, Any], autonomous: bool) -> tuple[str, str]:
    """主体 × Action × 対象 の細粒度判定（宣言は homelab.yaml）。"""
    from ancilla_bot.homelab.actions import llm_verdict

    a = args if isinstance(args, dict) else {}
    return llm_verdict(a.get("action"), a.get("target"), {"lines": a.get("lines")}, autonomous)


def _approval_detail(name: str, args: dict[str, Any], created: datetime | None = None) -> str | None:
    """homelab_run_action の承認文: 操作・対象・引数・期限を明示する。"""
    if name != ACTION_TOOL:
        return None
    from ancilla_bot.homelab import actions, operations

    ttl = settings.get("ANCILLA_APPROVAL_TTL_HOURS")
    until = ((created or datetime.now()) + timedelta(hours=ttl)).strftime("%Y-%m-%d %H:%M")
    try:
        r = actions.resolve(args.get("action"), args.get("target"), {"lines": args.get("lines")})
        where, extra = f"{r.target} ({r.kind}: {r.unit} @ {r.host_id})", r.args
    except actions.ActionError as e:
        where, extra = f"{args.get('target')} (宣言を確認できません: {e})", {}
    return (
        f"操作: {args.get('action')}\n対象: {where}\n引数: {extra or '(なし)'}\n"
        f"承認の期限: {until} まで（承認後に Node へ送る命令は {operations.COMMAND_TTL_SEC} 秒で失効）\n"
    )


def _tool(out: str) -> tuple[int, Any]:
    """ツール関数の戻り値（JSON 文字列 / "Error: ..."）を (status, body) にする。"""
    if out.startswith("Error"):
        return (404 if "未知" in out or "存在" in out else 400), {"error": out}
    return 200, json.loads(out)


def _api_get(parts: list[str], q: dict[str, str]) -> tuple[int, Any] | None:
    from ancilla_bot.homelab import events, incidents, status, store
    from ancilla_bot.homelab import inventory as inv

    try:
        if parts == ["nodes"]:
            keep = ("host_id", "connected", "last_seen", "os", "version", "hostname", "issued_at", "revoked_at")
            return 200, [{k: n[k] for k in keep} for n in store.list_nodes()]
        if parts == ["events"]:
            return _tool(events.homelab_get_events(q.get("subject", ""), q.get("since", ""), q.get("limit") or 50))
        if parts == ["incidents"]:
            return _tool(incidents.homelab_list_incidents(all=q.get("all", ""), limit=200))
        if len(parts) == 2 and parts[0] == "incidents":
            return _tool(incidents.homelab_get_incident(parts[1]))

        i = inv.load_inventory()
        sts = {k: asdict(v) for k, v in status.evaluate_all(i=i).items()}
        now = datetime.now().isoformat(timespec="seconds")

        def item(declared, extra: dict | None = None) -> dict:
            d = declared.model_dump()
            return d | {"status": sts[d["id"]], "evaluated_at": now} | (extra or {})

        if parts == ["summary"]:
            def count(t: str) -> dict:
                out: dict[str, int] = {}
                for s in sts.values():
                    if s["type"] == t:
                        out[s["state"]] = out.get(s["state"], 0) + 1
                return out
            sev: dict[str, int] = {}
            for x in json.loads(incidents.homelab_list_incidents(limit=200)):
                sev[x["severity"]] = sev.get(x["severity"], 0) + 1
            return 200, {"evaluated_at": now, "hosts": count("host"), "services": count("service"),
                         "open_incidents": sev}
        if parts == ["hosts"]:
            return 200, [item(h) for h in i.hosts]
        if parts == ["services"]:
            return 200, [item(s) for s in i.services]
        if len(parts) == 2 and parts[0] == "hosts" and i.host(parts[1]):
            h = i.host(parts[1])
            return 200, item(h, {"services": [s.id for s in i.services if s.host == h.id]})
        if len(parts) == 2 and parts[0] == "services" and i.service(parts[1]):
            s = i.service(parts[1])
            return 200, item(s, {"impact": {"dependencies": i.dependencies(s.id), "dependents": i.dependents(s.id)}})
    except inv.InventoryError as e:
        return 503, {"error": str(e)}
    return None


def _stream_open(after: str) -> Callable[[], list[str]]:
    """SSE の homelab_event / incidents_changed。after は Last-Event-ID（空なら今の最新から）。"""
    from ancilla_bot.homelab import events, incidents

    try:
        cursor = int(after) if after else events.last_event_id()
    except ValueError:
        raise ValueError("Last-Event-ID / after は整数で指定してください") from None
    sig = incidents.signature()

    def poll() -> list[str]:
        nonlocal cursor, sig
        out = []
        for e in events.events_after(cursor):
            cursor = e["id"]
            out.append(f"id: {cursor}\nevent: homelab_event\ndata: {json.dumps(e, ensure_ascii=False)}\n\n")
        new_sig = incidents.signature()
        if new_sig != sig:
            sig = new_sig
            out.append("event: incidents_changed\ndata: {}\n\n")
        return out

    return poll


def _connections() -> dict[str, list[dict]]:
    from ancilla_bot.homelab import store

    return {"nodes": [{k: v for k, v in n.items() if k != "token_hash"} for n in store.list_nodes()]}


def _revoke_connection(kind: str, host_id: str) -> tuple[int, dict] | None:
    if kind != "nodes":
        return None
    from ancilla_bot.heartbeat.db import append_audit_log
    from ancilla_bot.homelab import channel, store

    if not store.revoke(host_id):
        return 404, {"error": "node not found"}
    ws, loop = channel._connections.get(host_id), channel._loop
    if ws is not None and loop is not None:  # 生きている接続も落とす（残りの確認は RECHECK_SEC ごとの _watch）
        try:
            asyncio.run_coroutine_threadsafe(ws.close(1008, "token revoked"), loop)
        except RuntimeError:
            pass
    append_audit_log("connections", f"revoke node {host_id}")
    return 200, {"ok": True}


def _bind_hosts() -> dict[str, str]:
    from ancilla_bot.homelab.channel import node_bind

    if not _events_available():  # 起動しない受け口は確かめない
        return {}
    host, _, ssl = node_bind()
    return {"NODE": host} if ssl is None else {}  # TLS なしの平文 ws はループバック外なら ANCILLA_INSECURE_BIND=1 が必要


def record_incident_event(incident_id: str, reopened: bool) -> None:
    from ancilla_bot.core import events

    events.emit("homelab.incident", source="homelab", subject=incident_id, payload={"reopened": reopened})


_WAIT_SEC = 10  # homelab.yaml ができるのを見に行く間隔


def _start_services(runtime: Any, stop: threading.Event) -> list[threading.Thread]:
    # homelab.yaml が無ければ、機械（Node）も監視の対象も無い（Node のトークンは homelab.yaml の host にだけ出せる）。
    # 使わない人に受け口を開かず、ポートの衝突で起動を妨げない。ファイルができたら、その場で始める（Core の再起動は要らない）
    if _events_available():
        return _start_now()
    logger.info("homelab: homelab.yaml が無いので、Node の受け口と監視はファイルができてから始めます")

    def wait() -> None:
        while not stop.wait(_WAIT_SEC):
            if _events_available():
                from ancilla_bot.cli.health import check_bind_hosts

                try:  # 起動のときと同じ確かめ（ループバック外の平文の待ち受けは ANCILLA_INSECURE_BIND が要る）
                    check_bind_hosts(_bind_hosts())
                except SystemExit as e:
                    logger.error("homelab: Node の受け口を始めません: {}", e)
                    try:
                        from ancilla_bot.notifications import append_notification

                        append_notification(f"Node の受け口を始めませんでした: {e}", source="homelab", level="warning", category="system")
                    except Exception:
                        pass
                    return
                logger.info("homelab: homelab.yaml ができたので、Node の受け口と監視を始めます")
                _start_now()
                return

    t = threading.Thread(target=wait, daemon=True, name="homelab-wait")
    t.start()
    return [t]


def _start_now() -> list[threading.Thread]:
    from ancilla_bot.homelab import autoheal, diagnose, events, incidents, status
    from ancilla_bot.homelab import channel as node_channel

    node_host, node_port, node_ssl = node_channel.node_bind()
    node_channel.set_telemetry_handler(status.on_telemetry)
    events.subscribe(incidents.handle)
    incidents.subscribe_created(record_incident_event)
    incidents.subscribe_created(diagnose.enqueue)
    diagnose.start_worker()
    incidents.subscribe_created(autoheal.enqueue)
    autoheal.start_worker()
    threads = [
        threading.Thread(target=status.run_health_loop, daemon=True, name="homelab-health"),
        threading.Thread(
            target=node_channel.run_node_server, args=(node_host, node_port, node_ssl), daemon=True, name="node"
        ),
    ]
    for t in threads:
        t.start()
    return threads


def _cli(subparsers: Any) -> None:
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
    nc_p = homelab_sub.add_parser("node-code", help="Node を足す 1 行のコマンドを出す（1 回だけ使える 10 分のコード入り）")
    nc_p.add_argument("host", help="Host ID（node: true のもの）")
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


def _run_cli(args: Any) -> int:
    from ancilla_bot.homelab.cli import cmd_homelab

    return cmd_homelab(args)


PACK = Pack(
    name="homelab",
    register_tools=_register_tools,
    tool_available=_tool_available,
    args_tools=frozenset({ACTION_TOOL}),
    policy_hook=_policy_hook,
    approval_detail=_approval_detail,
    api_get=_api_get,
    stream_open=_stream_open,
    connections=_connections,
    revoke_connection=_revoke_connection,
    bind_hosts=_bind_hosts,
    start_services=_start_services,
    events_available=_events_available,
    routine_events={"homelab.incident": "HomeLab で Incident が起きた・再発した（subject は Incident ID）"},
    cli_command="homelab",
    cli=_cli,
    run_cli=_run_cli,
)
