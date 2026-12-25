"""
能動通知の「今届けるか・まとめに回すか・黙るか」を決める唯一の場所。

Discord / Slack / WebUI はどれもこの判断（delivery）に従う。
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

from loguru import logger

from ancilla_bot import settings

NOW, DIGEST, SILENT = "now", "digest", "silent"
FEEDBACK_DAYS = 90
USER_SCHEDULED = frozenset({"timer", "reminder"})

_warned_quiet: set[str] = set()


def parse_quiet_hours(raw: str) -> tuple[int, int] | None:
    """「23:00-07:00」を、0時からの分の組にする。読めなければ None。"""
    m = re.fullmatch(r"(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})", raw.strip())
    if m:
        a, b = int(m[1]) * 60 + int(m[2]), int(m[3]) * 60 + int(m[4])
        if a != b and max(a, b) < 24 * 60 and int(m[2]) < 60 and int(m[4]) < 60:
            return a, b
    return None


def _in_quiet_hours(now: datetime) -> bool:
    raw = str(settings.get("ANCILLA_QUIET_HOURS") or "").strip()
    if not raw:
        return False
    if span := parse_quiet_hours(raw):
        a, b = span
        cur = now.hour * 60 + now.minute
        return a <= cur < b if a < b else (cur >= a or cur < b)
    if raw not in _warned_quiet:
        _warned_quiet.add(raw)
        logger.warning("ANCILLA_QUIET_HOURS={!r} は HH:MM-HH:MM として読めないので、静かな時間は無いものとして扱う", raw)
    return False


def _is_duplicate(source: str, category: str, title: str | None, message: str, now: datetime) -> bool:
    minutes = int(settings.get("ANCILLA_NOTIFY_DEDUP_MINUTES") or 0)
    if minutes <= 0:
        return False
    from ancilla_bot.notifications import store

    with store._conn() as c:
        row = c.execute(
            "SELECT created_at FROM notification_events WHERE source=? AND category=? AND title IS ? AND message=? "
            "AND delivery IN ('now','digest') ORDER BY id DESC LIMIT 1",
            (source, category, title, message),
        ).fetchone()
    if row is None:
        return False
    try:
        return now - datetime.fromisoformat(row["created_at"]) < timedelta(minutes=minutes)
    except ValueError:
        return False


def _latest_feedback(source: str, category: str, now: datetime) -> str | None:
    from ancilla_bot.notifications import store

    since = (now - timedelta(days=FEEDBACK_DAYS)).isoformat(timespec="seconds")
    with store._conn() as c:
        row = c.execute(
            "SELECT feedback FROM notification_events WHERE source=? AND category=? AND feedback IS NOT NULL "
            "AND created_at >= ? ORDER BY id DESC LIMIT 1",
            (source, category, since),
        ).fetchone()
    return row["feedback"] if row else None


def decide(
    source: str,
    level: str,
    category: str,
    title: str | None,
    message: str,
    *,
    urgent: bool = False,
    now: datetime | None = None,
) -> tuple[str, str]:
    """(delivery, reason)。delivery は now / digest / silent。上から順に最初に当たった規則が決める。"""
    now = now or datetime.now().astimezone()
    if _is_duplicate(source, category, title, message, now):
        return SILENT, "同じ通知を少し前に出したため（重複）"
    if urgent or level in ("error", "critical"):
        return NOW, "急ぎの通知のため"
    if category in USER_SCHEDULED:
        return NOW, "あなたが決めた時刻の通知のため"
    if _latest_feedback(source, category, now) == "less":
        return DIGEST, "この種類は減らす設定のため、まとめに回した"
    if _in_quiet_hours(now):
        return DIGEST, "静かな時間のため、まとめに回した"
    if source == "report" or (source == "system" and level == "info" and category == "system") or category == "mail-inbox":
        return DIGEST, "急ぎではない自律的なお知らせのため、まとめに回した"
    return NOW, "すぐ知らせる種類のため"


def with_reason(msg: str, reason: str | None, cap: int) -> str:
    """送る文面に「理由: …」の行を足す。全体が cap（文字数）に収まるよう本文の側を切る。"""
    reason = (reason or "").strip()
    line = f"\n理由: {reason}" if reason else ""
    if len(msg) + len(line) > cap:
        msg = msg[: max(0, cap - len(line) - 3)] + "..."
    return msg + line


def request_core_feedback(notification_id: int, value: str) -> str:
    """Discord 用: 通知への反応を Core に頼む（承認と同じく、DB に書くのは Core だけ）。"""
    import httpx

    from ancilla_bot.cli.health import AUTH_FAILED_MSG, core_headers, core_url

    try:
        r = httpx.post(
            f"{core_url()}/notifications/{int(notification_id)}/feedback", json={"value": value}, headers=core_headers(), timeout=15
        )
        if r.status_code in (401, 403):
            return AUTH_FAILED_MSG
        r.raise_for_status()
        return "この種類の通知は、まとめに回します。" if value == "less" else "この種類の通知を、元に戻します。"
    except httpx.ConnectError:
        return "デーモンに接続できません。ancilla start で起動しているか確認してください。"
    except (httpx.HTTPError, ValueError) as e:
        return f"反応の記録に失敗しました: {e}"
