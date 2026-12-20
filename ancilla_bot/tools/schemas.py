"""
Native tool calling 用 JSON Schema（Ollama tools parameters）
"""

from __future__ import annotations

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
