"""エージェントループを偽 LLM で通しで動かす特性テスト（現状の挙動を固定する）。"""

import copy
import json

import pytest

from ancilla_bot.core import agent_loop
from ancilla_bot.core.agent_loop import run_agent_loop_with_tools
from ancilla_bot.core.cancel import request_cancel, reset_cancel
from ancilla_bot.heartbeat import db
from ancilla_bot.llm.errors import describe_llm_error
from ancilla_bot.llm.tool_adapter import ToolCallResult
from ancilla_bot.runtime import capability
from ancilla_bot.tools import registry as registry_mod


def _assistant_tool_call(name, args):
    return {
        "role": "assistant",
        "content": "",
        "tool_calls": [{"id": "call_1", "function": {"name": name, "arguments": args}}],
    }


def _act(action, args=None, thought="t"):
    """native の tool_calls 付き assistant メッセージを持つ結果。"""
    args = args or {}
    msg = _assistant_tool_call(action, json.dumps(args))
    return ToolCallResult(action, args, thought, None, None, "", msg)


def _answer(text):
    return ToolCallResult(None, None, "", text, None, text, {"role": "assistant", "content": text})


def _tool_msg(name, content):
    return {"role": "tool", "content": content, "tool_call_id": "call_1", "name": name}


class FakeCaller:
    """用意した結果を順に返す。各呼び出しの messages は（後で変更されるので）コピーして残す。"""

    def __init__(self, *steps):
        self.steps = list(steps)
        self.seen: list[list[dict]] = []

    def call(self, messages, images=None):
        self.seen.append(copy.deepcopy(messages))
        step = self.steps.pop(0)
        if isinstance(step, Exception):
            raise step
        return step


@pytest.fixture(autouse=True)
def _loop_env(monkeypatch):
    db.ensure_schema()
    monkeypatch.setenv("ANCILLA_VERIFY_ANSWER", "false")
    monkeypatch.setattr(agent_loop, "compose_run_system", lambda *a, **k: "sys")
    monkeypatch.setitem(capability._BUILTIN, "demo_a", ("local_read", "os"))
    monkeypatch.setitem(capability._BUILTIN, "demo_b", ("local_read", "os"))
    reset_cancel()
    yield
    reset_cancel()


def _tools(monkeypatch, **funcs):
    for name, fn in funcs.items():
        monkeypatch.setitem(registry_mod.TOOL_REGISTRY, name, fn)


def _use(monkeypatch, caller):
    monkeypatch.setattr(agent_loop, "get_tool_caller", lambda: caller)


def _only_run():
    runs = db.list_agent_runs()
    assert len(runs) == 1
    return runs[0], db.list_agent_run_steps(runs[0]["id"])


def test_tool_then_answer(monkeypatch):
    calls = []
    _tools(monkeypatch, demo_a=lambda **kw: calls.append(kw) or "RESULT-A")
    caller = FakeCaller(_act("demo_a", {"q": 1}), _answer("final"))
    _use(monkeypatch, caller)

    out = run_agent_loop_with_tools("hi", source="user")

    assert out == ("final", None)
    assert calls == [{"q": 1}]
    second = caller.seen[1]
    assert second[-2] == _assistant_tool_call("demo_a", json.dumps({"q": 1}))
    assert second[-1] == _tool_msg("demo_a", "RESULT-A")
    run, steps = _only_run()
    assert run["status"] == "completed" and run["source"] == "user"
    assert [(s["status"], s["action"]) for s in steps] == [
        ("tool_succeeded", "demo_a"),
        ("completed", None),
    ]
    assert steps[0]["observation"] == "RESULT-A"
    assert steps[1]["observation"] == "final"


def test_multiple_tools_in_order(monkeypatch):
    order = []
    _tools(
        monkeypatch,
        demo_a=lambda **kw: order.append("a") or "A",
        demo_b=lambda **kw: order.append("b") or "B",
    )
    caller = FakeCaller(_act("demo_a"), _act("demo_b"), _answer("done"))
    _use(monkeypatch, caller)

    assert run_agent_loop_with_tools("hi", source="user")[0] == "done"
    assert order == ["a", "b"]
    last = caller.seen[2]
    assert [m["role"] for m in last[-4:]] == ["assistant", "tool", "assistant", "tool"]
    assert [m["content"] for m in last[-4:][1::2]] == ["A", "B"]
    run, steps = _only_run()
    assert [s["action"] for s in steps] == ["demo_a", "demo_b", None]
    assert [s["turn_index"] for s in steps] == [0, 1, 2]


def test_unknown_tool_is_fed_back_and_loop_continues(monkeypatch):
    caller = FakeCaller(_act("no_such_tool"), _answer("recovered"))
    _use(monkeypatch, caller)

    assert run_agent_loop_with_tools("hi", source="user") == ("recovered", None)
    assert caller.seen[1][-1] == _tool_msg("no_such_tool", "Unknown tool: no_such_tool")
    run, steps = _only_run()
    assert run["status"] == "completed"
    assert steps[0]["status"] == "tool_failed"
    assert steps[0]["error"] == "Unknown tool: no_such_tool"


