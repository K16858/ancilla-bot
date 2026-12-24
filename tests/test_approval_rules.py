import threading
from contextlib import contextmanager

import httpx
import pytest

from ancilla_bot.api import server
from ancilla_bot.core.run_context import mark_read_external, read_external, run_source, run_task_id
from ancilla_bot.heartbeat import db
from ancilla_bot.api import tokens
from ancilla_bot.runtime import rules
from ancilla_bot.runtime.policy import ALLOW, DENY, REQUIRE_APPROVAL, decide


def _cap(monkeypatch, effect, name="demo__x"):
    from ancilla_bot.runtime import capability as capability_mod
    from ancilla_bot.tools import registry as registry_mod

    monkeypatch.setitem(capability_mod._BUILTIN, name, (effect, "demo"))
    monkeypatch.setitem(registry_mod.TOOL_REGISTRY, name, lambda **kw: "ok")


@contextmanager
def run(source="user", task=None, external=False):
    t1, t2, t3 = run_source.set(source), run_task_id.set(task), read_external.set(external)
    try:
        yield
    finally:
        read_external.reset(t3)
        run_task_id.reset(t2)
        run_source.reset(t1)


def _mode(monkeypatch, mode):
    monkeypatch.setenv("ANCILLA_APPROVAL_MODE", mode)


def _bundled_id():
    return next(r["id"] for r in rules.list_rules() if r["created_by"] == "bundled")


def test_migration_seeds_bundled_rule():
    [r] = rules.list_rules()
    assert (r["target"], r["verdict"], r["created_by"]) == ("effect:privileged", "ask", "bundled")
    assert rules.list_permits() == []


def test_auto_privileged_bundled_rule_then_deleted(monkeypatch):
    _cap(monkeypatch, "privileged")
    _mode(monkeypatch, "auto")
    with run():
        assert decide("demo__x").verdict == REQUIRE_APPROVAL
    assert rules.delete_rule(_bundled_id())
    with run():
        assert decide("demo__x").verdict == ALLOW
    with run("heartbeat"):
        assert decide("demo__x").verdict == DENY
    with run(external=True):
        assert decide("demo__x").verdict == REQUIRE_APPROVAL


def test_deny_rule_beats_auto(monkeypatch):
    _cap(monkeypatch, "external_write")
    _mode(monkeypatch, "auto")
    rules.create_rule("demo__x", "deny")
    with run():
        assert decide("demo__x").verdict == DENY


def test_ask_rule_forces_approval_in_auto(monkeypatch):
    _cap(monkeypatch, "external_write")
    _mode(monkeypatch, "auto")
    rules.create_rule("effect:external_write", "ask")
    with run():
        assert decide("demo__x").verdict == REQUIRE_APPROVAL
    with run("job"):
        assert decide("demo__x").verdict == DENY


def test_allow_rule_eligibility(monkeypatch):
    _cap(monkeypatch, "external_write")
    _mode(monkeypatch, "standard")
    rules.create_rule("demo__x", "allow")
    with run():
        assert decide("demo__x").verdict == ALLOW
    with run("job", task=1):
        assert decide("demo__x").verdict == ALLOW
    for src in ("heartbeat", "idle_reflection", "event"):
        with run(src):
            assert decide("demo__x").verdict == DENY
    with run(external=True):
        assert decide("demo__x").verdict == REQUIRE_APPROVAL


def test_exact_tool_beats_effect_and_strictest_wins(monkeypatch):
    _cap(monkeypatch, "external_write")
    _mode(monkeypatch, "standard")
    rules.create_rule("effect:external_write", "deny")
    rules.create_rule("demo__x", "allow")
    with run():
        assert decide("demo__x").verdict == ALLOW
    rules.create_rule("demo__x", "ask")
    with run():
        assert decide("demo__x").verdict == REQUIRE_APPROVAL
    assert rules.match_rule("demo__x", "external_write")["verdict"] == "ask"


def test_permit_scope_expiry_and_limits(monkeypatch):
    _cap(monkeypatch, "external_write")
    _mode(monkeypatch, "standard")
    p = rules.create_permit("demo__x", "conversation", 1)
    with run():
        assert decide("demo__x").verdict == ALLOW
    with run(external=True):
        assert decide("demo__x").verdict == REQUIRE_APPROVAL
    with run("job", task=7):  # 別スコープ
        assert decide("demo__x").verdict == DENY
    rules.create_permit("demo__x", "task:7", 1)
    with run("job", task=7):
        assert decide("demo__x").verdict == ALLOW
    with run("job", task=8):
        assert decide("demo__x").verdict == DENY
    _mode(monkeypatch, "careful")
    with run():
        assert decide("demo__x").verdict == REQUIRE_APPROVAL
    _mode(monkeypatch, "standard")
    with db._conn() as c:
        c.execute("UPDATE approval_permits SET expires_at = '2000-01-01 00:00:00'")
    with run():
        assert decide("demo__x").verdict == REQUIRE_APPROVAL
    assert rules.list_permits() == [] and p["id"]


