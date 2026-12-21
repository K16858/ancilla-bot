"""ツールは名前＋1行説明＋緩いスキーマで常に見せ、詳細は tool_schema / 引数エラーで末尾に足す。"""

import json

from ancilla_bot.llm import tool_adapter
from ancilla_bot.llm.tool_adapter import _build_ollama_tools
from ancilla_bot.runtime.capability import tool_available
from ancilla_bot.tools import registry as registry_mod
from ancilla_bot.tools.spec import TOOL_PARAMETERS, TOOL_REGISTRY
from ancilla_bot.tools.validate import invalid_args_message, validate_args


def test_tools_list_has_every_available_tool_with_loose_schema():
    tools = _build_ollama_tools()
    names = [t["function"]["name"] for t in tools]
    assert names == sorted(n for n in TOOL_REGISTRY if tool_available(n))
    assert "tool_schema" in names
    for t in tools:
        fn = t["function"]
        assert fn["description"] and "\n" not in fn["description"]
        if fn["name"] not in tool_adapter.ALWAYS_FULL_SCHEMA:
            assert fn["parameters"] == {"type": "object", "additionalProperties": True}


def test_tools_list_identical_after_tool_schema_call():
    before = json.dumps(_build_ollama_tools())
    out = TOOL_REGISTRY["tool_schema"](names=["timer_set"])
    assert json.dumps(_build_ollama_tools()) == before
    assert "timer_set" in out and json.dumps(TOOL_PARAMETERS["timer_set"], ensure_ascii=False, separators=(",", ":")) in out


def test_tool_schema_unknown_and_empty():
    assert "unknown tool" in TOOL_REGISTRY["tool_schema"](names=["nope"])
    assert TOOL_REGISTRY["tool_schema"](names=[]).startswith("Error")


def test_invalid_args_message_carries_schema():
    err = validate_args("timer_set", {})
    assert err
    msg = invalid_args_message("timer_set", err)
    assert "invalid arguments for timer_set" in msg and '"properties"' in msg


def test_system_prompt_does_not_duplicate_tools(monkeypatch):
    prompt = registry_mod.build_tools_system_prompt()
    assert "- timer_set:" not in prompt
    assert "capabilities:" not in prompt


def test_homelab_tools_hidden_without_config(tmp_path, monkeypatch):
    """homelab.yaml が無ければ、HomeLab のツールは LLM に見せない（呼んでも「未設定」と返すだけなので）。"""
    from ancilla_bot.runtime.capability import tool_available

    monkeypatch.setenv("ANCILLA_HOMELAB_CONFIG", str(tmp_path / "none.yaml"))
    assert not tool_available("homelab_get_status")
    (tmp_path / "none.yaml").write_text("hosts: []\n", encoding="utf-8")
    assert tool_available("homelab_get_status")
