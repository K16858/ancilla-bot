"""
ツール呼び出しモード切り替え（Ollama / OpenAI 互換の native tools）
"""

from __future__ import annotations

import json
from typing import Any, NamedTuple

from ancilla_bot.llm.client import send_chat_message
from ancilla_bot.tools.registry import TOOL_DESCRIPTIONS, _short_tool_description
from ancilla_bot.tools.schemas import get_native_parameters


class ToolCallResult(NamedTuple):
    action: str | None
    action_input: dict[str, Any] | None
    thought: str
    final_answer: str | None
    emotion: str | None
    raw: str
    assistant_message: dict[str, Any] | None
    args_error: str | None = None  # 引数のJSONが読めなかったときの説明（ツールは実行しない）


def _native_assistant_message(message: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "role": "assistant",
        "content": message.get("content") or "",
    }
    tool_calls = message.get("tool_calls")
    if tool_calls:
        # 実行・応答するのは先頭の 1 件だけ。残すと未応答の tool_call id が残り、厳密なサーバーが 400 を返す
        out["tool_calls"] = tool_calls[:1]
    return out


def _build_native_tool_message(
    assistant_message: dict[str, Any],
    content: str,
) -> dict[str, Any]:
    tool_msg: dict[str, Any] = {"role": "tool", "content": content}
    tool_calls = assistant_message.get("tool_calls") or []
    if tool_calls:
        call_id = tool_calls[0].get("id")
        if call_id:
            tool_msg["tool_call_id"] = call_id
        name = (tool_calls[0].get("function") or {}).get("name")
        if name:
            tool_msg["name"] = name
    return tool_msg


# 完全なスキーマを最初から tools に載せるツール。空なら全ツールが名前＋1行説明だけ。
# 実測してから足す（足すと全ターンの先頭が増える）
# 測定（基準のモデル、UC-01 / AC-2 各10回）で、タイマーは引数の名前を外して1手増えることが多かったので、詳しく出す
ALWAYS_FULL_SCHEMA: frozenset[str] = frozenset({"timer_set", "timer_update"})

_LOOSE_PARAMETERS: dict[str, Any] = {"type": "object", "additionalProperties": True}


def _one_liner(desc: str) -> str:
    short = _short_tool_description(desc)
    first = short.split(". ", 1)[0].rstrip(".") + "."
    return first if len(first) <= 160 else first[:159] + "…"


def _build_ollama_tools() -> list[dict[str, Any]]:
    # 使える全ツールを名前順（固定）で返す。ほとんどは 1 行説明＋緩い引数スキーマだけで、
    # 完全なスキーマは tool_schema ツール（や引数エラー）が会話の末尾に足す。
    # 先頭を毎ターン同じに保ち、サーバーのプロンプトキャッシュを効かせるため。
    from ancilla_bot.runtime.capability import tool_available

    tools: list[dict[str, Any]] = []
    for name in sorted(TOOL_DESCRIPTIONS):
        desc = TOOL_DESCRIPTIONS[name]
        if not tool_available(name):
            continue
        short = _short_tool_description(desc) if name in ALWAYS_FULL_SCHEMA else _one_liner(desc)
        tools.append(
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": short[:1024],
                    "parameters": get_native_parameters(name) if name in ALWAYS_FULL_SCHEMA else _LOOSE_PARAMETERS,
                },
            }
        )
    return tools


def _native_message_to_result(message: dict[str, Any]) -> ToolCallResult:
    content = (message.get("content") or "").strip()
    thinking = (
        message.get("thinking")
        or message.get("reasoning_content")
        or message.get("reasoning")
        or ""
    )
    if isinstance(thinking, str):
        thinking = thinking.strip()
    else:
        thinking = str(thinking).strip()
    thought = thinking or content
    assistant_message = _native_assistant_message(message)
    tool_calls = message.get("tool_calls") or []
    if tool_calls:
        fn = (tool_calls[0].get("function") or {})
        name = fn.get("name")
        args_raw = fn.get("arguments") or "{}"
        args_error = None
        try:
            args = json.loads(args_raw) if isinstance(args_raw, str) else dict(args_raw)
            if not isinstance(args, dict):
                raise TypeError("not an object")
        except (json.JSONDecodeError, TypeError, ValueError):
            args, args_error = {}, "arguments are not a valid JSON object"
        return ToolCallResult(name, args, thought, None, None, content, assistant_message, args_error)
    return ToolCallResult(None, None, thought, content or None, None, content, assistant_message)


class NativeToolCaller:
    """Ollama tools= パラメータを使うモード。"""

    def call(
        self,
        messages: list[dict[str, Any]],
        *,
        images: list[str] | None = None,
    ) -> ToolCallResult:
        tools = _build_ollama_tools()
        message = send_chat_message(messages, images=images, tools=tools)
        return _native_message_to_result(message)


def get_tool_caller() -> NativeToolCaller:
    return NativeToolCaller()
