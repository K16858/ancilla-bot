import pytest

from ancilla_bot.core.run_context import run_source
from ancilla_bot.runtime import policy
from ancilla_bot.runtime.policy import ALLOW, DENY, REQUIRE_APPROVAL, check, decide, gated_call


def test_bash_denied_when_autonomous():
    token = run_source.set("heartbeat")
    try:
        decision = decide("bash")
        assert decision.verdict == DENY
        assert "denied" in (check("bash") or "")
    finally:
        run_source.reset(token)


def test_bash_requires_approval_when_interactive(monkeypatch):
    monkeypatch.delenv("ANCILLA_SANDBOX", raising=False)
    token = run_source.set("user")
    try:
        assert decide("bash").verdict == REQUIRE_APPROVAL
        assert check("bash") is not None
    finally:
        run_source.reset(token)


def test_bash_allowed_with_docker_sandbox(monkeypatch):
    monkeypatch.setenv("ANCILLA_SANDBOX", "docker")
    token = run_source.set("user")
    try:
        assert decide("bash").verdict == ALLOW
    finally:
        run_source.reset(token)


def test_unregistered_tool_denied():
    assert decide("no_such_tool").verdict == DENY


def test_persona_switch_does_not_lift_effect_gate(monkeypatch, tmp_path):
    from pathlib import Path

    from ancilla_bot.runtime import persona as persona_mod

    root = Path(__file__).resolve().parents[1]
    monkeypatch.setenv("ANCILLA_PERSONAS_DIR", str(root / "personas"))
    monkeypatch.setenv("ANCILLA_ACTIVE_PERSONA_PATH", str(tmp_path / "active_persona.txt"))
    monkeypatch.delenv("ANCILLA_SANDBOX", raising=False)
    persona_mod.end_temporary_persona()
    token = run_source.set("user")
    try:
        persona_mod.set_persona("general")
        assert decide("bash").verdict == REQUIRE_APPROVAL
        assert decide("trash_file").verdict == REQUIRE_APPROVAL
        run_source.set("heartbeat")
        assert decide("bash").verdict == DENY
    finally:
        persona_mod.end_temporary_persona()
        run_source.reset(token)


def test_read_tools_allowed_when_autonomous():
    token = run_source.set("idle_reflection")
    try:
        assert decide("web_search").verdict == ALLOW
        assert decide("read_file").verdict == ALLOW
        assert decide("manage_state").verdict == ALLOW
        assert decide("notify_user").verdict == ALLOW
    finally:
        run_source.reset(token)


def test_gated_call_deny_does_not_run_tool():
    token = run_source.set("heartbeat")
    called = {"n": 0}

    def boom(**kwargs):
        called["n"] += 1
        return "ran"

    try:
        status, result = gated_call("bash", boom, {"command": "echo hi"})
    finally:
        run_source.reset(token)
    assert status == "policy_denied"
    assert "denied" in result
    assert called["n"] == 0


def test_bash_denied_by_researcher_persona(monkeypatch, tmp_path):
    from ancilla_bot.runtime import persona as persona_mod
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    monkeypatch.setenv("ANCILLA_PERSONAS_DIR", str(root / "personas"))
    monkeypatch.setenv("ANCILLA_ACTIVE_PERSONA_PATH", str(tmp_path / "active_persona.txt"))
    persona_mod.end_temporary_persona()
    token = run_source.set("user")
    try:
        assert persona_mod.set_persona("researcher").startswith("Persona set to researcher")
        assert decide("bash").verdict == DENY
        assert decide("web_search").verdict == ALLOW
        assert decide("set_persona").verdict == ALLOW
        # researcher の「bash 拒否」が外れる切り替えは、ツールからは承認が要る（自律なら拒否）
        assert decide("set_persona", {"name": "developer"}).verdict == REQUIRE_APPROVAL
        assert decide("set_persona", {"name": "researcher"}).verdict == ALLOW
        hb = run_source.set("heartbeat")
        try:
            assert decide("set_persona", {"name": "developer"}).verdict == DENY
        finally:
            run_source.reset(hb)
        # 制限の無いペルソナから制限のあるペルソナへは、そのまま替えられる
        persona_mod.set_persona("general")
        assert decide("set_persona", {"name": "researcher"}).verdict == ALLOW
    finally:
        persona_mod.set_persona("general")
        persona_mod.end_temporary_persona()
        run_source.reset(token)


