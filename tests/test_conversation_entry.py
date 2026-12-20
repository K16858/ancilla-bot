import threading

import httpx
import pytest

from ancilla_bot.api import server
from ancilla_bot.core import conversation
from ancilla_bot.core.execution import AgentRuntime
from ancilla_bot.core.state import STATE


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("ANCILLA_CONVERSATION_DIR", str(tmp_path))
    monkeypatch.setattr(STATE, "shared_history", [])
    monkeypatch.setattr(conversation, "_max_history_chars", lambda: 100000)
    monkeypatch.setattr(conversation, "_run_compress_with_lock", lambda *a: None)
    monkeypatch.setattr(conversation, "_ended", set())


def test_channel_becomes_run_source(isolated, monkeypatch):
    seen = {}

    def fake_loop(text, history, **kw):
        seen.update(kw)
        return "ok", None

    monkeypatch.setattr(conversation, "run_agent_loop_with_tools", fake_loop)
    assert conversation.handle_chat("hi", channel="discord", runtime=AgentRuntime()).text == "ok"
    assert seen["source"] == "discord"


def test_companion_not_selectable_via_http():
    seen = []
    srv = server.make_server("127.0.0.1", 0, lambda m, i, channel="api": seen.append(channel) or "")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        httpx.post(f"http://127.0.0.1:{srv.server_address[1]}/chat", json={"message": "hi", "channel": "companion"})
    finally:
        srv.shutdown()
    assert seen == ["api"]


def test_unknown_channel_raises(isolated):
    with pytest.raises(ValueError):
        conversation.handle_chat("hi", channel="mcp")


@pytest.mark.parametrize("body,expected", [({}, "api"), ({"channel": "bogus"}, "api"), ({"channel": "discord"}, "discord")])
def test_api_maps_channel(body, expected):
    seen = []
    srv = server.make_server("127.0.0.1", 0, lambda m, i, channel="api": seen.append(channel) or "")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        httpx.post(f"http://127.0.0.1:{srv.server_address[1]}/chat", json={"message": "hi", **body})
    finally:
        srv.shutdown()
    assert seen == [expected]


def _capture_loop(monkeypatch, reply="ok", emotion=None):
    calls = []

    def fake_loop(text, history, **kw):
        calls.append((text, list(history), kw["source"]))
        return reply, emotion

    monkeypatch.setattr(conversation, "run_agent_loop_with_tools", fake_loop)
    return calls


def _chat(msg, channel):
    return conversation.handle_chat(msg, channel=channel, runtime=AgentRuntime())


def test_approval_commands_per_channel(isolated, monkeypatch):
    calls = _capture_loop(monkeypatch)
    handled = []
    from ancilla_bot.runtime import approval

    monkeypatch.setattr(approval, "try_handle_approval_command", lambda t, by="chat": handled.append(by) or "done")
    assert _chat("approve abc123", "companion").text == "ok"
    assert handled == [] and len(calls) == 1
    assert _chat("approve abc123", "api").text == "done"
    assert handled == ["api"] and len(calls) == 1


def test_end_phrase_injects_reset_note_once(isolated, monkeypatch, tmp_path):
    calls = _capture_loop(monkeypatch)
    r = _chat("ありがとう", "companion")
    assert r.end_conversation
    _chat("次の話", "companion")
    assert calls[1][1][-1] == {"role": "system", "content": conversation._RESET_PENDING_NOTE}
    _chat("さらに", "companion")
    assert all(m["role"] != "system" for m in calls[2][1])
    assert "前の会話セッション" not in (tmp_path / "active_history.jsonl").read_text(encoding="utf-8")


def test_text_channel_ignores_end_phrase(isolated, monkeypatch):
    _capture_loop(monkeypatch)
    assert not _chat("ありがとう", "api").end_conversation
    assert conversation._ended == set()


def test_end_marker_stripped_and_ends(isolated, monkeypatch):
    calls = _capture_loop(monkeypatch, reply="またね[END_CONVERSATION]", emotion="happy")
    r = _chat("hello", "companion")
    assert (r.text, r.emotion, r.end_conversation) == ("またね", "happy", True)
    _chat("next", "companion")
    assert calls[1][1][-1]["role"] == "system"


def test_marker_stripped_on_text_channel(isolated, monkeypatch):
    _capture_loop(monkeypatch, reply="bye[END_CONVERSATION]")
    r = _chat("hi", "api")
    assert r.text == "bye" and not r.end_conversation


def test_end_session_alone_injects_note(isolated, monkeypatch):
    calls = _capture_loop(monkeypatch)
    assert conversation.end_session() is False  # 履歴なし
    _chat("hi", "api")
    assert conversation.end_session() is True
    _chat("again", "api")
    assert calls[1][1][-1]["role"] == "system"


def test_voice_passes_last_12_but_saves_all(isolated, monkeypatch):
    calls = _capture_loop(monkeypatch)
    STATE.shared_history.extend({"role": "user" if i % 2 == 0 else "assistant", "content": f"m{i}"} for i in range(20))
    _chat("hi", "companion")
    assert [m["content"] for m in calls[0][1]] == [f"m{i}" for i in range(8, 20)]
    assert len(STATE.shared_history) == 22
    _chat("hi", "api")
    assert len(calls[1][1]) == 22


def test_companion_is_synchronous_with_emotion(isolated, monkeypatch):
    _capture_loop(monkeypatch, reply="やあ", emotion="joy")
    monkeypatch.setattr(AgentRuntime, "wait_first_reply", lambda *a: pytest.fail("detached"))
    r = _chat("hi", "companion")
    assert (r.text, r.emotion) == ("やあ", "joy")
