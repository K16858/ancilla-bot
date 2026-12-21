"""TTS: 結果のキャッシュ・Markdown 除去・起動時の事前合成（httpx はモック）。"""

from __future__ import annotations

import pytest

from ancilla_bot.api import tts_client, voice_common


class _Resp:
    status_code = 200

    def __init__(self, content=b"RIFFwav"):
        self.content = content

    def raise_for_status(self):
        pass


@pytest.fixture
def calls(monkeypatch):
    out = []

    def post(url, **kw):
        out.append(kw["json"])
        return _Resp()

    monkeypatch.setattr(voice_common.httpx, "post", post)
    for n in ("TTS_PROVIDER", "TTS_MODEL", "TTS_VOICE", "TTS_API_KEY"):
        monkeypatch.delenv(n, raising=False)
    monkeypatch.setenv("TTS_BASE_URL", "http://tts.invalid")
    monkeypatch.setenv("TTS_PROVIDER", "openai")
    tts_client.clear_cache()
    return out


def test_second_identical_call_is_cached(calls):
    assert tts_client.synthesize("こんにちは") == b"RIFFwav"
    tts_client.synthesize("こんにちは")
    assert len(calls) == 1
    tts_client.synthesize("別の文")
    assert len(calls) == 2


def test_voice_setting_changes_cache_key(calls, monkeypatch):
    monkeypatch.setenv("TTS_VOICE", "a")
    tts_client.synthesize("やあ")
    monkeypatch.setenv("TTS_VOICE", "b")
    tts_client.synthesize("やあ")
    assert len(calls) == 2


def test_cache_is_bounded(calls):
    for i in range(tts_client._CACHE_MAX + 5):
        tts_client.synthesize(f"文{i}")
    assert len(tts_client._cache) == tts_client._CACHE_MAX


def test_strip_markdown():
    f = tts_client.strip_markdown
    assert f("**太字**です") == "太字です"
    assert f("## 見出し\n- 項目1\n* 項目2\n1. 番号") == "見出し\n項目1\n項目2\n番号"
    assert f("```python\nprint(1)\n```") == "print(1)"
    assert f("[リンク](http://x.invalid/a) と `code`") == "リンク と code"
    assert f("普通の文。") == "普通の文。"


def test_markdown_stripped_before_request_and_key(calls):
    tts_client.synthesize("**やあ**")
    tts_client.synthesize("やあ")
    assert calls == [{"input": "やあ", "response_format": "wav"}]


def test_prewarm_synthesizes_each_filler_and_swallows_failures(calls, monkeypatch):
    tts_client.prewarm()
    assert [c["input"] for c in calls] == list(tts_client.FILLER_PHRASES)
    tts_client.clear_cache()
    seen = []

    def boom(text):
        seen.append(text)
        raise voice_common.VoiceError("接続できません")

    monkeypatch.setattr(tts_client, "synthesize", boom)
    tts_client.prewarm()  # 例外を出さず全部試す
    assert seen == list(tts_client.FILLER_PHRASES)


def test_prewarm_skipped_when_not_configured(calls, monkeypatch):
    monkeypatch.setenv("TTS_BASE_URL", "")
    tts_client.prewarm()
    assert calls == []
