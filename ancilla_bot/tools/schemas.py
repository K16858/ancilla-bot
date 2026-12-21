"""
Native tool calling 用 JSON Schema（Ollama tools parameters）
"""

from __future__ import annotations

import json
from typing import Any

from ancilla_bot.tools.spec import TOOL_PARAMETERS

_EMPTY_OBJECT: dict[str, Any] = {
    "type": "object",
    "properties": {},
    "additionalProperties": False,
}


def _schema(
    properties: dict[str, Any],
    *,
    required: list[str] | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
    }
    if required:
        out["required"] = required
    return out


def get_native_parameters(tool_name: str) -> dict[str, Any]:
    return TOOL_PARAMETERS.get(tool_name, _EMPTY_OBJECT)


def describe_tool(tool_name: str) -> str:
    """1 ツールの完全な説明と JSON Schema。tool_schema の結果と、引数エラーに添える。"""
    from ancilla_bot.tools.spec import TOOL_DESCRIPTIONS

    schema = json.dumps(get_native_parameters(tool_name), ensure_ascii=False, separators=(",", ":"))
    return f"{tool_name}: {TOOL_DESCRIPTIONS.get(tool_name, '')}\nparameters: {schema}"
