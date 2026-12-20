"""ツール引数のスキーマ検証。誤りはモデルへ返し、ツールは実行しない。"""

import copy
import json

import pytest

from ancilla_bot.core import agent_loop
from ancilla_bot.core.agent_loop import run_agent_loop_with_tools
from ancilla_bot.heartbeat import db
from ancilla_bot.llm.tool_adapter import ToolCallResult, _native_message_to_result
from ancilla_bot.tools import registry as registry_mod
from ancilla_bot.tools.validate import validate_args


def test_valid_args_pass():
    assert validate_args("timer_set", {"duration_sec": 180, "label": "x"}) is None
    assert validate_args("routine_create", {"title": "t", "prompt": "p", "kind": "daily", "weekdays": [1, 2]}) is None
    assert validate_args("manage_state", {"table": "reminders", "operation": "select", "payload": {"limit": 3}}) is None


def test_wrong_type_names_argument_and_does_not_coerce():
    assert "duration_sec" in validate_args("timer_set", {"duration_sec": "180"})
    assert "duration_sec" in validate_args("timer_set", {"duration_sec": True})
    assert "weekdays[1]" in validate_args(
        "routine_create", {"title": "t", "prompt": "p", "kind": "weekly", "weekdays": [1, "x"]}
    )
    assert "payload.limit" in validate_args(
        "manage_state", {"table": "reminders", "operation": "select", "payload": {"limit": "3"}}
    )


def test_null_for_optional_argument_is_treated_as_omitted():
    assert validate_args("timer_set", {"duration_sec": 180, "label": None}) is None
    assert "duration_sec" in validate_args("timer_set", {"duration_sec": None})


def test_number_accepts_int():
    assert validate_args("manage_state", {"table": "finances", "operation": "insert", "payload": {"amount": 3}}) is None


def test_missing_required_and_enum_and_extra_key():
    assert "duration_sec" in validate_args("timer_set", {})
    assert "kind" in validate_args("routine_create", {"title": "t", "prompt": "p", "kind": "hourly"})
    assert "bogus" in validate_args("timer_set", {"duration_sec": 1, "bogus": 1})


def test_no_schema_or_empty_schema_skips():
    assert validate_args("demo_not_registered", {"anything": 1}) is None
    assert validate_args("get_time", {"x": 1}) is None


def test_bad_json_arguments_flagged():
    r = _native_message_to_result(
        {"content": "", "tool_calls": [{"function": {"name": "timer_set", "arguments": "not-json"}}]}
    )
    assert r.action == "timer_set" and r.args_error
    ok = _native_message_to_result(
        {"content": "", "tool_calls": [{"function": {"name": "timer_set", "arguments": '{"duration_sec": 5}'}}]}
    )
    assert ok.args_error is None and ok.action_input == {"duration_sec": 5}


class _Caller:
    def __init__(self, *steps):
        self.steps = list(steps)
        self.seen = []

    def call(self, messages, images=None):
        self.seen.append(copy.deepcopy(messages))
        return self.steps.pop(0)


def _act(name, args, args_error=None):
    msg = {
        "role": "assistant",
        "content": "",
        "tool_calls": [{"id": "call_1", "function": {"name": name, "arguments": json.dumps(args)}}],
    }
    return ToolCallResult(name, args, "t", None, None, "", msg, args_error)


def _answer(text):
    return ToolCallResult(None, None, "", text, None, text, {"role": "assistant", "content": text})


@pytest.fixture
def loop(monkeypatch):
    db.ensure_schema()
    monkeypatch.setattr(agent_loop, "VERIFY_ANSWER", False)
    monkeypatch.setattr(agent_loop, "compose_run_system", lambda *a, **k: "sys")
    calls = []
    monkeypatch.setitem(registry_mod.TOOL_REGISTRY, "timer_set", lambda **kw: calls.append(kw) or "ok")
    failures = []
    monkeypatch.setattr("ancilla_bot.skills.evolution.note_tool_failure", lambda: failures.append(1))

    def run(*steps):
        caller = _Caller(*steps)
        monkeypatch.setattr(agent_loop, "get_tool_caller", lambda: caller)
        out = run_agent_loop_with_tools("hi", source="user")
        return out, caller, calls, failures

    return run


