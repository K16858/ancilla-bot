"""自律実行だけに効く、同じツール呼び出しの連続を止めるガードのテスト。"""

import pytest

from ancilla_bot.core import agent_loop
from ancilla_bot.core.agent_loop import run_agent_loop_with_tools
from ancilla_bot.core.cancel import reset_cancel
from ancilla_bot.heartbeat import db
from ancilla_bot.runtime import capability
from ancilla_bot.tools import registry as registry_mod

from tests.test_agent_loop_e2e import FakeCaller, _act, _answer, _only_run, _tools, _use

WARNING = agent_loop._REPEATED_CALL_WARNING


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    db.ensure_schema()
    monkeypatch.setattr(agent_loop, "VERIFY_ANSWER", False)
    monkeypatch.setattr(agent_loop, "compose_run_system", lambda *a, **k: "sys")
    monkeypatch.setitem(capability._BUILTIN, "demo_a", ("local_read", "os"))
    monkeypatch.setitem(capability._BUILTIN, "demo_b", ("local_read", "os"))
    monkeypatch.setattr(agent_loop, "send_chat", lambda *a, **k: "まとめ")
    reset_cancel()
    yield
    reset_cancel()


def test_autonomous_repeat_is_blocked_then_answer(monkeypatch):
    calls = []
    _tools(monkeypatch, demo_a=lambda **kw: calls.append(kw) or "R")
    caller = FakeCaller(_act("demo_a", {"q": 1}), _act("demo_a", {"q": 1}), _answer("done"))
    _use(monkeypatch, caller)

    assert run_agent_loop_with_tools("hi", source="routine")[0] == "done"
    assert calls == [{"q": 1}]
    assert caller.seen[2][-1] == {"role": "tool", "content": WARNING, "tool_call_id": "call_1", "name": "demo_a"}
    run, steps = _only_run()
    assert run["status"] == "completed"
    assert [s["status"] for s in steps] == ["tool_succeeded", "repeated_call", "completed"]


def test_second_repeat_forces_summary(monkeypatch):
    calls = []
    _tools(monkeypatch, demo_a=lambda **kw: calls.append(kw) or "R")
    _use(monkeypatch, FakeCaller(*[_act("demo_a", {"q": 1}) for _ in range(3)]))

    assert run_agent_loop_with_tools("hi", source="heartbeat") == ("まとめ", None)
    assert len(calls) == 1
    run, steps = _only_run()
    assert run["status"] == "repeated" and run["completed_at"]
    assert [s["status"] for s in steps] == ["tool_succeeded", "repeated_call", "repeated_call"]


def test_non_consecutive_repeat_allowed(monkeypatch):
    order = []
    _tools(
        monkeypatch,
        demo_a=lambda **kw: order.append("a") or "A",
        demo_b=lambda **kw: order.append("b") or "B",
    )
    _use(monkeypatch, FakeCaller(_act("demo_a"), _act("demo_b"), _act("demo_a"), _answer("ok")))

    assert run_agent_loop_with_tools("hi", source="idle_reflection")[0] == "ok"
    assert order == ["a", "b", "a"]


def test_different_args_allowed(monkeypatch):
    calls = []
    _tools(monkeypatch, demo_a=lambda **kw: calls.append(kw) or "R")
    _use(monkeypatch, FakeCaller(_act("demo_a", {"q": 1}), _act("demo_a", {"q": 2}), _answer("ok")))

    run_agent_loop_with_tools("hi", source="routine")
    assert calls == [{"q": 1}, {"q": 2}]


@pytest.mark.parametrize("source", ["user", "api"])
def test_conversation_repeat_unchanged(monkeypatch, source):
    calls = []
    _tools(monkeypatch, demo_a=lambda **kw: calls.append(kw) or "R")
    _use(monkeypatch, FakeCaller(*[_act("demo_a", {"q": 1}) for _ in range(3)], _answer("ok")))

    assert run_agent_loop_with_tools("hi", source=source)[0] == "ok"
    assert len(calls) == 3
