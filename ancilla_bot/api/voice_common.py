"""STT / TTS クライアント共通: 失敗を VoiceError（短い日本語の理由）にして投げる。"""

from __future__ import annotations

import httpx
from loguru import logger


class VoiceError(Exception):
    """音声 API の失敗。str(e) はそのまま利用者に見せてよい短い理由（キー・応答本文は含めない）。"""


def post(label: str, url: str, **kw) -> httpx.Response:
    """httpx.post して 2xx 以外・通信失敗を VoiceError にする。警告ログは 1 失敗につき 1 行。"""
    try:
        r = httpx.post(url, **kw)
        r.raise_for_status()
        return r
    except httpx.HTTPStatusError as e:
        reason = f"HTTP {e.response.status_code}"
    except httpx.TimeoutException:
        reason = "タイムアウトしました"
    except httpx.ConnectError:
        reason = "接続できません"
    except (httpx.HTTPError, httpx.InvalidURL):
        reason = "通信に失敗しました"
    logger.warning("{} に失敗: {}", label, reason)
    raise VoiceError(reason)


def invalid(label: str) -> VoiceError:
    """応答が読めないときの VoiceError（ログも 1 行）。"""
    logger.warning("{} に失敗: 応答が不正です", label)
    return VoiceError("応答が不正です")
