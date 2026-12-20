"""
Proactive 介入のスロットル制御
"""

from __future__ import annotations

from datetime import datetime, timedelta

from ancilla_bot import settings
from ancilla_bot.proactive.engine import ProactiveAction

_last_proactive_dt: datetime | None = None
_proactive_count_hour: int = 0
_proactive_hour_key: str = ""


def can_interrupt(action: ProactiveAction, last_proactive_dt: datetime | None) -> bool:
    """cooldown と時間あたり上限を考慮して介入可否を判断する。"""
    global _last_proactive_dt, _proactive_count_hour, _proactive_hour_key
    max_per_hour = settings.get("ANCILLA_PROACTIVE_MAX_PER_HOUR")
    if max_per_hour <= 0:
        return False

    now = datetime.now()
    hour_key = now.strftime("%Y-%m-%d-%H")
    if hour_key != _proactive_hour_key:
        _proactive_hour_key = hour_key
        _proactive_count_hour = 0

    if _proactive_count_hour >= max_per_hour:
        return False

    ref = last_proactive_dt or _last_proactive_dt
    if ref and now - ref < timedelta(minutes=30):
        return False

    _ = action
    return True


def note_interrupt() -> None:
    global _last_proactive_dt, _proactive_count_hour, _proactive_hour_key
    now = datetime.now()
    hour_key = now.strftime("%Y-%m-%d-%H")
    if hour_key != _proactive_hour_key:
        _proactive_hour_key = hour_key
        _proactive_count_hour = 0
    _last_proactive_dt = now
    _proactive_count_hour += 1