def test_persona_require_approval(tmp_path, monkeypatch):
    from ancilla_bot.runtime import persona as persona_mod
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    personas = tmp_path / "personas"
    (personas / "cautious").mkdir(parents=True)
    (personas / "general").mkdir(parents=True)
    (personas / "general" / "persona.yaml").write_text("name: general\n", encoding="utf-8")
    (personas / "cautious" / "persona.yaml").write_text(
        "name: cautious\ntools:\n  require_approval:\n    - notify_user\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("ANCILLA_PERSONAS_DIR", str(personas))
    monkeypatch.setenv("ANCILLA_ACTIVE_PERSONA_PATH", str(tmp_path / "active_persona.txt"))
    persona_mod.end_temporary_persona()
    token = run_source.set("user")
    try:
        assert persona_mod.set_persona("cautious").startswith("Persona set to cautious")
        assert decide("notify_user").verdict == REQUIRE_APPROVAL
        assert decide("web_search").verdict == ALLOW
    finally:
        persona_mod.set_persona("general")
        persona_mod.end_temporary_persona()
        run_source.reset(token)
        monkeypatch.setenv("ANCILLA_PERSONAS_DIR", str(root / "personas"))


def test_gated_call_require_approval(monkeypatch):
    monkeypatch.setitem(policy._MODE_TABLE["standard"], "local_write", REQUIRE_APPROVAL)
    token = run_source.set("user")
    called = {"n": 0}

    def boom(**kwargs):
        called["n"] += 1
        return "sent"

    try:
        status, result = gated_call("notify_user", boom, {"message": "hi", "intent": "inform"})
    finally:
        run_source.reset(token)
    assert status == "approval_pending"
    assert "requires approval" in result
    assert called["n"] == 0
    assert decide("notify_user").verdict == REQUIRE_APPROVAL


def test_external_write_requires_approval_interactive(monkeypatch):
    from ancilla_bot.runtime import capability as capability_mod
    from ancilla_bot.tools import registry as registry_mod

    monkeypatch.setitem(capability_mod._BUILTIN, "demo__write", ("external_write", "demo"))
    monkeypatch.setitem(registry_mod.TOOL_REGISTRY, "demo__write", lambda **kwargs: "ok")
    token = run_source.set("user")
    try:
        assert decide("demo__write").verdict == REQUIRE_APPROVAL
        assert decide("write_file").verdict == ALLOW
        assert decide("trash_file").verdict == REQUIRE_APPROVAL
    finally:
        run_source.reset(token)


def test_external_read_allowed_when_autonomous(monkeypatch):
    from ancilla_bot.runtime import capability as capability_mod
    from ancilla_bot.tools import registry as registry_mod

    monkeypatch.setitem(capability_mod._BUILTIN, "demo__search", ("external_read", "demo"))
    monkeypatch.setitem(registry_mod.TOOL_REGISTRY, "demo__search", lambda **kwargs: "ok")
    monkeypatch.setitem(registry_mod.TOOL_REGISTRY, "demo__unknown", lambda **kwargs: "ok")
    token = run_source.set("heartbeat")
    try:
        assert decide("demo__search").verdict == ALLOW
        assert decide("demo__unknown").verdict == DENY
        assert decide("trash_file").verdict == DENY
    finally:
        run_source.reset(token)


def _fake_cap(monkeypatch, effect):
    from ancilla_bot.runtime import capability as capability_mod
    from ancilla_bot.tools import registry as registry_mod

    monkeypatch.setitem(capability_mod._BUILTIN, "demo__x", (effect, "demo"))
    monkeypatch.setitem(registry_mod.TOOL_REGISTRY, "demo__x", lambda **kwargs: "ok")


_A, _W = REQUIRE_APPROVAL, ALLOW
_TABLE = {
    "external_write": (_A, _A, _W),
    "send": (_A, _A, _W),
    "destructive": (_A, _A, _W),
    "privileged": (_A, _A, _A),
    "local_write": (_W, _W, _W),
}


@pytest.mark.parametrize("mode_i,mode", list(enumerate(["careful", "standard", "auto"])))
@pytest.mark.parametrize("effect", list(_TABLE))
def test_mode_table_conversation(monkeypatch, effect, mode_i, mode):
    _fake_cap(monkeypatch, effect)
    monkeypatch.setenv("ANCILLA_APPROVAL_MODE", mode)
    token = run_source.set("user")
    try:
        assert decide("demo__x").verdict == _TABLE[effect][mode_i]
    finally:
        run_source.reset(token)


@pytest.mark.parametrize("mode", ["careful", "standard", "auto"])
@pytest.mark.parametrize("effect", ["external_write", "send", "destructive", "privileged"])
def test_mode_autonomous_unchanged(monkeypatch, effect, mode):
    _fake_cap(monkeypatch, effect)
    monkeypatch.setenv("ANCILLA_APPROVAL_MODE", mode)
    token = run_source.set("heartbeat")
    try:
        d = decide("demo__x")
        assert d.verdict == DENY
        assert "is denied for heartbeat" in d.message
    finally:
        run_source.reset(token)


def test_unknown_mode_is_careful_and_live(monkeypatch):
    _fake_cap(monkeypatch, "external_write")
    token = run_source.set("user")
    try:
        monkeypatch.setenv("ANCILLA_APPROVAL_MODE", " Bogus ")
        assert policy.approval_mode() == "careful"
        assert decide("demo__x").verdict == REQUIRE_APPROVAL
        monkeypatch.setenv("ANCILLA_APPROVAL_MODE", " AUTO ")
        assert policy.approval_mode() == "auto"
        assert decide("demo__x").verdict == ALLOW
        monkeypatch.setenv("ANCILLA_APPROVAL_MODE", "standard")
        assert decide("demo__x").verdict == REQUIRE_APPROVAL
    finally:
        run_source.reset(token)


def test_persona_require_approval_wins_in_auto(monkeypatch):
    _fake_cap(monkeypatch, "external_write")
    monkeypatch.setenv("ANCILLA_APPROVAL_MODE", "auto")
    monkeypatch.setattr(
        "ancilla_bot.runtime.persona.tool_requires_approval_by_persona", lambda n: n == "demo__x"
    )
    token = run_source.set("user")
    try:
        assert decide("demo__x").verdict == REQUIRE_APPROVAL
    finally:
        run_source.reset(token)
