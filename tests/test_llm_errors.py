import httpx
import pytest

from ancilla_bot.llm.errors import LLM_ERROR_PREFIX, describe_llm_error


def _status(code: int, body: str = "") -> httpx.HTTPStatusError:
    req = httpx.Request("POST", "http://llm.invalid/v1/chat/completions")
    return httpx.HTTPStatusError("err", request=req, response=httpx.Response(code, text=body, request=req))


@pytest.mark.parametrize(
    "exc,kind",
    [
        (httpx.ConnectError("x"), "connect"),
        (httpx.ConnectTimeout("x"), "connect"),
        (ValueError("OpenAI 互換エンドポイントに接続できません: http://x"), "connect"),
        (httpx.ReadTimeout("x"), "timeout"),
        (_status(401), "auth"),
        (_status(403), "auth"),
        (_status(404), "model"),
        (_status(400, '{"error": "Unknown Model foo"}'), "model"),
        (_status(422, "model not found"), "model"),
        (_status(400, '{"error": "registry.ollama.ai/library/m does not support tools"}'), "tools"),
        (_status(500, "tools param requires --jinja flag"), "tools"),
        (_status(400, '"auto" tool choice requires --enable-auto-tool-choice'), "tools"),
        (_status(400, "model m does not support tools"), "tools"),
        (_status(400, "bad request"), "http"),
        (_status(500), "http"),
        (ValueError("bad json"), "parse"),
        (RuntimeError("x"), "parse"),
    ],
)
def test_kind_and_prefix(exc, kind):
    got, msg = describe_llm_error(exc)
    assert got == kind
    assert msg.startswith(LLM_ERROR_PREFIX) == (kind != "parse")


def test_parse_message_unchanged():
    assert describe_llm_error(RuntimeError("x"))[1] == "応答の解析に失敗しました。もう一度試してください。"


def test_http_message_has_status():
    assert "HTTP 500" in describe_llm_error(_status(500))[1]
