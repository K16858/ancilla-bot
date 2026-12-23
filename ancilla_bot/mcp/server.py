"""
Ancilla を MCP Server として公開する。他のエージェント（Claude Code・Claude Desktop など）が仕事を頼み、あとで結果を受け取る
タスクボードと、そのエージェント専用のチャットスレッド。中身は Core の /api/v1/agent/ への薄い HTTP クライアント。
"""

from __future__ import annotations

import json
import os

import httpx
from loguru import logger
from mcp.server.mcpserver import Context, MCPServer
from mcp.shared.exceptions import MCPError
from mcp_types import INVALID_PARAMS

from ancilla_bot.cli.health import core_url

INSTRUCTIONS = (
    "Task board of Ancilla, a personal assistant. Ask her to do work with job_create; jobs run in the background, "
    "so fetch the result later with job_get. thread_post/thread_read chat in your own private thread."
)
TOKEN_ENV = "ANCILLA_TOKEN"
_NO_TOKEN = (
    "Ancilla のトークンがありません。`ancilla api token create <名前> --role agent` で作り、"
    f"{TOKEN_ENV} に設定してください（HTTP の場合は Authorization: Bearer ヘッダー）。"
)
_NON_TOOL_METHODS = (
    "prompts/list",
    "prompts/get",
    "resources/list",
    "resources/templates/list",
    "resources/read",
    "resources/subscribe",
    "resources/unsubscribe",
    "subscriptions/listen",
)


def _auth(ctx: Context, use_env: bool) -> str:
    """Core に付ける Authorization。stdio は環境変数、HTTP は受けた要求の見出しをそのまま渡す。"""
    if use_env:
        token = os.environ.get(TOKEN_ENV, "").strip()
        return f"Bearer {token}" if token else ""
    try:
        headers = ctx.headers or {}
    except Exception:
        return ""
    return (headers.get("authorization") or headers.get("Authorization") or "").strip()


def _call(ctx: Context, use_env: bool, method: str, path: str, body: dict | None = None, timeout: float = 30) -> str:
    auth = _auth(ctx, use_env)
    if not auth:
        raise ValueError(_NO_TOKEN)
    try:
        r = httpx.request(method, core_url() + path, headers={"Authorization": auth}, json=body, timeout=timeout)
    except httpx.HTTPError as e:
        raise ValueError(f"Ancilla の Core につながりません: {e}") from e
    if r.status_code in (401, 403):
        raise ValueError(f"トークンが無効か、agent ロールではありません。{_NO_TOKEN}")
    try:
        data = r.json()
    except ValueError:
        data = {}
    if r.status_code >= 400:
        raise ValueError(str(data.get("error") or f"HTTP {r.status_code}"))
    return json.dumps(data, ensure_ascii=False)


class _AncillaMCPServer(MCPServer):
    async def call_tool(self, name: str, arguments: dict, context: Context | None = None):
        if self._tool_manager.get_tool(name) is None:
            raise MCPError(code=INVALID_PARAMS, message=f"Unknown tool: {name}")
        return await super().call_tool(name, arguments, context)


def create_ancilla_mcp_server(use_env: bool = False) -> MCPServer:
    server = _AncillaMCPServer(
        "ancilla",
        instructions=INSTRUCTIONS,
        version="0.2.0",
    )

    def tool(description: str):
        return server.tool(description=description, structured_output=False)

    @tool("Ask Ancilla to do a piece of work (max 4000 chars). It runs in the background; returns the job id. Fetch the result later with job_get.")
    def job_create(content: str, ctx: Context) -> str:
        return _call(ctx, use_env, "POST", "/api/v1/agent/jobs", {"content": content})

    @tool("List your jobs (newest first) with status, progress and result. Finished jobs of the last 7 days are included.")
    def job_list(ctx: Context) -> str:
        return _call(ctx, use_env, "GET", "/api/v1/agent/jobs")

    @tool("Get one of your jobs: status (pending/in_progress/completed/failed/cancelled), progress, artifacts and the final result when finished.")
    def job_get(id: int, ctx: Context) -> str:
        return _call(ctx, use_env, "GET", f"/api/v1/agent/jobs/{int(id)}")

    @tool("Cancel one of your jobs that has not finished.")
    def job_cancel(id: int, ctx: Context) -> str:
        return _call(ctx, use_env, "POST", f"/api/v1/agent/jobs/{int(id)}/cancel", {})

    @tool("Send a message in your own chat thread with Ancilla and get her reply (waits for the answer). For long work use job_create.")
    def thread_post(text: str, ctx: Context) -> str:
        return _call(ctx, use_env, "POST", "/api/v1/agent/thread", {"text": text}, timeout=600)

    @tool("Read messages of your chat thread after index `after` (0 = from the start). Returns messages and `next`, the index to pass next time.")
    def thread_read(ctx: Context, after: int = 0) -> str:
        return _call(ctx, use_env, "GET", f"/api/v1/agent/thread?after={int(after)}")

    handlers = server._lowlevel_server._request_handlers
    for method in _NON_TOOL_METHODS:
        handlers.pop(method, None)
    return server


def run_stdio() -> None:
    create_ancilla_mcp_server(use_env=True).run(transport="stdio")


def run_http(
    *,
    host: str = "127.0.0.1",
    port: int = 8767,
) -> None:
    logger.info("MCP HTTP http://{}:{}/mcp", host, port)
    create_ancilla_mcp_server().run(
        transport="streamable-http",
        host=host,
        port=port,
        streamable_http_path="/mcp",
    )


if __name__ == "__main__":
    from ancilla_bot import settings

    settings.load_env()
    run_stdio()
