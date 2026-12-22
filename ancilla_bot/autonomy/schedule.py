"""ルーチンの実行スケジュール計算（純粋関数。時刻はナイーブなローカル時刻）。"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

from ancilla_bot.core.events import routine_events

_TIME_RE = re.compile(r"^(\d{1,2}):(\d{2})$")
_WEEKDAY_JA = "月火水木金土日"
MIN_INTERVAL_MIN = 5


def _parse_time(value: object) -> tuple[int, int]:
    m = _TIME_RE.match(value) if isinstance(value, str) else None
    if not m or int(m[1]) > 23 or int(m[2]) > 59:
        raise ValueError("時刻は HH:MM 形式で指定してください")
    return int(m[1]), int(m[2])


def _check_keys(schedule: dict, allowed: set[str]) -> None:
    extra = set(schedule) - allowed
    if extra:
        raise ValueError(f"不明な項目があります: {', '.join(sorted(extra))}")


def validate(schedule: dict) -> dict:
    """検証して正規化したコピーを返す。不正なら ValueError。"""
    if not isinstance(schedule, dict):
        raise ValueError("スケジュールは辞書で指定してください")
    kind = schedule.get("kind")
    if kind == "daily":
        _check_keys(schedule, {"kind", "time"})
        h, m = _parse_time(schedule.get("time"))
        return {"kind": "daily", "time": f"{h:02d}:{m:02d}"}
    if kind == "weekly":
        _check_keys(schedule, {"kind", "time", "weekdays"})
        h, m = _parse_time(schedule.get("time"))
        days = schedule.get("weekdays")
        if (
            not isinstance(days, list)
            or not days
            or not all(isinstance(d, int) and not isinstance(d, bool) and 0 <= d <= 6 for d in days)
        ):
            raise ValueError("曜日は0(月)〜6(日)の整数で1つ以上指定してください")
        return {"kind": "weekly", "time": f"{h:02d}:{m:02d}", "weekdays": sorted(set(days))}
    if kind == "interval":
        _check_keys(schedule, {"kind", "every_min"})
        n = schedule.get("every_min")
        if not isinstance(n, int) or isinstance(n, bool) or n < MIN_INTERVAL_MIN:
            raise ValueError(f"間隔は{MIN_INTERVAL_MIN}分以上の整数で指定してください")
        return {"kind": "interval", "every_min": n}
    if kind == "event":
        _check_keys(schedule, {"kind", "event", "match"})
        if schedule.get("event") not in (known := routine_events(all_known=True)):
            raise ValueError(f"event は {' / '.join(known)} のいずれかにしてください")
        match = schedule.get("match") or ""
        if not isinstance(match, str) or len(match) > 100:
            raise ValueError("match は100文字までの文字列で指定してください")
        return {"kind": "event", "event": schedule["event"], **({"match": match.strip()} if match.strip() else {})}
    raise ValueError("kind は daily / weekly / interval / event のいずれかにしてください")


def next_run(schedule: dict, after: datetime) -> datetime:
    """after より後で最初の実行時刻。取りこぼしは呼び出し側が now を渡して1回に畳む。"""
    s = validate(schedule)
    if s["kind"] == "event":
        raise ValueError("event のルーチンに次の実行時刻はありません")
    if s["kind"] == "interval":
        return after + timedelta(minutes=s["every_min"])
    h, m = _parse_time(s["time"])
    days = s.get("weekdays", range(7))
    base = after.replace(hour=h, minute=m, second=0, microsecond=0)
    for i in range(8):
        cand = base + timedelta(days=i)
        if cand > after and cand.weekday() in days:
            return cand
    raise AssertionError("unreachable")


def describe(schedule: dict) -> str:
    s = validate(schedule)
    if s["kind"] == "daily":
        return f"毎日 {s['time']}"
    if s["kind"] == "weekly":
        return f"毎週 {'・'.join(_WEEKDAY_JA[d] for d in s['weekdays'])} {s['time']}"
    if s["kind"] == "event":
        return f"{s['event']} のとき" + (f"（{s['match']} を含む）" if s.get("match") else "")
    return f"{s['every_min']}分ごと"
