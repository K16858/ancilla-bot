"""はじめにガイドの API: LLM 接続テスト・名前・onboarding の形・role。"""

import threading

import httpx
import pytest

from ancilla_bot.api import server, tokens
from ancilla_bot.cli import preflight
from ancilla_bot.cli.paths import get_workspace
from ancilla_bot.core import daemon
from ancilla_bot.heartbeat import db

KEY = "sk-secret-123"


@pytest.fixture
def api(monkeypatch):
    calls = []
    srv = server.make_server("127.0.0.1", 0, lambda m, i, **kw: "", start_loops_handler=lambda: calls.append(1) or len(calls) == 1)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", calls
    srv.shutdown()
    srv.server_close()


def h(role="operate"):
    return {"Authorization": f"Bearer {tokens.create_api_token('t-' + role, role)}"}


def test_llm_test_ok_and_failure(api, monkeypatch):
    url, calls = api
    monkeypatch.setenv("LLM_API_KEY", KEY)
    monkeypatch.setattr(preflight, "run_preflight", lambda: None)
    assert httpx.post(f"{url}/api/v1/llm/test", headers=h()).json() == {"ok": True, "loops_started": True}
    assert httpx.post(f"{url}/api/v1/llm/test", headers=h()).json() == {"ok": True, "loops_started": False}
    monkeypatch.setattr(preflight, "run_preflight", lambda: f"LLM inference failed: bad key {KEY}")
    r = httpx.post(f"{url}/api/v1/llm/test", headers=h()).json()
    assert r["ok"] is False and KEY not in r["error"] and "loops_started" not in r
    monkeypatch.setattr(preflight, "run_preflight", lambda: "endpoint unreachable: http://u:pw1@host:8080/v1?api_key=k2#f")
    r = httpx.post(f"{url}/api/v1/llm/test", headers=h()).json()
    assert "pw1" not in r["error"] and "k2" not in r["error"] and "http://***@host:8080/v1?***" in r["error"]
    assert len(calls) == 2  # 失敗では呼ばない


def test_start_loops_runs_once_under_concurrency(monkeypatch):
    started = []
    for n in ("fast_heartbeat_loop", "routine_loop", "job_loop", "idle_reflection_loop"):
        monkeypatch.setattr(daemon, n, lambda rt, stop, n=n: started.append(n))
    start, threads = daemon.make_start_loops(object(), threading.Event())
    results = []
    ts = [threading.Thread(target=lambda: results.append(start())) for _ in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    [t.join() for t in threads]
    assert sorted(results) == [False] * 7 + [True] and len(threads) == 4 and len(started) == 4


def test_name_upsert_replaces_and_updates_user_md(api):
    url, _ = api
    for name in ("  Alice ", "Bob"):
        r = httpx.put(f"{url}/api/v1/profile/name", headers=h(), json={"name": name})
        assert r.status_code == 200 and r.json() == {"name": name.strip()}
    names = [m for m in db.list_active_memories(kind="profile") if m["subject"] == "name"]
    assert [m["content"] for m in names] == ["Bob"]
    md = (get_workspace() / "USER.md").read_text(encoding="utf-8")
    assert "Bob" in md and "Alice" not in md
    assert httpx.get(f"{url}/api/v1/onboarding", headers=h()).json()["name"] == "Bob"


@pytest.mark.parametrize("body", [{}, {"name": "  "}, {"name": "x" * 41}, {"name": 5}])
def test_name_validation(api, body):
    url, _ = api
    assert httpx.put(f"{url}/api/v1/profile/name", headers=h(), json=body).status_code == 400


def test_onboarding_shape_has_no_secrets(api, monkeypatch):
    url, _ = api
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("LLM_BASE_URL", "http://llm.invalid")
    monkeypatch.setenv("LLM_MODEL", "m")
    monkeypatch.setenv("LLM_API_KEY", KEY)
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "dtok")
    monkeypatch.setenv("DISCORD_OWNER_ID", "1")
    monkeypatch.delenv("SLACK_BOT_TOKEN", raising=False)
    r = httpx.get(f"{url}/api/v1/onboarding", headers=h())
    body = r.json()
    assert set(body) == {"llm", "name", "approval_mode", "channels"}
    assert body["llm"] == {"provider": "openai", "configured": True}
    assert body["channels"] == {"discord": True, "slack": False}
    assert KEY not in r.text and "dtok" not in r.text


def test_read_role_forbidden(api):
    url, calls = api
    assert httpx.get(f"{url}/api/v1/onboarding", headers=h("read")).status_code == 403
    assert httpx.post(f"{url}/api/v1/llm/test", headers=h("read")).status_code == 403
    assert httpx.put(f"{url}/api/v1/profile/name", headers=h("read"), json={"name": "a"}).status_code == 403
    assert not calls
