import httpx
import pytest

from ancilla_bot.cli import health
from ancilla_bot.llm import context_window


@pytest.fixture
def seen(monkeypatch):
    reqs: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        reqs.append(req)
        if req.url.path == "/props":
            return httpx.Response(404)
        return httpx.Response(200, json={"data": [{"id": "m", "meta": {"n_ctx": 4096}}]})

    real = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setenv("LLM_BASE_URL", "http://llm.invalid")
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    return reqs


@pytest.mark.parametrize("key,expected", [("secret", "Bearer secret"), ("", None)])
def test_models_requests_auth(seen, monkeypatch, key, expected):
    monkeypatch.setenv("LLM_API_KEY", key)
    assert health.openai_models() == ["m"]
    assert context_window.fetch_n_ctx() == 4096
    assert len(seen) == 3  # models, props, models
    assert all(r.headers.get("Authorization") == expected for r in seen)
