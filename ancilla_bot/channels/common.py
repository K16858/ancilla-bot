"""Discord / Slack のボットが共有する部分。Core とのやり取りと、返事・通知の整形。

ボットは Core の従来パス（/chat /cancel /threads）を使う。認証は Core が作るローカルトークン（core_headers）。
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from ancilla_bot import settings

PENDING_FILE = "pending.jsonl"
# 1枚の画像の上限。4枚を base64 にしても Core の本文の上限（64 MiB）に収まる大きさ
MAX_IMAGE_BYTES = 8 * 1024 * 1024
_SOURCE_PREFIX = {"system": "[システム] ", "report": "[報告] ", "email": "[メール] "}
_thread_cache: dict[tuple[str, str], int] = {}


class CoreError(Exception):
    """Core に頼めなかった。メッセージはそのまま利用者に見せてよい。"""


def core_base() -> str:
    from ancilla_bot.cli.health import core_url

    return core_url()


def core_headers() -> dict[str, str]:
    from ancilla_bot.cli.health import core_headers

    return core_headers()


def _error_text(e: Exception) -> str:
    if isinstance(e, httpx.HTTPStatusError) and e.response.status_code in (401, 403):
        from ancilla_bot.cli.health import AUTH_FAILED_MSG

        return f"エラー: {AUTH_FAILED_MSG}"
    if isinstance(e, httpx.ConnectError):
        return "デーモンに接続できません。ancilla start で起動しているか確認してください。"
    if isinstance(e, httpx.TimeoutException):
        return "エラー: 応答がタイムアウトしました。処理に時間がかかっている可能性があります。"
    err_msg = str(e).strip()
    return f"エラー: {err_msg}" if err_msg else "エラー: 応答の取得に失敗しました。"


def chat(message: str, *, channel: str, thread_id: int | None = None, images: list[str] | None = None) -> str:
    """Core の /chat に頼んで返事を返す。thread_id が無ければメインスレッド。失敗は文面で返す。会話中（409）は空文字。"""
    payload: dict[str, Any] = {"message": message or "(画像のみ)", "channel": channel}
    if thread_id is not None:
        payload["thread_id"] = thread_id
    if images:
        payload["images"] = images[:4]
    try:
        resp = httpx.post(f"{core_base()}/chat", json=payload, headers=core_headers(), timeout=120.0)
        resp.raise_for_status()
        return resp.json().get("response") or ""
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 409:
            return ""
        return _error_text(e)
    except Exception as e:
        return _error_text(e)


def cancel() -> bool | None:
    """実際に止めたら True、止めるものが無ければ False、呼び出し失敗は None。"""
    try:
        resp = httpx.post(f"{core_base()}/cancel", json={}, headers=core_headers(), timeout=10.0)
        resp.raise_for_status()
        return bool(resp.json().get("cancelled"))
    except Exception:
        return None


def thread_for(channel: str, external_id: str, title: str | Callable[[], str]) -> int:
    """外部（Discord / Slack）のスレッドに対応する Ancilla の話題スレッドの id。無ければ Core が作る。プロセス内で覚える。"""
    key = (channel, external_id)
    if key not in _thread_cache:
        name = (title() if callable(title) else title).strip() or "スレッド"
        try:
            resp = httpx.post(
                f"{core_base()}/threads",
                json={"title": name, "external": {"channel": channel, "id": external_id}},
                headers=core_headers(),
                timeout=15.0,
            )
            resp.raise_for_status()
            _thread_cache[key] = int(resp.json()["id"])
        except Exception as e:
            raise CoreError(_error_text(e)) from e
    return _thread_cache[key]


def split_text(text: str, limit: int) -> list[str]:
    """長い返事を limit 文字以下に分ける。できれば改行で切る。"""
    text = (text or "").strip()
    out: list[str] = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = limit
        out.append(text[:cut].rstrip())
        text = text[cut:].lstrip("\n")
    if text:
        out.append(text)
    return out


def pending_path() -> Path:
    return Path(settings.get("ANCILLA_NOTIFICATIONS_DIR")) / PENDING_FILE


def notification_text(rec: dict[str, Any], bold: str) -> str:
    """pending.jsonl の1件を送る文面にする（空なら空文字）。bold は題を囲む記号（Discord は ** / Slack は *）。"""
    msg = (rec.get("message") or "").strip()
    if not msg:
        return ""
    title = (rec.get("title") or "").strip()
    prefix = _SOURCE_PREFIX.get((rec.get("source") or "").strip(), "")
    if title:
        return f"{prefix}{bold}[{title}]{bold}\n{msg}"
    return prefix + msg
