"""
mcp.json 設定の読み込み。

ANCILLA_MCP_CONFIG が無ければ mcp.json。無ければ空。
command → stdio、url → Streamable HTTP。両方ある行はスキップ。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from loguru import logger

from ancilla_bot import settings

@dataclass(frozen=True)
class StdioServerConfig:
    name: str
    command: str
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    cwd: str | None = None
    tool_risks: dict[str, str] = field(default_factory=dict)
    access: str = "write"  # "read" = 読み取り専用の道具だけ出す


@dataclass(frozen=True)
class HttpServerConfig:
    name: str
    url: str
    headers: dict[str, str] = field(default_factory=dict)
    tool_risks: dict[str, str] = field(default_factory=dict)
    access: str = "write"


ServerConfig = StdioServerConfig | HttpServerConfig

_ALLOWED_TOOL_RISKS = frozenset(
    {
        "local_read",
        "local_write",
        "external_read",
        "external_write",
        "send",
        "destructive",
        "privileged",
    }
)


def _as_tool_risks(raw: Any, *, server: str) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        logger.warning("mcp server {!r}: tool_risks must be an object; ignoring", server)
        return {}
    out: dict[str, str] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not key.strip():
            continue
        risk = "" if value is None else str(value).strip()
        if risk not in _ALLOWED_TOOL_RISKS:
            logger.warning(
                "mcp server {!r}: tool_risks[{!r}]={!r} ignored",
                server,
                key,
                value,
            )
            continue
        out[key.strip()] = risk
    return out


def _as_access(raw: Any, *, server: str) -> str:
    if raw is None or raw == "write":
        return "write"
    if raw != "read":
        logger.warning("mcp server {!r}: access {!r} is not read/write; using read", server, raw)
    return "read"  # 分からない値は厳しい側


def _as_str_dict(raw: Any, *, field_name: str, server: str) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        logger.warning("mcp server {!r}: {} must be an object; ignoring", server, field_name)
        return {}
    out: dict[str, str] = {}
    for key, value in raw.items():
        if not isinstance(key, str):
            continue
        out[key] = "" if value is None else str(value)
    return out


def _parse_server(name: str, raw: Any) -> ServerConfig | None:
    if not isinstance(raw, dict):
        logger.warning("mcp server {!r}: expected object, got {}; skipping", name, type(raw).__name__)
        return None
    if raw.get("disabled") is True:
        return None
    command = raw.get("command")
    url = raw.get("url")
    has_command = isinstance(command, str) and bool(command.strip())
    has_url = isinstance(url, str) and bool(url.strip())
    if has_command and has_url:
        logger.warning("mcp server {!r}: both command and url set; skipping", name)
        return None
    if has_command:
        args_raw = raw.get("args") or []
        if not isinstance(args_raw, list):
            logger.warning("mcp server {!r}: args must be a list; skipping", name)
            return None
        args = [str(a) for a in args_raw]
        cwd = raw.get("cwd")
        cwd_str = str(cwd).strip() if isinstance(cwd, str) and cwd.strip() else None
        return StdioServerConfig(
            name=name,
            command=command.strip(),
            args=args,
            env=_as_str_dict(raw.get("env"), field_name="env", server=name),
            cwd=cwd_str,
            tool_risks=_as_tool_risks(raw.get("tool_risks"), server=name),
            access=_as_access(raw.get("access"), server=name),
        )
    if has_url:
        return HttpServerConfig(
            name=name,
            url=url.strip(),
            headers=_as_str_dict(raw.get("headers"), field_name="headers", server=name),
            tool_risks=_as_tool_risks(raw.get("tool_risks"), server=name),
            access=_as_access(raw.get("access"), server=name),
        )
    logger.warning("mcp server {!r}: need command or url; skipping", name)
    return None


def load_mcp_config(path: Path | None = None) -> list[ServerConfig]:
    config_path = path if path is not None else Path(settings.get("ANCILLA_MCP_CONFIG"))
    if not config_path.is_file():
        return []
    try:
        data = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("mcp config {}: failed to load: {}", config_path, exc)
        return []
    if not isinstance(data, dict):
        logger.warning("mcp config {}: root must be an object", config_path)
        return []
    servers_raw = data.get("mcpServers")
    if servers_raw is None:
        return []
    if not isinstance(servers_raw, dict):
        logger.warning("mcp config {}: mcpServers must be an object", config_path)
        return []
    servers: list[ServerConfig] = []
    for name, raw in servers_raw.items():
        key = str(name).strip()
        if not key:
            continue
        parsed = _parse_server(key, raw)
        if parsed is not None:
            servers.append(parsed)
    return servers
