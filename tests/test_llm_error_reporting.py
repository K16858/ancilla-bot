import httpx
import pytest

from ancilla_bot.autonomy.heartbeat import is_agent_success
from ancilla_bot.core.agent_loop import run_agent_loop_with_tools
from ancilla_bot.heartbeat import db
from ancilla_bot.llm.errors import describe_llm_error


def _status(code: int, body: str = "") -> httpx.HTTPStatusError:
    req = httpx.Request("POST", "http://llm.invalid/v1/chat/completions")
    return httpx.HTTPStatusError("err", request=req, response=httpx.Response(code, text=body, request=req))


_ERRORS = [httpx.ConnectError("x"), httpx.ReadTimeout("x"), _status(401), _status(404), _status(500)]


@pytest.mark.parametrize("exc", _ERRORS)
def test_not_success(exc):
    assert not is_agent_success(describe_llm_error(exc)[1])


def test_agent_loop_returns_specific_message(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DEFAULT_CONVERSATION_DIR", tmp_path)
    db.ensure_schema()

    class FakeCaller:
        def call(self, messages, images=None):
            raise httpx.ConnectError("refused")

    monkeypatch.setattr("ancilla_bot.core.agent_loop.get_tool_caller", lambda: FakeCaller())
    monkeypatch.setattr("ancilla_bot.core.agent_loop.build_tools_system_prompt", lambda: "sys")
    monkeypatch.setattr("ancilla_bot.core.agent_loop.VERIFY_ANSWER", False)

    answer, _ = run_agent_loop_with_tools("hi")
    assert answer == describe_llm_error(httpx.ConnectError("x"))[1]
    assert "接続できません" in answer
