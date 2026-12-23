import threading
from datetime import datetime, timedelta

import httpx
import pytest

from ancilla_bot.api import server, tokens


@pytest.fixture(autouse=True)
def reset_fails():
    server._login_fails = 0
    yield
    server._login_fails = 0


@pytest.fixture
def api():
    srv = server.make_server("127.0.0.1", 0, lambda m, i, **kw: "")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def login(api, code):
    return httpx.post(f"{api}/api/v1/login", json={"code": code})


def test_code_works_once_with_role_and_name(api):
    code = tokens.create_login_code("tablet", "read")
    assert len(code) == 9 and code[4] == "-"
    r = login(api, code)
    assert r.status_code == 200 and r.json()["name"] == "tablet" and r.json()["role"] == "read"
    assert tokens.verify_api_token_info(r.json()["token"]) == ("tablet", "read")
    assert login(api, code).status_code == 401


def test_normalized_and_expired(api):
    code = tokens.create_login_code("a", "operate")
    assert login(api, code.lower().replace("-", "")).status_code == 200
    code = tokens.create_login_code("b", "operate")
    with tokens._conn() as c:
        c.execute("UPDATE login_codes SET expires_at=?", ((datetime.now() - timedelta(seconds=1)).isoformat(timespec="seconds"),))
    assert login(api, code).status_code == 401


def test_refuses_name_with_active_token(api):
    tokens.create_api_token("taken", "read")
    with pytest.raises(ValueError):
        tokens.create_login_code("taken", "read")
    o = {"Authorization": "Bearer " + tokens.create_api_token("o", "operate")}
    r = httpx.post(f"{api}/api/v1/connections/codes", headers=o, json={"role": "read", "name": "taken"})
    assert r.status_code == 400
    code = tokens.create_login_code("late", "read")
    tokens.create_api_token("late", "read")  # 発行のあとに同名のトークンができた
    assert tokens.redeem_login_code(code) is None


def test_ten_failures_void_pending_code(api):
    code = tokens.create_login_code("c", "read")
    codes = [login(api, "AAAA-AAAA").status_code for _ in range(10)]
    assert codes == [401] * 9 + [429]
    assert login(api, code).status_code == 401


def test_login_needs_no_token_and_caps_body(api):
    assert login(api, "AAAA-AAAA").status_code == 401
    assert httpx.post(f"{api}/api/v1/login", content=b"x" * 5000).status_code == 413


def test_issue_endpoint(api):
    o = {"Authorization": "Bearer " + tokens.create_api_token("o", "operate")}
    r_ = {"Authorization": "Bearer " + tokens.create_api_token("r", "read")}
    url = f"{api}/api/v1/connections/codes"
    r = httpx.post(url, headers=o, json={"role": "read"})
    assert r.status_code == 201 and r.json()["expires_in"] == 600 and r.json()["name"].startswith("device-")
    assert login(api, r.json()["code"]).status_code == 200
    assert httpx.post(url, headers={**o, "X-Forwarded-For": "192.0.2.1"}, json={"role": "read"}).status_code == 403
    assert httpx.post(url, headers=r_, json={"role": "read"}).status_code == 403
    assert httpx.post(url, json={"role": "read"}).status_code == 401
    assert httpx.post(url, headers=o, json={"role": "root"}).status_code == 400
