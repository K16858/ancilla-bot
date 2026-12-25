"""Pack: 機能（HomeLab など）を1つの宣言にまとめて登録する仕組み。

汎用層は個別の機能を import せず、ここから各フックを引く。フックは全部省略できる（使うものだけ埋める）。
詳しくは docs/packs.md。
"""

from __future__ import annotations

import importlib
import threading
from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache
from typing import Any, Callable

# 汎用層が機能の名前を出してよい唯一の場所（モジュールパスの文字列）。各モジュールは PACK を公開する。
BUILTIN_PACKS = ("ancilla_bot.homelab.pack", "ancilla_bot.notes.pack", "ancilla_bot.calendar.pack", "ancilla_bot.homeassistant.pack", "ancilla_bot.mail.pack", "ancilla_bot.browser.pack", "ancilla_bot.board_pack", "ancilla_bot.settings_pack")


@dataclass(frozen=True)
class Pack:
    name: str
    register_tools: Callable[[], None] | None = None  # ToolSpec を register() する
    tool_available: Callable[[str], bool | None] | None = None  # None = 自分のツールではない
    args_tools: frozenset[str] = frozenset()  # 引数を見て判定するツール（policy は effect ルールを効かせず名前のルールだけ見る）
    policy_hook: Callable[[str, dict[str, Any], bool], tuple[str, str] | None] | None = None  # (name, args, autonomous) -> (verdict, message)
    approval_detail: Callable[[str, dict[str, Any], datetime | None], str | None] | None = None  # 承認カードの説明文
    approval_card: Callable[[str, dict[str, Any]], dict | None] | None = None  # 承認待ちに _card として保存する、判定した内容
    api_get: Callable[[list[str], dict[str, str]], tuple[int, Any] | None] | None = None  # /api/v1 の GET。None = 自分の経路ではない
    stream_open: Callable[[str], Callable[[], list[str]]] | None = None  # SSE: 開始位置の文字列 -> 「新着の SSE チャンクを返す関数」。不正な位置は ValueError
    connections: Callable[[], dict[str, list[dict]]] | None = None  # /api/v1/connections に足す {種別: 一覧}
    revoke_connection: Callable[[str, str], tuple[int, dict] | None] | None = None  # (種別, id) -> 応答。None = 自分の種別ではない
    bind_hosts: Callable[[], dict[str, str]] | None = None  # 待ち受けホストのガード対象 {名前: ホスト}
    start_services: Callable[[Any, threading.Event], list[threading.Thread]] | None = None  # (runtime, stop) 常駐スレッドを起動
    routine_events: dict[str, str] = field(default_factory=dict)  # ルーチンが引き金にできるイベント {kind: 短い説明}
    events_available: Callable[[], bool] | None = None  # routine_events を今出してよいか。None = いつでも
    cli_command: str = ""  # 追加するサブコマンド名
    cli: Callable[[Any], None] | None = None  # subparsers にサブコマンドを足す
    run_cli: Callable[[Any], int] | None = None  # args.command == cli_command のとき呼ばれる


@lru_cache(maxsize=1)
def load_packs() -> tuple[Pack, ...]:
    return tuple(importlib.import_module(m).PACK for m in BUILTIN_PACKS)


def register_pack_tools() -> None:
    for p in load_packs():
        if p.register_tools:
            p.register_tools()


def tool_available(name: str) -> bool | None:
    for p in load_packs():
        if p.tool_available and (r := p.tool_available(name)) is not None:
            return r
    return None


def args_tools() -> frozenset[str]:
    return frozenset().union(*(p.args_tools for p in load_packs()))


def policy_verdict(name: str, args: dict[str, Any], autonomous: bool) -> tuple[str, str] | None:
    for p in load_packs():
        if p.policy_hook and name in p.args_tools:
            return p.policy_hook(name, args, autonomous)
    return None


def approval_card(name: str, args: dict[str, Any]) -> dict | None:
    for p in load_packs():
        if p.approval_card and name in p.args_tools:
            return p.approval_card(name, args)
    return None


def approval_detail(name: str, args: dict[str, Any], created: datetime | None = None) -> str:
    for p in load_packs():
        if p.approval_detail and (d := p.approval_detail(name, args, created)) is not None:
            return d
    return ""


def api_get(parts: list[str], q: dict[str, str]) -> tuple[int, Any] | None:
    for p in load_packs():
        if p.api_get and (r := p.api_get(parts, q)) is not None:
            return r
    return None


def stream_open(after: str) -> list[Callable[[], list[str]]]:
    return [p.stream_open(after) for p in load_packs() if p.stream_open]


def connections() -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for p in load_packs():
        if p.connections:
            out.update(p.connections())
    return out


def revoke_connection(kind: str, ident: str) -> tuple[int, dict]:
    for p in load_packs():
        if p.revoke_connection and (r := p.revoke_connection(kind, ident)) is not None:
            return r
    return 404, {"error": f"{kind} not found"}


def bind_hosts() -> dict[str, str]:
    out: dict[str, str] = {}
    for p in load_packs():
        if p.bind_hosts:
            out.update(p.bind_hosts())
    return out


def start_services(runtime: Any, stop: threading.Event) -> list[threading.Thread]:
    return [t for p in load_packs() if p.start_services for t in p.start_services(runtime, stop)]


def add_cli(subparsers: Any) -> None:
    for p in load_packs():
        if p.cli:
            p.cli(subparsers)


def run_cli(command: str, args: Any) -> int | None:
    for p in load_packs():
        if p.run_cli and p.cli_command == command:
            return p.run_cli(args)
    return None
