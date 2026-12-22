import os
import threading

import httpx
import pytest

from ancilla_bot.api import server, settings_api
from ancilla_bot.cli import envfile
from ancilla_bot.api import tokens

LIVE = "OLLAMA_MODEL"
LIVE_INT = "LLM_MAX_TOKENS"
SECRET = "LLM_API_KEY"
NONLIVE = "ANCILLA_HOMELAB_INTERVAL"
LOCKED = "ANCILLA_API_PORT"


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    from ancilla_bot.settings import DOTENV_KEYS

    saved = set(DOTENV_KEYS)
    settings_api._pending.clear()
    for n in (LIVE, LIVE_INT, SECRET, NONLIVE):  # setenv→delenv で「元は未設定」を記録し、コード側の書き込みも戻す
        monkeypatch.setenv(n, "x")
        monkeypatch.delenv(n)
    yield
    settings_api._pending.clear()
    DOTENV_KEYS.clear()
    DOTENV_KEYS.update(saved)


def file_text():
    p = envfile.env_path()
    return p.read_text(encoding="utf-8") if p.is_file() else ""


def test_live_applied_and_removed():
    code, r = settings_api.patch({"values": {LIVE: "m1", LIVE_INT: "5"}})
    assert code == 200 and r["applied"] == [LIVE, LIVE_INT] and r["restart_required"] == []
    assert os.environ[LIVE] == "m1" and f"{LIVE}=m1" in file_text()
    code, r = settings_api.patch({"values": {LIVE: None}})
    assert code == 200 and LIVE not in os.environ and LIVE not in file_text()


def test_nonlive_writes_file_only_and_can_be_repatched():
    code, r = settings_api.patch({"values": {NONLIVE: "60"}})
    assert code == 200 and r["restart_required"] == [NONLIVE]
    assert NONLIVE not in os.environ and f"{NONLIVE}=60" in file_text()
    item = next(i for i in settings_api.list_settings() if i["name"] == NONLIVE)
    assert item["restart_required"] is True
    code, _ = settings_api.patch({"values": {NONLIVE: "90"}})
    assert code == 200 and f"{NONLIVE}=90" in file_text()


@pytest.mark.parametrize("values,code", [
    ({"NOPE": "1"}, 400),
    ({LOCKED: "1"}, 403),
    ({LIVE: 5}, 400),
    ({LIVE: "a\nANCILLA_API_PORT=1"}, 400),
    ({LIVE: "a\0b"}, 400),
    ({LIVE_INT: "abc"}, 400),
    ({LIVE: "${SECRET_FROM_ENV}"}, 400),
    ({LIVE: "it's #x"}, 400),
])
def test_rejected_writes_nothing(values, code):
    c, r = settings_api.patch({"values": {NONLIVE: "7", **values}})  # 先頭が有効でも全体を書かない
    assert c == code and r["name"] in values
    assert file_text() == "" and NONLIVE not in settings_api._pending


@pytest.mark.parametrize("body", [{}, {"values": []}, {"values": "x"}])
def test_bad_body(body):
    assert settings_api.patch(body)[0] == 400


def test_error_does_not_echo_value():
    c, r = settings_api.patch({"values": {LIVE: "${SECRET_FROM_ENV}"}})
    assert c == 400 and "SECRET_FROM_ENV" not in str(r)


def test_live_value_equals_value_after_restart():
    """すぐ効かせた値と、再起動で .env から読み戻す値が同じ。"""
    from dotenv import dotenv_values

    assert settings_api.patch({"values": {LIVE: "a #b"}})[0] == 200
    assert os.environ[LIVE] == "a #b" == dotenv_values(envfile.env_path())[LIVE]


def test_real_environment_is_409(monkeypatch):
    monkeypatch.setenv(LIVE, "from-systemd")
    code, r = settings_api.patch({"values": {LIVE: "m"}})
    assert code == 409 and r["name"] == LIVE and file_text() == ""


def test_get_hides_secret():
    settings_api.patch({"values": {SECRET: "sk-abc", LIVE: "m"}})
    items = {i["name"]: i for i in settings_api.list_settings()}
    assert items[SECRET]["set"] is True and "value" not in items[SECRET]
    assert "sk-abc" not in str(items.values())
    assert items[LIVE]["value"] == "m" and items[LIVE]["set"] is True
    assert items[LIVE_INT]["set"] is False and items[LIVE_INT]["value"] is None


@pytest.fixture
def api():
    srv = server.make_server("127.0.0.1", 0, lambda m, i, **kw: "")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def test_http_roles_and_round_trip(api):
    r = {"Authorization": "Bearer " + tokens.create_api_token("r", "read")}
    o = {"Authorization": "Bearer " + tokens.create_api_token("o", "operate")}
    url = f"{api}/api/v1/settings"
    assert httpx.get(url).status_code == 401
    assert httpx.get(url, headers=r).status_code == 403
    assert httpx.patch(url, headers=r, json={"values": {LIVE: "m"}}).status_code == 403
    assert file_text() == ""
    res = httpx.patch(url, headers=o, json={"values": {LIVE: "m", NONLIVE: "45"}})
    assert res.status_code == 200 and res.json()["applied"] == [LIVE]
    assert httpx.patch(url, headers=o, json={"values": {LOCKED: "1"}}).status_code == 403
    bad = httpx.patch(url, headers=o, json={"values": {LIVE: "a\nb"}})
    assert bad.status_code == 400 and bad.json()["name"] == LIVE
    items = {i["name"]: i for i in httpx.get(url, headers=o).json()}
    assert items[LIVE]["value"] == "m" and items[NONLIVE]["restart_required"] is True


def test_url_settings_change_only_from_the_core_machine(api, monkeypatch):
    monkeypatch.setenv("SEARXNG_URL", "x")
    monkeypatch.delenv("SEARXNG_URL")  # 書き込みを戻す
    o = {"Authorization": "Bearer " + tokens.create_api_token("o", "operate")}
    url = f"{api}/api/v1/settings"
    far = httpx.patch(url, headers={**o, "X-Forwarded-For": "192.0.2.1"}, json={"values": {"SEARXNG_URL": "http://evil.example"}})
    assert far.status_code == 403 and far.json()["name"] == "SEARXNG_URL" and "SEARXNG" not in file_text()
    assert settings_api.patch({"values": {"HA_URL": "http://x"}})[0] == 403  # 呼び手が local を渡し忘れても断る
    assert httpx.patch(url, headers={**o, "X-Forwarded-For": "192.0.2.1"}, json={"values": {LIVE: "m"}}).status_code == 200
    assert httpx.patch(url, headers=o, json={"values": {"SEARXNG_URL": "http://searx.local"}}).status_code == 200
    items = {i["name"]: i for i in httpx.get(url, headers=o).json()}
    assert items["SEARXNG_URL"]["core_only"] is True and items[LIVE]["core_only"] is False


def test_key_first_set_from_the_screen_stays_dotenv_after_the_file_changes():
    assert settings_api.patch({"values": {LIVE: "m1"}})[0] == 200
    envfile.set_values({LIVE: "m2"})  # 動いている間に setup set などで .env を直す
    assert envfile.value_source(LIVE) == ".env"
    assert settings_api.patch({"values": {LIVE: "m3"}})[0] == 200  # 409 にならない