@pytest.mark.parametrize("effect", ["destructive", "send", "privileged"])
def test_permit_does_not_cover_other_effects(monkeypatch, effect):
    _cap(monkeypatch, effect)
    _mode(monkeypatch, "standard")
    rules.create_permit("demo__x", "conversation", 1)
    with run():
        assert decide("demo__x").verdict == REQUIRE_APPROVAL


def test_homelab_only_honours_deny_and_ask(monkeypatch):
    _mode(monkeypatch, "auto")
    monkeypatch.setattr("ancilla_bot.homelab.actions.llm_verdict", lambda *a: (REQUIRE_APPROVAL, "hook"))
    rules.create_rule("homelab_run_action", "allow")
    with run():
        assert decide("homelab_run_action", {"action": "a", "target": "t"}).verdict == REQUIRE_APPROVAL
    rules.create_rule("homelab_run_action", "deny")
    with run():
        assert decide("homelab_run_action", {"action": "a", "target": "t"}).verdict == DENY


def test_manage_state_cannot_touch_tables():
    from ancilla_bot.heartbeat import db as d

    assert "approval_rules" not in d.ALLOWED_TABLES and "approval_permits" not in d.ALLOWED_TABLES
    out = d.manage_state("approval_rules", "select")
    assert out.startswith("Error")


# --- API ---

@pytest.fixture
def api():
    srv = server.make_server("127.0.0.1", 0, lambda m, i, **kw: "")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def H(role="operate"):
    return {"Authorization": "Bearer " + tokens.create_api_token(f"t-{role}", role)}


def _audit():
    with db._conn() as c:
        return [r[0] for r in c.execute("SELECT args_summary FROM audit_log WHERE tool_name='approval_rules'")]


def test_api_roles_validation_crud(api, monkeypatch):
    _cap(monkeypatch, "external_write")
    url = f"{api}/api/v1/approval-rules"
    assert httpx.get(url, headers=H("read")).status_code == 200
    assert httpx.post(url, headers=H("read"), json={"target": "demo__x", "verdict": "allow"}).status_code == 403
    assert httpx.delete(f"{url}/1", headers=H("read")).status_code == 403
    o = H()
    for body in ({"target": "nope", "verdict": "allow"}, {"target": "effect:zzz", "verdict": "allow"},
                 {"target": "demo__x", "verdict": "maybe"}, {"verdict": "allow"},
                 {"target": "demo__x", "verdict": "allow", "note": 3}):
        r = httpx.post(url, headers=o, json=body)
        assert r.status_code == 400 and "nope" not in r.text and "maybe" not in r.text
    r = httpx.post(url, headers=o, json={"target": "demo__x", "verdict": "deny", "note": "n"})
    assert r.status_code == 201 and r.json()["created_by"] == "user"
    rid = r.json()["id"]
    assert rid in [x["id"] for x in httpx.get(url, headers=o).json()["rules"]]
    assert httpx.delete(f"{url}/{rid}", headers=o).status_code == 200
    assert httpx.delete(f"{url}/{rid}", headers=o).status_code == 404
    assert httpx.delete(f"{api}/api/v1/approval-permits/999", headers=o).status_code == 404
    assert _audit() == [f"create rule id={rid} target=demo__x verdict=deny",
                        f"delete rule id={rid} target=demo__x verdict=deny"]


def _pending(run_id, tool="demo__write"):
    from ancilla_bot.runtime.approval import save_pending_approval

    db.create_agent_run(run_id, source="user", user_input="x")
    sid = db.create_agent_run_step(run_id, turn_index=0, status="approval_pending", action=tool, action_input={})
    save_pending_approval(run_id=run_id, tool_name=tool, args={}, turn_index=0, step_id=sid,
                          messages=[{"role": "user", "content": "x"}], source="user")


@pytest.fixture
def tool(monkeypatch):
    from ancilla_bot.tools import registry

    monkeypatch.setitem(registry.TOOL_REGISTRY, "demo__write", lambda **kw: "wrote")
    monkeypatch.setattr("ancilla_bot.core.agent_loop._agent_loop_turns", lambda **kw: ("resumed", None))
    _cap(monkeypatch, "external_write", "demo__write")
    _mode(monkeypatch, "standard")


