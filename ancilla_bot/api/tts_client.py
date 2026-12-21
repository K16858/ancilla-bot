"""TTS クライアント（Coeiroink / Irodori / OpenAI 互換 /v1/audio/speech）"""

from __future__ import annotations

import json
import re
import threading
from collections import OrderedDict

from loguru import logger

from ancilla_bot import settings
from ancilla_bot.api.voice_common import VoiceError, invalid, post

PROVIDERS = ("coeiroink", "irodori", "openai")

# 起動時に合成しておく固定フレーズ。Companion の companion/src/speechChunks.ts の FILLER_PHRASES と同じ文字列にすること
FILLER_PHRASES = ("えっと", "ちょっと待ってね", "調べるね", "了解", "またね")

_CACHE_MAX = 64
_cache: OrderedDict[tuple, bytes] = OrderedDict()
_cache_lock = threading.Lock()

_MD_RULES = (
    (re.compile(r"```[^\n]*\n?"), ""),  # コードフェンスの行（中身は読む）
    (re.compile(r"!?\[([^\]]*)\]\([^)]*\)"), r"\1"),  # リンク・画像 -> 文字列
    (re.compile(r"^\s{0,3}#{1,6}\s+", re.M), ""),  # 見出し
    (re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+", re.M), ""),  # 箇条書き
    (re.compile(r"(\*\*|__|~~|`)"), ""),  # 太字・打ち消し・インラインコード
    (re.compile(r"(?<![\w*])\*([^*\n]+)\*(?![\w*])"), r"\1"),  # 斜体
)


def strip_markdown(text: str) -> str:
    """読み上げ用に Markdown 記法を外す（記号を読み上げさせない）。"""
    for pat, rep in _MD_RULES:
        text = pat.sub(rep, text)
    return text.strip()


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()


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
    text = strip_markdown(text)
    if not base or not text:
        return b""
    provider = settings.get("TTS_PROVIDER").strip().lower()
    build = _BUILDERS.get(provider)
    if build is None:
        raise VoiceError(f"TTS_PROVIDER が不正です（{' / '.join(PROVIDERS)} のどれか）")
    path, body, headers = build(text)
    key = (base, path, json.dumps(body, sort_keys=True, ensure_ascii=False))  # 音を変える設定は body に入る
    with _cache_lock:
        hit = _cache.get(key)
        if hit is not None:
            _cache.move_to_end(key)
            return hit
    r = post(
        "TTS 合成",
        f"{base}{path}",
        json=body,
        headers={"Content-Type": "application/json", **headers},
        timeout=30,
    )
    if not r.content:
        raise invalid("TTS 合成")
    with _cache_lock:
        _cache[key] = r.content
        while len(_cache) > _CACHE_MAX:
            _cache.popitem(last=False)
    return r.content


def prewarm() -> None:
    """固定フレーズを合成してキャッシュへ入れる（起動時に別スレッドから呼ぶ）。未設定なら何もしない。"""
    if not is_configured():
        return
    for phrase in FILLER_PHRASES:
        try:
            synthesize(phrase)
        except Exception as e:  # 合成に失敗しても起動や次のフレーズを止めない
            logger.warning("TTS の事前合成に失敗（{}）: {}", phrase, e)
