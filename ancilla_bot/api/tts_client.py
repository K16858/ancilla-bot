"""TTS クライアント（Coeiroink / Irodori / OpenAI 互換 /v1/audio/speech）"""

from __future__ import annotations

from ancilla_bot import settings
from ancilla_bot.api.voice_common import VoiceError, invalid, post

PROVIDERS = ("coeiroink", "irodori", "openai")


def _base_url() -> str:
    return settings.get("TTS_BASE_URL").rstrip("/")


def is_configured() -> bool:
    """TTS_BASE_URL が設定されているか返す。"""
    return bool(_base_url())


def _coeiroink(text: str) -> tuple[str, dict, dict]:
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
    return "/v1/synthesis", body, {"Accept": "audio/wav"}


def _irodori(text: str) -> tuple[str, dict, dict]:
    body: dict = {"text": text}
    for key, name in (
        ("voice_caption", "TTS_IRODORI_VOICE_CAPTION"),
        ("style_caption", "TTS_IRODORI_STYLE_CAPTION"),
        ("seed", "TTS_IRODORI_SEED"),
    ):
        v = settings.get(name)
        if v not in ("", None):
            body[key] = v
    return "/synthesize", body, {"Accept": "audio/wav"}


def _openai(text: str) -> tuple[str, dict, dict]:
    body = {"input": text, "response_format": "wav"}
    for key, name in (("model", "TTS_MODEL"), ("voice", "TTS_VOICE")):
        v = settings.get(name)
        if v:
            body[key] = v
    headers = {}
    if settings.get("TTS_API_KEY"):
        headers["Authorization"] = f"Bearer {settings.get('TTS_API_KEY')}"
    return "/v1/audio/speech", body, headers


_BUILDERS = {"coeiroink": _coeiroink, "irodori": _irodori, "openai": _openai}


def synthesize(text: str) -> bytes:
    """
    TTS_PROVIDER の API でテキストを音声化し WAV を返す。
    TTS_BASE_URL 未設定・空テキストなら空 bytes。失敗は VoiceError。
    """
    base = _base_url()
    if not base or not text.strip():
        return b""
    provider = settings.get("TTS_PROVIDER").strip().lower()
    build = _BUILDERS.get(provider)
    if build is None:
        raise VoiceError(f"TTS_PROVIDER が不正です（{' / '.join(PROVIDERS)} のどれか）")
    path, body, headers = build(text)
    r = post(
        "TTS 合成",
        f"{base}{path}",
        json=body,
        headers={"Content-Type": "application/json", **headers},
        timeout=30,
    )
    if not r.content:
        raise invalid("TTS 合成")
    return r.content
