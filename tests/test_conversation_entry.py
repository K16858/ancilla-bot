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


def test_channel_becomes_run_source(isolated, monkeypatch):
    seen = {}

    def fake_loop(text, history, **kw):
        seen.update(kw)
        return "ok", None

    monkeypatch.setattr(conversation, "run_agent_loop_with_tools", fake_loop)
    assert conversation.handle_chat("hi", channel="discord", runtime=AgentRuntime()) == "ok"
    assert seen["source"] == "discord"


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
