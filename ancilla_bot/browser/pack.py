"""ブラウザを Pack として登録する。Chrome / Chromium が見つからなければツールを見せない。"""

from __future__ import annotations

import threading
from typing import Any

from ancilla_bot.packs import Pack

ACT_TOOLS = frozenset({"browser_click", "browser_type", "browser_fill_secret"})  # 相手を見て判定する（guard.py）
TOOLS = frozenset({"browser_open", "browser_read"}) | ACT_TOOLS


def _register_tools() -> None:
    from ancilla_bot.browser import tools  # noqa: F401  import するだけで ToolSpec が登録される


def _tool_available(name: str) -> bool | None:
    if name not in TOOLS:
        return None
    from ancilla_bot.browser.session import find_browser

    if find_browser() is None:
        return False
    if name == "browser_fill_secret":  # 入れられる項目が無ければ見せない
        from ancilla_bot import vault

        try:
            return vault.has_web_items()
        except Exception:  # 保管庫が読めないときは見せない（ほかのツールは使える）
            return False
    return True


def _start_services(runtime: Any, stop: threading.Event) -> list[threading.Thread]:
    from ancilla_bot.browser.session import close_leftover

    t = threading.Thread(target=close_leftover, daemon=True, name="browser-leftover")
    t.start()
    return [t]


def _policy_hook(name: str, args: dict[str, Any], autonomous: bool) -> tuple[str, str]:
    from ancilla_bot.browser import guard

    return guard.policy_hook(name, args, autonomous)


def _approval_card(name: str, args: dict[str, Any]) -> dict | None:
    from ancilla_bot.browser import guard

    return guard.approval_card(name, args)


def _approval_detail(name: str, args: dict[str, Any], created=None) -> str | None:
    from ancilla_bot.browser import guard

    return guard.approval_detail(name, args, created)


PACK = Pack(
    name="browser", register_tools=_register_tools, tool_available=_tool_available, start_services=_start_services,
    args_tools=ACT_TOOLS, policy_hook=_policy_hook, approval_card=_approval_card, approval_detail=_approval_detail,
)
