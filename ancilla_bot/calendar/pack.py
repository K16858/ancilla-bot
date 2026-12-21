"""calendar を Pack として登録する。ANCILLA_CALENDAR_URLS が空ならツールを見せない。"""

from __future__ import annotations

from ancilla_bot.packs import Pack


def _register_tools() -> None:
    from ancilla_bot.calendar import tools  # noqa: F401  import するだけで ToolSpec が登録される


def _tool_available(name: str) -> bool | None:
    if name != "calendar_events":
        return None
    from ancilla_bot.calendar.tools import feed_urls

    return bool(feed_urls())


PACK = Pack(name="calendar", register_tools=_register_tools, tool_available=_tool_available)
