"""TTS / STT クライアント: プロバイダごとの要求の組み立てと、失敗が VoiceError になること（httpx はモック）。"""

from __future__ import annotations

import httpx
import pytest

from ancilla_bot.api import stt_client, tts_client, voice_common
from ancilla_bot.api.voice_common import VoiceError

KEY = "sk-secret-123"


class _Resp:
    def __init__(self, status=200, content=b"RIFFwav", json_data=None, bad_json=False):
        self.status_code, self.content = status, content
        self._json, self._bad = json_data, bad_json

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(
                f"boom {KEY}", request=httpx.Request("POST", "http://x"), response=httpx.Response(self.status_code)
            )

    def json(self):
        if self._bad:
            raise ValueError("bad")
        return self._json


@pytest.fixture
def calls(monkeypatch):
    class Calls(list):
        state: dict

    out = Calls()
    state = {"resp": _Resp()}

    def post(url, **kw):
        out.append((url, kw))
        if isinstance(state["resp"], Exception):
            raise state["resp"]
        return state["resp"]

    monkeypatch.setattr(voice_common.httpx, "post", post)
    out.state = state
    tts_client.clear_cache()
    for n in ("TTS_PROVIDER", "TTS_IRODORI_VOICE_CAPTION", "TTS_IRODORI_STYLE_CAPTION", "TTS_IRODORI_SEED",
              "TTS_MODEL", "TTS_VOICE", "TTS_API_KEY", "STT_MODEL", "STT_API_KEY", "STT_LANGUAGE"):
        monkeypatch.delenv(n, raising=False)
    monkeypatch.setenv("TTS_BASE_URL", "http://tts.invalid/")
    monkeypatch.setenv("STT_BASE_URL", "http://stt.invalid/")
    return out


def test_coeiroink_default(calls):
    assert tts_client.synthesize("こんにちは") == b"RIFFwav"
    url, kw = calls[0]
    assert url == "http://tts.invalid/v1/synthesis"
    assert kw["json"]["text"] == "こんにちは" and "speakerUuid" in kw["json"]


def test_irodori_sends_only_set_fields(calls, monkeypatch):
    monkeypatch.setenv("TTS_PROVIDER", "irodori")
    tts_client.synthesize("やあ")
    url, kw = calls[0]
    assert url == "http://tts.invalid/synthesize" and kw["json"] == {"text": "やあ"}
    monkeypatch.setenv("TTS_IRODORI_VOICE_CAPTION", "落ち着いた女性")
    monkeypatch.setenv("TTS_IRODORI_SEED", "7")
    tts_client.synthesize("やあ")
    assert calls[1][1]["json"] == {"text": "やあ", "voice_caption": "落ち着いた女性", "seed": 7}


def test_openai_tts_bearer_only_when_key_set(calls, monkeypatch):
    monkeypatch.setenv("TTS_PROVIDER", "openai")
    tts_client.synthesize("hi")
    url, kw = calls[0]
    assert url == "http://tts.invalid/v1/audio/speech"
    assert kw["json"] == {"input": "hi", "response_format": "wav"}
    assert "Authorization" not in kw["headers"]
    monkeypatch.setenv("TTS_MODEL", "m")
    monkeypatch.setenv("TTS_VOICE", "v")
    monkeypatch.setenv("TTS_API_KEY", KEY)
    tts_client.synthesize("hi")
    kw = calls[1][1]
    assert kw["json"] == {"input": "hi", "response_format": "wav", "model": "m", "voice": "v"}
    assert kw["headers"]["Authorization"] == f"Bearer {KEY}"


def test_unknown_provider(calls, monkeypatch):
    monkeypatch.setenv("TTS_PROVIDER", "nope")
    with pytest.raises(VoiceError, match="TTS_PROVIDER"):
        tts_client.synthesize("hi")
    assert calls == []


def test_stt_params(calls):
    calls.state["resp"] = _Resp(json_data={"text": " やあ "})
    assert stt_client.transcribe(b"a") == "やあ"
    url, kw = calls[0]
    assert url == "http://stt.invalid/v1/audio/transcriptions"
    assert kw["data"] == {"language": "ja"} and kw["headers"] == {}


def test_stt_model_key_language(calls, monkeypatch):
    calls.state["resp"] = _Resp(json_data={"text": "x"})
    monkeypatch.setenv("STT_MODEL", "whisper-1")
    monkeypatch.setenv("STT_API_KEY", KEY)
    monkeypatch.setenv("STT_LANGUAGE", "auto")
    stt_client.transcribe(b"a", prompt="アンシラ")
    kw = calls[0][1]
    assert kw["data"] == {"model": "whisper-1", "prompt": "アンシラ"}
    assert kw["headers"] == {"Authorization": f"Bearer {KEY}"}


@pytest.mark.parametrize(
    "failure, reason",
    [
        (_Resp(status=500), "HTTP 500"),
        (httpx.ReadTimeout("t"), "タイムアウトしました"),
        (httpx.ConnectError(KEY), "接続できません"),
    ],
)
def test_failures_raise_voice_error_without_secret(calls, monkeypatch, failure, reason):
    monkeypatch.setenv("TTS_PROVIDER", "openai")
    monkeypatch.setenv("TTS_API_KEY", KEY)
    monkeypatch.setenv("STT_API_KEY", KEY)
    calls.state["resp"] = failure
    for fn in (lambda: tts_client.synthesize("hi"), lambda: stt_client.transcribe(b"a")):
        with pytest.raises(VoiceError) as e:
            fn()
        assert str(e.value) == reason and KEY not in str(e.value)


def test_bad_json_and_empty_audio(calls):
    calls.state["resp"] = _Resp(bad_json=True)
    with pytest.raises(VoiceError, match="応答が不正"):
        stt_client.transcribe(b"a")
    calls.state["resp"] = _Resp(content=b"")
    with pytest.raises(VoiceError, match="応答が不正"):
        tts_client.synthesize("hi")


def test_empty_transcription_is_not_an_error(calls):
    calls.state["resp"] = _Resp(json_data={"text": ""})
    assert stt_client.transcribe(b"a") == ""
