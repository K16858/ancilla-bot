"""引数の詳細を後から読むメタツール。結果は会話の末尾に付くので、先頭（プロンプトキャッシュ）は変わらない。"""

from __future__ import annotations

from typing import Any

from ancilla_bot.tools.schemas import _schema, describe_tool
from ancilla_bot.tools.spec import TOOL_REGISTRY, ToolSpec, register


def tool_schema(names: list[str] | str | None = None, **kwargs: Any) -> str:
    _ = kwargs
    if isinstance(names, str):
        names = [names]
    if not names:
        return "Error: names is required (list of tool names)."
    from ancilla_bot.runtime.capability import tool_available

    out = []
    for n in names[:10]:
        ok = isinstance(n, str) and n in TOOL_REGISTRY and tool_available(n)
        out.append(describe_tool(n) if ok else f"{n}: unknown tool")
    return "\n\n".join(out)


register(ToolSpec(
    "tool_schema",
    "Get the full description and parameter schema of tools by name. "
    "Call it before using a tool whose arguments you do not know.",
    _schema(
        {"names": {"type": "array", "items": {"type": "string"}, "description": "Tool names (max 10)"}},
        required=["names"],
    ),
    "local_read", "os",
    tool_schema,
))
