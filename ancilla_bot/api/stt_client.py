"""STT クライアント（faster-whisper-server / OpenAI 互換 API）"""

from __future__ import annotations

from ancilla_bot import settings
from ancilla_bot.api.voice_common import invalid, post


_EXT_BY_CONTENT_TYPE = {
    "audio/webm": "audio.webm",
    "audio/ogg": "audio.ogg",
    "audio/mp4": "audio.m4a",
    "audio/m4a": "audio.m4a",
    "audio/x-m4a": "audio.m4a",
    "audio/mpeg": "audio.mp3",
    "audio/mp3": "audio.mp3",
}


def _base_url() -> str:
    return settings.get("STT_BASE_URL").rstrip("/")


def is_configured() -> bool:
    """STT_BASE_URL が設定されているか返す。"""
    return bool(_base_url())


def transcribe(audio_bytes: bytes, content_type: str = "audio/wav", *, prompt: str = "") -> str:
    """
    OpenAI 互換の POST /v1/audio/transcriptions で音声をテキスト化する。
    未設定なら空文字列。通信・応答の失敗は VoiceError（成功して空の文字起こしは ""）。
    """
    base = _base_url()
    if not base:
        return ""
    base_ctype = (content_type or "audio/wav").split(";")[0].strip().lower() or "audio/wav"
    filename = _EXT_BY_CONTENT_TYPE.get(base_ctype, "audio.wav")
    url = f"{base}/v1/audio/transcriptions"
    files = {"file": (filename, audio_bytes, base_ctype)}
    data = {}
    for key, name in (("model", "STT_MODEL"), ("language", "STT_LANGUAGE")):
        v = settings.get(name).strip()
        if v and not (key == "language" and v.lower() == "auto"):
            data[key] = v
    if prompt.strip():
        data["prompt"] = prompt.strip()
    headers = {}
    if settings.get("STT_API_KEY"):
        headers["Authorization"] = f"Bearer {settings.get('STT_API_KEY')}"
    r = post("STT", url, files=files, data=data, headers=headers, timeout=60)
    try:
        return (r.json().get("text") or "").strip()
    except (ValueError, AttributeError):
        raise invalid("STT") from None
