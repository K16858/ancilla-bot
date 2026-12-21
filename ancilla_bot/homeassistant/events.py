"""Home Assistant の WebSocket から state_changed を読み、対象の機器の状態が変わったときだけイベントにする。"""

from __future__ import annotations

import fnmatch
import re
import threading
from typing import Any

from loguru import logger

from ancilla_bot import settings
from ancilla_bot.core import events

KIND = "homeassistant.state_changed"
SUB_ID = 1
BACKOFF_MIN, BACKOFF_MAX = 5.0, 300.0


class AuthError(Exception):
    pass


def patterns() -> list[str]:
    return [p for p in re.split(r"[\s,]+", settings.get("HA_EVENT_ENTITIES") or "") if p]


def matches(entity_id: str, pats: list[str]) -> bool:
    return any(fnmatch.fnmatchcase(entity_id, p) for p in pats)


def ws_url(base: str) -> str:
    base = base.strip().rstrip("/")
    return re.sub(r"^http", "ws", base, flags=re.I) + "/api/websocket"


def handle_message(msg: dict, token: str, pats: list[str]) -> tuple[list[dict], list[dict]]:
    """1通の受信 -> (送る応答, 出すイベント)。認証が通らなければ AuthError。"""
    t = msg.get("type")
    if t == "auth_required":
        return [{"type": "auth", "access_token": token}], []
    if t == "auth_ok":
        return [{"id": SUB_ID, "type": "subscribe_events", "event_type": "state_changed"}], []
    if t == "auth_invalid":
        raise AuthError("認証に失敗しました（HA_TOKEN を確認してください）")
    if t != "event":
        return [], []
    d = (msg.get("event") or {}).get("data") or {}
    eid, new, old = d.get("entity_id"), d.get("new_state"), d.get("old_state")
    if not isinstance(eid, str) or not isinstance(new, dict) or not matches(eid, pats):
        return [], []
    to, frm = new.get("state"), (old or {}).get("state", "")
    if to == frm:  # 属性だけの更新は無視
        return [], []
    name = (new.get("attributes") or {}).get("friendly_name") or ""
    return [], [{"kind": KIND, "source": "homeassistant", "subject": eid, "payload": {"from": frm, "to": to, "friendly_name": name}}]


def _session(stop: threading.Event) -> None:
    import json

    from websockets.sync.client import connect

    token = settings.get("HA_TOKEN")
    with connect(ws_url(settings.get("HA_URL")), open_timeout=15) as ws:
        while not stop.is_set():
            try:
                raw = ws.recv(timeout=1.0)
            except TimeoutError:
                continue
            replies, evs = handle_message(json.loads(raw), token, patterns())
            for r in replies:
                ws.send(json.dumps(r))
            for e in evs:
                events.emit(e["kind"], source=e["source"], subject=e["subject"], payload=e["payload"])


def run_event_loop(stop: threading.Event) -> None:
    delay = BACKOFF_MIN
    while not stop.is_set():
        try:
            _session(stop)
            delay = BACKOFF_MIN
        except Exception as e:  # 例外の文字列には URL が入りうるので、型名だけ書く
            logger.warning("Home Assistant への接続に失敗 ({}): {} 秒後に再接続", "認証" if isinstance(e, AuthError) else type(e).__name__, int(delay))
            stop.wait(delay)
            delay = min(delay * 2, BACKOFF_MAX)