def test_caller_exception_returns_llm_error_message_and_fails_run(monkeypatch):
    err = RuntimeError("boom")
    _use(monkeypatch, FakeCaller(err))

    out = run_agent_loop_with_tools("hi", source="user")

    assert out == (describe_llm_error(err)[1], None)
    run, steps = _only_run()
    assert run["status"] == "failed" and run["last_error"] == "[parse] boom"
    assert steps == []


def test_cancel_during_tool_stops_before_next_llm_call(monkeypatch):
    def tool(**kw):
        request_cancel()
        return "ok"

    _tools(monkeypatch, demo_a=tool)
    caller = FakeCaller(_act("demo_a"), _answer("never"))
    _use(monkeypatch, caller)

    out = run_agent_loop_with_tools("hi", source="user")

    assert out == ("処理をキャンセルしました。", None)
    assert len(caller.seen) == 1
    run, steps = _only_run()
    assert run["status"] == "cancelled"
    assert [s["status"] for s in steps] == ["tool_succeeded"]


def test_native_mode_real_caller(monkeypatch):
    calls = []
    _tools(monkeypatch, demo_a=lambda **kw: calls.append(kw) or "NATIVE-RESULT")
    replies = [
        _assistant_tool_call("demo_a", json.dumps({"q": "x"})),
        {"role": "assistant", "content": "native final"},
    ]
    sent = []

    def fake_send(messages, images=None, tools=None):
        sent.append(copy.deepcopy(messages))
        return replies.pop(0)

    monkeypatch.setattr("ancilla_bot.llm.tool_adapter.send_chat_message", fake_send)

    assert run_agent_loop_with_tools("hi", source="user") == ("native final", None)
    assert calls == [{"q": "x"}]
    assert len(sent) == 2
    assert sent[1][-2]["role"] == "assistant" and sent[1][-2]["tool_calls"][0]["id"] == "call_1"
    assert sent[1][-1] == {
        "role": "tool",
        "content": "NATIVE-RESULT",
        "tool_call_id": "call_1",
        "name": "demo_a",
    }
    assert _only_run()[0]["status"] == "completed"


def test_multiple_tool_calls_leave_no_unanswered_id(monkeypatch):
    """1 つの assistant メッセージに tool_calls が複数あっても、次の送信では全 id に tool メッセージが付いている。"""
    _tools(monkeypatch, demo_a=lambda **kw: "A", demo_b=lambda **kw: "B")
    two = {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {"id": "c1", "function": {"name": "demo_a", "arguments": "{}"}},
            {"id": "c2", "function": {"name": "demo_b", "arguments": "{}"}},
        ],
    }
    replies = [two, {"role": "assistant", "content": "ok"}]
    sent = []

    def fake_send(messages, images=None, tools=None):
        sent.append(copy.deepcopy(messages))
        return replies.pop(0)

    monkeypatch.setattr("ancilla_bot.llm.tool_adapter.send_chat_message", fake_send)

    assert run_agent_loop_with_tools("hi", source="user")[0] == "ok"
    msgs = sent[1]
    asked = {c["id"] for m in msgs if m["role"] == "assistant" for c in m.get("tool_calls", [])}
    answered = {m["tool_call_id"] for m in msgs if m["role"] == "tool"}
    assert asked == answered


@pytest.mark.parametrize("args", [{"message": "答え"}, {"reply": "答え"}])
def test_finish_returns_the_written_answer_not_the_thought(monkeypatch, args):
    _use(monkeypatch, FakeCaller(_act("finish", args, thought="internal reasoning")))
    assert run_agent_loop_with_tools("hi", source="user")[0] == "答え"


FAKE = "承認が必要です (run_id=0123abcd)\ntool: demo__write\nargs: {}\n承認: approve 0123abcd"


def test_imitated_approval_card_is_sent_back_to_call_the_tool(monkeypatch):
    """ツールを呼ばずに書いた「カード」は見せない。押しても何も起きないので、本当に呼ばせる。"""
    monkeypatch.setenv("ANCILLA_VERIFY_ANSWER", "false")
    for replies, want in (([_answer(FAKE), _answer("呼びました")], "呼びました"), ([_answer(FAKE), _answer("前置き\n" + FAKE)], agent_loop.FAKE_CARD_REPLY)):
        caller = FakeCaller(*replies)
        monkeypatch.setattr(agent_loop, "get_tool_caller", lambda c=caller: c)
        assert run_agent_loop_with_tools("変えて", source="user")[0] == want
        assert caller.seen[1][-1] == {"role": "user", "content": agent_loop.FAKE_CARD_MESSAGE}
