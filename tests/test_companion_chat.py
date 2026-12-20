from __future__ import annotations

import pytest

from ancilla_bot.core import conversation
from ancilla_bot.core.execution import AgentRuntime, ConversationBusy
from ancilla_bot.core.state import STATE
from ancilla_bot.memory.conversation_store import load_active_history


@pytest.fixture
def seen(tmp_path, monkeypatch):
    monkeypatch.setenv("ANCILLA_CONVERSATION_DIR", str(tmp_path))
    monkeypatch.setattr(STATE, "shared_history", [])
    monkeypatch.setattr(conversation, "_max_history_chars", lambda: 100000)
    monkeypatch.setattr(conversation, "_run_compress_with_lock", lambda *a: None)
    monkeypatch.setattr(conversation, "_ended", set())
    calls: list[tuple[str, list[dict[str, str]], dict]] = []

    def fake_loop(text, history, **kw):
        calls.append((text, [dict(m) for m in history], kw))
        return f"re:{text}", "happy"

    monkeypatch.setattr(conversation, "run_agent_loop_with_tools", fake_loop)
    return calls


def _notes(history):
    return [m for m in history if m["role"] == "system" and m["content"] == conversation._RESET_PENDING_NOTE]


def test_turn_lands_in_main_history_and_file_and_shape(seen):
    res = conversation.companion_chat("おはよう", session_id=" ipad ", runtime=AgentRuntime())
    assert res == {"reply": "re:おはよう", "emotion": "happy", "end_conversation": False, "session_id": "ipad"}
    assert seen[0][2]["source"] == "companion"
    expected = [{"role": "user", "content": "おはよう"}, {"role": "assistant", "content": "re:おはよう"}]
    assert [{"role": m["role"], "content": m["content"]} for m in STATE.shared_history] == expected
    assert [(m["role"], m["content"]) for m in load_active_history()] == [(m["role"], m["content"]) for m in expected]
    assert conversation.companion_chat("x", runtime=AgentRuntime())["session_id"] == "default"


def test_text_turn_sees_companion_turn(seen):
    conversation.companion_chat("voice", runtime=AgentRuntime())
    conversation.handle_chat("text", channel="api", runtime=AgentRuntime())
    assert [m["content"] for m in seen[1][1]] == ["voice", "re:voice"]


def test_reset_pending_injects_note_once(seen):
    conversation.companion_chat("a", runtime=AgentRuntime())
    conversation.companion_chat("b", reset_pending=True, runtime=AgentRuntime())
    conversation.companion_chat("c", runtime=AgentRuntime())
    assert not _notes(seen[0][1])
    assert len(_notes(seen[1][1])) == 1
    assert not _notes(seen[2][1])
    assert not _notes(STATE.shared_history)


def test_end_session_makes_next_turn_get_note(seen):
    assert conversation.end_session() is False  # 履歴が空
    conversation.companion_chat("a", runtime=AgentRuntime())
    assert conversation.end_session() is True
    conversation.companion_chat("b", runtime=AgentRuntime())
    assert len(_notes(seen[1][1])) == 1


def test_end_phrase_ends_conversation(seen):
    res = conversation.companion_chat("ありがとう。", runtime=AgentRuntime())
    assert res["end_conversation"] is True
    conversation.companion_chat("next", runtime=AgentRuntime())
    assert len(_notes(seen[1][1])) == 1


def test_busy_runtime_raises(seen):
    rt = AgentRuntime()
    rt.begin("interactive")
    with pytest.raises(ConversationBusy):
        conversation.companion_chat("hi", runtime=rt)
    assert seen == []


def test_empty_message_raises(seen):
    with pytest.raises(ValueError):
        conversation.companion_chat("   ", runtime=AgentRuntime())
    assert seen == []
