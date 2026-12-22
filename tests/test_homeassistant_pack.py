import json
import threading

import httpx
import pytest

from ancilla_bot.autonomy import schedule
from ancilla_bot.core import events as core_events
from ancilla_bot.core.run_context import run_source
from ancilla_bot.homeassistant import events as hae
from ancilla_bot.homeassistant import tools as hat
from ancilla_bot.runtime import capability
from ancilla_bot.runtime.policy import REQUIRE_APPROVAL, decide

TOKEN = "SECRET-TOKEN-123"
URL = "http://ha.test:8123"


@pytest.fixture
def ha(monkeypatch):
    monkeypatch.setenv("HA_URL", URL + "/")
    monkeypatch.setenv("HA_TOKEN", TOKEN)
    calls = []

    def req(method, url, headers=None, json=None, timeout=None):
        calls.append((method, url, headers, json))
        return resp(calls)

    resp = lambda calls: None
    monkeypatch.setattr(httpx, "request", req)

    def set_resp(fn):
        nonlocal resp
        resp = fn

    return calls, set_resp


def R(status, body):
    return httpx.Response(status, json=body, request=httpx.Request("GET", URL))


STATES = [
    {"entity_id": "light.a", "state": "on", "last_changed": "t", "attributes": {"friendly_name": "A", "brightness": 200, "device_class": "x"}},
    {"entity_id": "sensor.t", "state": "21", "last_changed": "t", "attributes": {"unit_of_measurement": "C", "icon": "mdi:x"}},
    {"entity_id": "light.b", "state": "off", "last_changed": "t", "attributes": {}},
]


def test_availability_and_effects(monkeypatch):
    monkeypatch.delenv("HA_URL", raising=False)
    monkeypatch.delenv("HA_TOKEN", raising=False)
    assert capability.tool_available("ha_states") is False
    monkeypatch.setenv("HA_URL", URL)
    assert capability.tool_available("ha_call_service") is False
    monkeypatch.setenv("HA_TOKEN", TOKEN)
    assert capability.tool_available("ha_states") is True and capability.tool_available("ha_call_service") is True
    assert capability.effect_for("ha_states") == "external_read"
    assert capability.effect_for("ha_call_service") == "external_write"


def test_call_service_asks_in_conversation(monkeypatch):
    monkeypatch.setenv("ANCILLA_APPROVAL_MODE", "standard")
    tok = run_source.set("user")
    try:
        assert decide("ha_call_service").verdict == REQUIRE_APPROVAL
        assert decide("ha_states").verdict != REQUIRE_APPROVAL
    finally:
        run_source.reset(tok)


def test_states_filter_and_compact(ha):
    calls, set_resp = ha
    set_resp(lambda c: R(200, STATES))
    out = json.loads(hat.ha_states(domain="light"))
    assert [s["entity_id"] for s in out["states"]] == ["light.a", "light.b"]
    assert out["states"][0] == {"entity_id": "light.a", "state": "on", "last_changed": "t", "friendly_name": "A", "device_class": "x"}
    assert calls[0][:2] == ("GET", URL + "/api/states") and calls[0][2]["Authorization"] == f"Bearer {TOKEN}"
    assert "note" in json.loads(hat.ha_states(limit=1))
    assert "icon" not in hat.ha_states(domain="sensor")


def test_states_single_entity_and_validation(ha):
    calls, set_resp = ha
    set_resp(lambda c: R(200, STATES[0]))
    assert json.loads(hat.ha_states(entity_id="light.a"))["state"] == "on"
    assert calls[0][1] == URL + "/api/states/light.a"
    assert hat.ha_states(entity_id="../x").startswith("Error")
    assert hat.ha_states(domain="a/b").startswith("Error")
    assert len(calls) == 1


def test_call_service(ha):
    calls, set_resp = ha
    set_resp(lambda c: R(200, [STATES[0]]))
    out = json.loads(hat.ha_call_service("light", "turn_on", "light.a", {"brightness_pct": 50}))
    assert out["changed"][0]["entity_id"] == "light.a"
    m, url, h, body = calls[0]
    assert (m, url) == ("POST", URL + "/api/services/light/turn_on")
    assert body == {"brightness_pct": 50, "entity_id": "light.a"} and h["Authorization"] == f"Bearer {TOKEN}"
    for d, s in (("Light", "x"), ("light", "../x"), ("light/", "x"), ("", "x")):
        assert hat.ha_call_service(d, s).startswith("Error")
    assert hat.ha_call_service("light", "turn_on", data="x").startswith("Error")
    assert len(calls) == 1


@pytest.mark.parametrize("make", [
    lambda: R(401, {}), lambda: R(404, {}), lambda: R(500, {}),
    lambda: (_ for _ in ()).throw(httpx.ConnectError(f"{URL} {TOKEN}")),
    lambda: (_ for _ in ()).throw(httpx.ReadTimeout(f"{URL} {TOKEN}")),
])
def test_errors_hide_token(ha, make):
    _, set_resp = ha
    set_resp(lambda c: make())
    for r in (hat.ha_states(), hat.ha_call_service("light", "turn_on")):
        assert r.startswith("Error") and TOKEN not in r and "ha.test" not in r


