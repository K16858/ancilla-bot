"""ブラウザを Pack として登録する。Chrome / Chromium が見つからなければツールを見せない。"""

from __future__ import annotations

import threading
from typing import Any

from ancilla_bot.packs import Pack

TOOLS = frozenset({"browser_open", "browser_read"})


def _register_tools() -> None:
    from ancilla_bot.browser import tools  # noqa: F401  import するだけで ToolSpec が登録される


def _tool_available(name: str) -> bool | None:
    if name not in TOOLS:
        return None
    from ancilla_bot.browser.session import find_browser

    return find_browser() is not None


def _start_services(runtime: Any, stop: threading.Event) -> list[threading.Thread]:
    from ancilla_bot.browser.session import close_leftover

    t = threading.Thread(target=close_leftover, daemon=True, name="browser-leftover")
    t.start()
    return [t]


PACK = Pack(name="browser", register_tools=_register_tools, tool_available=_tool_available, start_services=_start_services)