@pytest.mark.parametrize(
    "step, needle",
    [
        (_act("timer_set", {"duration_sec": "180"}), "duration_sec"),
        (_act("timer_set", {}), "duration_sec"),
        (_act("timer_set", {"duration_sec": 1, "bogus": 1}), "bogus"),
        (_act("timer_set", {}, args_error="arguments are not a valid JSON object"), "valid JSON"),
    ],
)
def test_invalid_args_returned_to_model_without_running(loop, step, needle):
    out, caller, calls, failures = loop(step, _answer("done"))
    assert out == ("done", None)
    assert calls == []
    assert failures == []
    fed = caller.seen[1][-1]
    assert fed["role"] == "tool" and fed["content"].startswith("Error: invalid arguments for timer_set")
    assert needle in fed["content"]
    run = db.list_agent_runs()[0]
    assert db.list_agent_run_steps(run["id"])[0]["status"] == "invalid_arguments"


def test_unknown_tool_not_run(loop):
    out, caller, calls, _ = loop(_act("no_such_tool", {}), _answer("done"))
    assert out == ("done", None) and calls == []
    assert "Unknown tool" in caller.seen[1][-1]["content"]


def test_valid_args_still_run(loop):
    out, _, calls, _ = loop(_act("timer_set", {"duration_sec": 5}), _answer("done"))
    assert calls == [{"duration_sec": 5}]


def test_approval_resume_validates_args(tmp_path, monkeypatch):
    from ancilla_bot.runtime.approval import approve_run, save_pending_approval

    monkeypatch.setattr(db, "DEFAULT_CONVERSATION_DIR", tmp_path)
    db.ensure_schema()
    calls = []
    monkeypatch.setitem(registry_mod.TOOL_REGISTRY, "write_file", lambda **kw: calls.append(kw) or "wrote")
    caller = _Caller(_answer("after"))
    monkeypatch.setattr(agent_loop, "get_tool_caller", lambda: caller)
    monkeypatch.setattr(agent_loop, "build_tools_system_prompt", lambda: "sys")
    monkeypatch.setattr(agent_loop, "VERIFY_ANSWER", False)

    db.create_agent_run("run-v", source="user", user_input="w")
    step_id = db.create_agent_run_step(
        "run-v", turn_index=0, status="approval_pending", action="write_file", action_input={}
    )
    asst = {
        "role": "assistant",
        "content": "",
        "tool_calls": [{"id": "call_9", "function": {"name": "write_file", "arguments": "{}"}}],
    }
    save_pending_approval(
        run_id="run-v", tool_name="write_file", args={"path": "a.md"}, turn_index=0, step_id=step_id,
        messages=[{"role": "user", "content": "w"}], assistant_message=asst, source="user",
    )
    approve_run("run-v")
    assert calls == []
    fed = caller.seen[0][-1]
    assert fed["role"] == "tool" and "content" in fed["content"] and "invalid arguments" in fed["content"]


def test_web_search_query_and_legacy_unknown(loop, monkeypatch):
    seen = []
    monkeypatch.setitem(registry_mod.TOOL_REGISTRY, "web_search", lambda **kw: seen.append(kw) or "hits")
    for args in ({"query": "ai news"}, {"unknown": "ai news"}):
        out, _, _, _ = loop(_act("web_search", args), _answer("done"))
        assert out == ("done", None)
    assert seen == [{"query": "ai news"}, {"query": "ai news"}]


def test_web_search_wrapper_uses_query(monkeypatch):
    from ancilla_bot.tools.defs import search as search_defs

    got = {}
    monkeypatch.setattr(search_defs, "web_search_impl", lambda query, max_results: got.update(q=query) or "r")
    assert registry_mod.TOOL_REGISTRY["web_search"](query=" x ", hypothesis="h") == "r"
    assert got == {"q": "x"}
    assert "query" in registry_mod.TOOL_REGISTRY["web_search"](query="").lower()
    assert validate_args("web_search", {"query": "x"}) is None