def test_401_mentions_token(ha):
    _, set_resp = ha
    set_resp(lambda c: R(401, {}))
    assert "HA_TOKEN" in hat.ha_states()


def change(eid, old, new, attrs=None):
    return {"type": "event", "event": {"data": {
        "entity_id": eid,
        "old_state": None if old is None else {"state": old},
        "new_state": {"state": new, "attributes": attrs or {}},
    }}}


def test_handshake():
    assert hae.handle_message({"type": "auth_required"}, TOKEN, []) == ([{"type": "auth", "access_token": TOKEN}], [])
    (sub,), evs = hae.handle_message({"type": "auth_ok"}, TOKEN, [])
    assert sub["type"] == "subscribe_events" and sub["event_type"] == "state_changed" and evs == []
    with pytest.raises(hae.AuthError):
        hae.handle_message({"type": "auth_invalid"}, TOKEN, [])
    assert hae.handle_message({"type": "result", "id": 1}, TOKEN, []) == ([], [])


def test_matching_and_state_change_only():
    pats = ["binary_sensor.front", "binary_sensor.*_door"]
    _, (e,) = hae.handle_message(change("binary_sensor.front", "off", "on", {"friendly_name": "Front"}), TOKEN, pats)
    assert e == {"kind": "homeassistant.state_changed", "source": "homeassistant", "subject": "binary_sensor.front",
                 "payload": {"from": "off", "to": "on", "friendly_name": "Front"}}
    assert len(hae.handle_message(change("binary_sensor.back_door", "on", "off"), TOKEN, pats)[1]) == 1
    assert hae.handle_message(change("binary_sensor.front", "on", "on", {"x": 1}), TOKEN, pats)[1] == []  # 属性だけ
    assert hae.handle_message(change("light.a", "off", "on"), TOKEN, pats)[1] == []
    assert hae.handle_message(change("binary_sensor.front", "off", "on"), TOKEN, [])[1] == []
    assert hae.handle_message(change("binary_sensor.new", None, "on"), TOKEN, ["binary_sensor.new"])[1][0]["payload"]["from"] == ""


def test_patterns_and_ws_url(monkeypatch):
    monkeypatch.setenv("HA_EVENT_ENTITIES", "a.b, c.*_d  e.f")
    assert hae.patterns() == ["a.b", "c.*_d", "e.f"]
    assert hae.ws_url("http://h:8123/") == "ws://h:8123/api/websocket"
    assert hae.ws_url("https://h") == "wss://h/api/websocket"


def test_services_start_only_when_configured(monkeypatch):
    from ancilla_bot.homeassistant.pack import PACK

    for k in ("HA_URL", "HA_TOKEN", "HA_EVENT_ENTITIES"):
        monkeypatch.delenv(k, raising=False)
    stop = threading.Event()
    assert PACK.start_services(None, stop) == []
    monkeypatch.setattr(hae, "run_event_loop", lambda s: None)
    monkeypatch.setenv("HA_URL", URL)
    monkeypatch.setenv("HA_TOKEN", TOKEN)
    assert PACK.start_services(None, stop) == []
    monkeypatch.setenv("HA_EVENT_ENTITIES", "light.a")
    (t,) = PACK.start_services(None, stop)
    t.join(2)


def test_loop_reconnects_and_stops(monkeypatch):
    stop = threading.Event()
    n = []

    def boom(s):
        n.append(1)
        if len(n) == 2:
            stop.set()
        raise OSError(f"{URL} {TOKEN}")

    monkeypatch.setattr(hae, "_session", boom)
    waits = []
    monkeypatch.setattr(stop, "wait", lambda d: waits.append(d))
    hae.run_event_loop(stop)
    assert len(n) == 2 and waits == [5.0, 10.0]


def test_routine_events_include_pack_entries(ha, monkeypatch, tmp_path):
    (tmp_path / "homelab.yaml").write_text("", encoding="utf-8")
    monkeypatch.setenv("ANCILLA_HOMELAB_PATH", str(tmp_path / "homelab.yaml"))
    assert "homeassistant.state_changed" not in core_events.routine_events()  # 接続だけでは出ない（監視対象が要る）
    monkeypatch.setenv("HA_EVENT_ENTITIES", "light.a")
    ev = core_events.routine_events()
    assert {"timer.fired", "homelab.incident", "homeassistant.state_changed"} <= set(ev)
    assert schedule.validate({"kind": "event", "event": "homeassistant.state_changed", "match": "door"})["event"] == "homeassistant.state_changed"
    with pytest.raises(ValueError):
        schedule.validate({"kind": "event", "event": "nope.x"})
