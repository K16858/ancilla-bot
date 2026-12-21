"""コネクタ（MCP サーバー）の追加をエージェントが提案するツール。"""

from __future__ import annotations

from typing import Any

from ancilla_bot.tools.schemas import _schema
from ancilla_bot.tools.spec import ToolSpec, register


def connector_propose(
    name: str, transport: str, access: str, command: str | None = None,
    args: list[str] | None = None, url: str | None = None, **kwargs: Any,
) -> str:
    if kwargs:  # 資格情報（env / headers）は受けない
        return f"Error: unsupported fields {sorted(kwargs)}. Credentials cannot be set here; the user enters them in the WebUI on the Core machine."
    from ancilla_bot.api import connections_api

    body = {"name": name, "transport": transport, "access": access, "command": command, "args": args, "url": url}
    # privileged なので承認カードを通っている。stdio は許すが、秘密は受けない（local=False）
    status, out = connections_api.add_mcp(
        {k: v for k, v in body.items() if v is not None}, local=False, allow_stdio=True
    )
    if status != 200:
        return f"Error: {out['error']}"
    msg = f"Added connector '{name}' (access={access}). Tools: {', '.join(out['tools']) or 'none'}."
    if out.get("error"):
        msg += f" It failed to start: {out['error']}."
    if out["restart_required"]:
        msg += " It takes effect after Core restarts."
    return msg + " If it needs credentials (API keys etc.), ask the user to enter them in the WebUI Connections page on the Core machine."


register(ToolSpec(
    "connector_propose",
    "Propose adding an MCP connector (needs the user's approval; stdio runs a program on the host). "
    "access: 'read' offers only read-only tools, 'write' also offers tools that write/send. Never put secrets here.",
    _schema(
        {
            "name": {"type": "string", "description": "Lowercase id, e.g. 'github'"},
            "transport": {"type": "string", "enum": ["stdio", "http"]},
            "access": {"type": "string", "enum": ["read", "write"]},
            "command": {"type": "string", "description": "stdio: program to run"},
            "args": {"type": "array", "items": {"type": "string"}, "description": "stdio: arguments"},
            "url": {"type": "string", "description": "http: MCP endpoint URL"},
        },
        required=["name", "transport", "access"],
    ),
    "privileged", "connections",
    connector_propose,
))
