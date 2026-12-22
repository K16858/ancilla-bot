"""Home Assistant を Pack として登録する。HA_URL と HA_TOKEN が空ならツールを見せない。"""

from __future__ import annotations

import threading
from typing import Any

from ancilla_bot.packs import Pack

TOOLS = frozenset({"ha_states", "ha_call_service"})


def _register_tools() -> None:
    from ancilla_bot.homeassistant import tools  # noqa: F401  import するだけで ToolSpec が登録される


def _tool_available(name: str) -> bool | None:
    if name not in TOOLS:
        return None
    from ancilla_bot.homeassistant.tools import configured

    return configured()


def _events_available() -> bool:
    from ancilla_bot import settings

    return bool(settings.get("HA_EVENT_ENTITIES")) and _tool_available("ha_states") is True  # 監視対象が無ければイベントループは起動しない


def _start_services(runtime: Any, stop: threading.Event) -> list[threading.Thread]:
    from ancilla_bot import settings
    from ancilla_bot.homeassistant import events

    if not (settings.get("HA_URL") and settings.get("HA_TOKEN") and settings.get("HA_EVENT_ENTITIES")):
        return []
    t = threading.Thread(target=events.run_event_loop, args=(stop,), daemon=True, name="homeassistant-events")
    t.start()
    return [t]


PACK = Pack(
    name="homeassistant",
    register_tools=_register_tools,
    tool_available=_tool_available,
    start_services=_start_services,
    events_available=_events_available,
    routine_events={"homeassistant.state_changed": "Home Assistant の機器の状態が変わった（subject は entity_id、payload に from / to）"},
)
