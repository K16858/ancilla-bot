"""TTS クライアント（Coeiroink）"""

from __future__ import annotations

import httpx

from ancilla_bot import settings


def _base_url() -> str:
    return settings.get("TTS_BASE_URL").rstrip("/")


def is_configured() -> bool:
    """TTS_BASE_URL が設定されているか返す。"""
    return bool(_base_url())


def synthesize(text: str) -> bytes:
    """
    Coeiroink の POST /v1/synthesis でテキストを音声化する。
    TTS_BASE_URL 未設定または失敗時は空 bytes を返す。
    """
    base = _base_url()
    if not base or not text.strip():
        return b""
    url = f"{base}/v1/synthesis"
    body = {
        "text": text,
        "speakerUuid": settings.get("TTS_SPEAKER_UUID"),
        "styleId": settings.get("TTS_STYLE_ID"),
        "speedScale": 1,
        "volumeScale": 1,
        "pitchScale": 0,
        "intonationScale": 1,
        "prePhonemeLength": 0,
        "postPhonemeLength": 0,
        "outputSamplingRate": 44100,
        "processingAlgorithm": "coeiroink",
    }
    try:
        r = httpx.post(
            url,
            json=body,
            headers={"Accept": "audio/wav", "Content-Type": "application/json"},
            timeout=30,
        )
        r.raise_for_status()
        return r.content
    except httpx.HTTPError:
        return b""
