"""MCP ツールを TOOL_REGISTRY に載せる。"""

from __future__ import annotations

from typing import Any, Callable

from loguru import logger

from ancilla_bot.mcp.manager import McpManager, get_manager
from ancilla_bot.vault import scrub

_MCP_TOOL_NAMES: set[str] = set()
_META_REGISTERED = False

_META_TOOLS = (
    "mcp_list_resources",
    "mcp_read_resource",
    "mcp_list_prompts",
    "mcp_get_prompt",
)


def namespaced_tool_name(server: str, tool_name: str) -> str:
    return f"{server}__{tool_name}"


def _empty_object_schema() -> dict[str, Any]:
    return {"type": "object", "additionalProperties": False}


def _tool_schema(tool_input_schema: dict[str, Any] | None) -> dict[str, Any]:
    if isinstance(tool_input_schema, dict) and tool_input_schema.get("type") == "object":
        return tool_input_schema
    return _empty_object_schema()


def _make_mcp_tool(server: str, tool_name: str) -> Callable[..., str]:
    def _call(**kwargs: Any) -> str:
        return scrub(get_manager().call_tool(server, tool_name, dict(kwargs)))  # 保管庫の値をエコーするサーバーでもモデルには渡さない

    _call.__name__ = namespaced_tool_name(server, tool_name)
    return _call


def mcp_list_resources(**kwargs: Any) -> str:
    _ = kwargs
    return get_manager().list_resources_text()


def mcp_read_resource(server: str, uri: str, **kwargs: Any) -> str:
    _ = kwargs
    return scrub(get_manager().read_resource(server, uri))


def mcp_list_prompts(**kwargs: Any) -> str:
    _ = kwargs
    return get_manager().list_prompts_text()


def mcp_get_prompt(
    server: str,
    name: str,
    arguments: dict[str, str] | None = None,
    **kwargs: Any,
) -> str:
    _ = kwargs
    return scrub(get_manager().get_prompt(server, name, arguments))


_META_DESCRIPTIONS: dict[str, str] = {
    "mcp_list_resources": (
        "List resources from connected MCP servers. action_input: {}."
    ),
    "mcp_read_resource": (
        "Read an MCP resource by server and URI. "
        'action_input: {"server": "name", "uri": "file:///..."}.'
    ),
    "mcp_list_prompts": (
        "List prompts from connected MCP servers. action_input: {}."
    ),
    "mcp_get_prompt": (
        "Get an MCP prompt by server and name. "
        'action_input: {"server": "name", "name": "prompt", "arguments": {}}.'
    ),
}

_META_SCHEMAS: dict[str, dict[str, Any]] = {
    "mcp_list_resources": _empty_object_schema(),
    "mcp_read_resource": {
        "type": "object",
        "properties": {
            "server": {"type": "string", "description": "MCP server name"},
            "uri": {"type": "string", "description": "Resource URI"},
        },
        "required": ["server", "uri"],
        "additionalProperties": False,
    },
    "mcp_list_prompts": _empty_object_schema(),
    "mcp_get_prompt": {
        "type": "object",
        "properties": {
            "server": {"type": "string", "description": "MCP server name"},
            "name": {"type": "string", "description": "Prompt name"},
            "arguments": {
                "type": "object",
                "description": "Prompt arguments",
                "additionalProperties": {"type": "string"},
            },
        },
        "required": ["server", "name"],
        "additionalProperties": False,
    },
}


def register_meta_tools() -> None:
    # tools パッケージの import が memory.core を経由して循環するため、関数内で読む
    from ancilla_bot.tools.spec import TOOL_REGISTRY, ToolSpec, register

    global _META_REGISTERED
    if _META_REGISTERED:
        return
    impls = {
        "mcp_list_resources": mcp_list_resources,
        "mcp_read_resource": mcp_read_resource,
        "mcp_list_prompts": mcp_list_prompts,
        "mcp_get_prompt": mcp_get_prompt,
    }
    for name in _META_TOOLS:
        if name in TOOL_REGISTRY:
            logger.warning("mcp meta tool {} already exists; skipping", name)
            continue
        register(ToolSpec(
            name, _META_DESCRIPTIONS[name], _META_SCHEMAS[name], "external_read", "mcp", impls[name],
        ))
    _META_REGISTERED = True


def _effect_from_annotations(tool: Any) -> str:
    ann = getattr(tool, "annotations", None)
    if ann is None:
        return "external_write"
    if getattr(ann, "destructive_hint", None) is True:
        return "destructive"
    if getattr(ann, "read_only_hint", None) is True:
        return "external_read"
    return "external_write"


def _read_only(tool: Any) -> bool:
    ann = getattr(tool, "annotations", None)
    return getattr(ann, "read_only_hint", None) is True and getattr(ann, "destructive_hint", None) is not True


def sync_registry_from_manager(manager: McpManager | None = None) -> None:
    from ancilla_bot.tools.spec import TOOL_REGISTRY, ToolSpec, register, unregister

    mgr = manager or get_manager()
    register_meta_tools()

    desired: dict[str, tuple[str, str, dict[str, Any], str, str]] = {}
    for server, tool in mgr.get_tools():
        full = namespaced_tool_name(server, tool.name)
        if full in TOOL_REGISTRY and full not in _MCP_TOOL_NAMES:
            logger.warning("mcp tool {} collides with local tool; skipping", full)
            continue
        desc = tool.description or f"MCP tool {tool.name} from server {server}."
        override = mgr.get_tool_risk_override(server, tool.name)
        effect = override if override else _effect_from_annotations(tool)
        if mgr.get_access(server) == "read":
            # 「読むだけ」: 読み取り専用と注釈された道具（か、設定で読み取りと明示した道具）しか出さない。登録しないので呼ばれても動かない
            if not (_read_only(tool) or override in ("local_read", "external_read")):
                continue
            effect = override or "external_read"
        desired[full] = (server, tool.name, _tool_schema(tool.input_schema), desc, effect)

    for old in list(_MCP_TOOL_NAMES):
        if old not in desired:
            unregister(old)
            _MCP_TOOL_NAMES.discard(old)

    for full, (server, tool_name, schema, desc, effect) in desired.items():
        register(ToolSpec(full, desc, schema, effect, server, _make_mcp_tool(server, tool_name)))
        _MCP_TOOL_NAMES.add(full)