def _approve(api, run_id, body=None):
    return httpx.post(f"{api}/api/v1/approvals/{run_id}/approve", headers=H(), json=body, timeout=10)


def test_approve_remember_always(api, tool):
    _pending("r1")
    assert _approve(api, "r1", {"remember": "always"}).status_code == 200
    [r] = [x for x in rules.list_rules() if x["target"] == "demo__write"]
    assert r["verdict"] == "allow"
    assert f"create rule id={r['id']} target=demo__write verdict=allow" in _audit()


def test_approve_remember_task_permit(api, tool):
    _pending("r1")
    _pending("r2")
    job = db.create_user_task("job", "x", "2026-12-20 11:00:00")
    with db._conn() as c:
        c.execute("UPDATE agent_runs SET task_id = ? WHERE id = 'r2'", (job,))
    assert _approve(api, "r1", {"remember": "task", "hours": 2}).status_code == 200
    assert _approve(api, "r2", {"remember": "task", "hours": 2}).status_code == 200
    assert [p["scope"] for p in rules.list_permits()] == ["conversation", f"task:{job}"]
    assert any(a.startswith("create permit") for a in _audit())


@pytest.mark.parametrize("body", [{"remember": "task"}, {"remember": "task", "hours": 0},
                                  {"remember": "task", "hours": 169}, {"remember": "forever"}])
def test_approve_remember_invalid_does_not_approve(api, tool, body):
    _pending("r1")
    assert _approve(api, "r1", body).status_code == 400
    assert db.get_pending_approval("r1") is not None
    assert rules.list_permits() == [] and len(rules.list_rules()) == 1


def test_remember_not_applied_when_approval_fails(api, tool, monkeypatch):
    _pending("r1")
    monkeypatch.setattr("ancilla_bot.runtime.approval._expired", lambda p: True)
    assert _approve(api, "r1", {"remember": "always"}).status_code == 200
    assert len(rules.list_rules()) == 1


def test_privileged_allow_rule_never_reaches_autonomous_runs(monkeypatch):
    """bash を allow にしても、仕事やルーチン（自律）ではホストでの実行を通さない。会話だけ。"""
    _mode(monkeypatch, "standard")
    _cap(monkeypatch, "privileged", "demo__host")
    rules.create_rule("demo__host", "allow")
    with run("user"):
        assert decide("demo__host").verdict == ALLOW
    for src in ("job", "routine", "heartbeat"):
        with run(src, task=1):
            assert decide("demo__host").verdict == DENY


def test_remember_always_refused_for_privileged(api, monkeypatch):
    """ホストでの実行は、承認のときの「いつも許可」で常に許可にできない（承認もしない）。"""
    from ancilla_bot.tools import registry

    monkeypatch.setitem(registry.TOOL_REGISTRY, "demo__host", lambda **kw: "ran")
    _cap(monkeypatch, "privileged", "demo__host")
    _pending("rp", tool="demo__host")
    r = _approve(api, "rp", {"remember": "always"})
    assert r.status_code == 400
    assert not [x for x in rules.list_rules() if x["target"] == "demo__host"]
    assert db.get_pending_approval("rp") is not None  # 承認待ちのまま


def test_pending_remember_options_and_me_mode(api, tool, monkeypatch):
    _cap(monkeypatch, "privileged", "demo__host")
    _cap(monkeypatch, "external_write", "homelab_run_action")
    _cap(monkeypatch, "local_write", "demo__local")
    for i, t in enumerate(("demo__write", "demo__host", "homelab_run_action", "demo__local")):
        _pending(f"r{i}", tool=t)

    def opts():
        return {a["tool"]: (a["effect"], a["remember_options"])
                for a in httpx.get(f"{api}/api/v1/approvals", headers=H("read"), timeout=10).json()}

    assert opts() == {"demo__write": ("external_write", ["task", "always"]), "demo__host": ("privileged", []),
                      "homelab_run_action": ("external_write", []), "demo__local": ("local_write", ["always"])}
    _mode(monkeypatch, "careful")
    assert opts()["demo__write"][1] == ["always"]
    assert httpx.get(f"{api}/api/v1/me", headers=H("read"), timeout=10).json()["approval_mode"] == "careful"


@pytest.mark.parametrize("name", ["browser_click", "homelab_run_action", "agent_mail_send"])
def test_remember_refused_for_args_tools(api, monkeypatch, name):
    """引数や相手を見て判定するツールは、承認を記憶できない（承認もしない）。"""
    _cap(monkeypatch, "external_write", name)
    _pending("ra", tool=name)
    r = _approve(api, "ra", {"remember": "task", "hours": 2})
    assert r.status_code == 400
    assert db.get_pending_approval("ra") is not None and rules.list_permits() == []
