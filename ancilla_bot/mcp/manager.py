"""
MCP マネージャ: 専用 asyncio ループで ClientSession を維持する。
"""

from __future__ import annotations

import asyncio
import threading
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from typing import Any

from loguru import logger
from mcp import ClientSession, StdioServerParameters, types
from mcp.client.session import HANDSHAKE_PROTOCOL_VERSIONS
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

from ancilla_bot import settings
from ancilla_bot.mcp.config import (
    HttpServerConfig,
    ServerConfig,
    StdioServerConfig,
    load_mcp_config,
)
from ancilla_bot.mcp.results import (
    stringify_call_tool_result,
    stringify_prompt_result,
    stringify_resource_contents,
)


def _read_timeout() -> float:
    return settings.get("ANCILLA_MCP_TIMEOUT_SEC")


CLIENT_INFO = types.Implementation(name="ancilla-bot", version="0.1.0")


@dataclass
class ServerRuntime:
    name: str
    session: ClientSession
    capabilities: types.ServerCapabilities
    instructions: str | None = None
    tools: list[types.Tool] = field(default_factory=list)
    resources: list[types.Resource] = field(default_factory=list)
    prompts: list[types.Prompt] = field(default_factory=list)
    stop: asyncio.Event = field(default_factory=asyncio.Event)


class McpManager:
    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._servers: dict[str, ServerRuntime] = {}
        self._configs: dict[str, ServerConfig] = {}
        self._lock = threading.Lock()
        self._reload_lock = threading.Lock()  # reload 全体を1つずつにする（_serve の後始末が取る _lock とは別）
        self._started = False
        self._tasks: dict[str, Any] = {}  # name -> _serve の Future
        self._errors: dict[str, str] = {}  # 直近の接続失敗（成功したら消す）

    @property
    def started(self) -> bool:
        return self._started

    def start(self, configs: list[ServerConfig] | None = None) -> None:
        if self._started:
            return
        self.reload(configs)
        self._started = True

    def reload(self, configs: list[ServerConfig] | None = None) -> dict[str, str]:
        """設定に合わせてサーバーを入れ替える。外れた・設定が変わった・つながっていないものだけ止めて（起動し）直し、
        残りは動かしたまま。レジストリも同期する。戻り値は {名前: 接続できなかった理由}。"""
        with self._reload_lock:
            return self._reload(configs)

    def _reload(self, configs: list[ServerConfig] | None) -> dict[str, str]:
        from ancilla_bot.mcp.bridge import sync_registry_from_manager

        servers = configs if configs is not None else load_mcp_config()
        want = {s.name: s for s in servers}
        with self._lock:
            old = dict(self._configs)
            live = set(self._servers)
        stop = [n for n in old if n not in want or old[n] != want[n] or n not in live]
        begin = [want[n] for n in want if n not in old or n in stop]
        for n in stop:
            self._stop_one(n)
        with self._lock:
            self._configs = dict(want)
        dones = []
        if begin:
            self._ensure_loop()
            for cfg in begin:
                done = threading.Event()
                dones.append(done)
                self._errors.pop(cfg.name, None)
                self._tasks[cfg.name] = asyncio.run_coroutine_threadsafe(self._serve(cfg, done), self._loop)
        else:
            logger.info("mcp: no servers to start")
        for done in dones:
            if not done.wait(timeout=_read_timeout() + 60):
                logger.warning("mcp: start timed out waiting for servers")
                break
        sync_registry_from_manager(self)
        with self._lock:
            return {n: e for n, e in self._errors.items() if n in want}

    def _ensure_loop(self) -> None:
        if self._loop is not None:
            return
        self._ready.clear()
        self._thread = threading.Thread(target=self._thread_main, name="mcp-manager", daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout=_read_timeout() + 30):
            logger.warning("mcp: start timed out waiting for event loop")

    def _stop_one(self, name: str, timeout: float = 5.0) -> None:
        """1つ止めて、プロセス（stdio）が閉じるまで待つ。つながりきっていなければタスクごと捨てる。"""
        with self._lock:  # 閉じるのが遅くても、止めると決めた時点で道具の一覧から外す
            rt = self._servers.pop(name, None)
        fut = self._tasks.pop(name, None)
        if rt is not None:
            self._loop.call_soon_threadsafe(rt.stop.set)
        elif fut is not None:
            fut.cancel()
        if fut is not None:
            try:
                fut.result(timeout=timeout)
            except BaseException:  # noqa: BLE001 - 取り消し・接続失敗は _serve が記録済み
                pass

    def shutdown(self, timeout: float = 3.0) -> None:
        if self._loop is None:
            self._started = False
            return
        for name in list(self._tasks):
            self._stop_one(name, timeout=timeout)
        self._loop.call_soon_threadsafe(self._loop.stop)
        if self._thread is not None:
            self._thread.join(timeout=timeout)
        self._thread = None
        self._loop = None
        self._started = False
        with self._lock:
            self._servers.clear()
            self._configs.clear()

    def list_server_names(self) -> list[str]:
        with self._lock:
            return sorted(self._servers.keys())

    def get_instructions(self) -> dict[str, str]:
        with self._lock:
            return {
                name: rt.instructions
                for name, rt in self._servers.items()
                if rt.instructions
            }

    def get_tools(self) -> list[tuple[str, types.Tool]]:
        with self._lock:
            return [(name, tool) for name, rt in self._servers.items() for tool in rt.tools]

    def get_access(self, server: str) -> str:
        """"read" ならこのサーバーは読むだけ。設定が無ければ "write"（従来どおり）。"""
        with self._lock:
            cfg = self._configs.get(server)
        return cfg.access if cfg is not None else "write"

    def get_tool_risk_override(self, server: str, tool_name: str) -> str | None:
        with self._lock:
            cfg = self._configs.get(server)
        if cfg is None:
            return None
        return cfg.tool_risks.get(tool_name)

    def get_resources(self) -> list[tuple[str, types.Resource]]:
        with self._lock:
            return [
                (name, res) for name, rt in self._servers.items() for res in rt.resources
            ]

    def get_prompts(self) -> list[tuple[str, types.Prompt]]:
        with self._lock:
            return [
                (name, prompt)
                for name, rt in self._servers.items()
                for prompt in rt.prompts
            ]

    def call_tool(self, server: str, name: str, arguments: dict[str, Any] | None = None) -> str:
        return self._run(self._call_tool_async(server, name, arguments or {}))

    def list_resources_text(self) -> str:
        rows = self.get_resources()
        if not rows:
            return "No MCP resources."
        lines = []
        for server, res in rows:
            desc = f" — {res.description}" if res.description else ""
            lines.append(f"- [{server}] {res.uri} ({res.name}){desc}")
        return "\n".join(lines)

    def list_prompts_text(self) -> str:
        rows = self.get_prompts()
        if not rows:
            return "No MCP prompts."
        lines = []
        for server, prompt in rows:
            desc = f" — {prompt.description}" if prompt.description else ""
            lines.append(f"- [{server}] {prompt.name}{desc}")
        return "\n".join(lines)

    def read_resource(self, server: str, uri: str) -> str:
        return self._run(self._read_resource_async(server, uri))

    def get_prompt(
        self,
        server: str,
        name: str,
        arguments: dict[str, str] | None = None,
    ) -> str:
        return self._run(self._get_prompt_async(server, name, arguments or {}))

    def _run(self, coro: Any) -> str:
        if self._loop is None:
            return "Error: MCP manager is not running"
        fut = asyncio.run_coroutine_threadsafe(coro, self._loop)
        try:
            return fut.result(timeout=_read_timeout() + 5)
        except Exception as exc:
            return f"Error: {exc}"

    def _thread_main(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._ready.set()
        try:
            loop.run_forever()
        finally:
            try:
                loop.run_until_complete(loop.shutdown_asyncgens())
            except Exception:
                pass
            loop.close()

    async def _serve(self, config: ServerConfig, done: threading.Event) -> None:
        runtime: ServerRuntime | None = None
        try:
            async with AsyncExitStack() as stack:
                read, write = await self._open_transport(stack, config)
                session = await stack.enter_async_context(
                    ClientSession(
                        read,
                        write,
                        read_timeout_seconds=_read_timeout(),
                        logging_callback=self._make_logging_callback(config.name),
                        message_handler=self._make_message_handler(config.name),
                        client_info=CLIENT_INFO,
                    )
                )
                init = await session.initialize()
                if init.protocol_version not in HANDSHAKE_PROTOCOL_VERSIONS:
                    logger.warning(
                        "mcp {}: unsupported protocolVersion {}; disconnecting",
                        config.name,
                        init.protocol_version,
                    )
                    self._errors[config.name] = f"unsupported protocolVersion {init.protocol_version}"
                    done.set()
                    return
                runtime = ServerRuntime(
                    name=config.name,
                    session=session,
                    capabilities=init.capabilities,
                    instructions=init.instructions,
                )
                with self._lock:
                    self._servers[config.name] = runtime
                await self._refresh_all(config.name)
                from ancilla_bot.mcp.bridge import sync_registry_from_manager

                sync_registry_from_manager(self)
                done.set()
                logger.info(
                    "mcp {}: connected protocol={} tools={} resources={} prompts={}",
                    config.name,
                    init.protocol_version,
                    len(runtime.tools),
                    len(runtime.resources),
                    len(runtime.prompts),
                )
                await runtime.stop.wait()
        except Exception as exc:
            from ancilla_bot.vault import scrub

            msg = scrub(str(exc))
            logger.warning("mcp {}: connection failed: {}", config.name, msg)
            self._errors[config.name] = msg or type(exc).__name__
            done.set()
        finally:
            with self._lock:  # 同じ名前で入れ替わった新しいサーバーは外さない
                if self._servers.get(config.name) is runtime:
                    self._servers.pop(config.name, None)
            try:
                from ancilla_bot.mcp.bridge import sync_registry_from_manager

                sync_registry_from_manager(self)
            except Exception as exc:
                logger.warning("mcp {}: registry sync failed after disconnect: {}", config.name, exc)

    def _resolve_refs(self, server: str, values: dict[str, str]) -> dict[str, str]:
        """vault: で始まる値を保管庫から取り出す（そのコネクタ宛てに許された項目だけ）。ほかの値はそのまま。"""
        from ancilla_bot import vault

        out: dict[str, str] = {}
        for k, v in values.items():
            if v.startswith("vault:"):
                try:
                    r = vault.resolve(v[6:], f"mcp:{server}")
                except vault.VaultError as exc:
                    raise RuntimeError(f"保管庫の項目 {v[6:]} を使えません: {exc}") from None
                if r is None:
                    raise RuntimeError(f"保管庫の項目 {v[6:]} がない、または mcp:{server} に許可されていません")
                v = r
            out[k] = v
        return out

    async def _open_transport(
        self,
        stack: AsyncExitStack,
        config: ServerConfig,
    ) -> tuple[Any, Any]:
        if isinstance(config, StdioServerConfig):
            params = StdioServerParameters(
                command=config.command,
                args=config.args,
                env=self._resolve_refs(config.name, config.env) or None,
                cwd=config.cwd,
            )
            return await stack.enter_async_context(stdio_client(params))
        assert isinstance(config, HttpServerConfig)
        http_client = create_mcp_http_client(headers=self._resolve_refs(config.name, config.headers) or None)
        await stack.enter_async_context(http_client)
        return await stack.enter_async_context(
            streamable_http_client(config.url, http_client=http_client)
        )

    def _make_logging_callback(self, server: str):
        async def _on_log(params: types.LoggingMessageNotificationParams) -> None:
            level = (params.level or "info").lower()
            mapped = {
                "debug": "DEBUG",
                "info": "INFO",
                "notice": "INFO",
                "warning": "WARNING",
                "error": "ERROR",
                "critical": "CRITICAL",
                "alert": "CRITICAL",
                "emergency": "CRITICAL",
            }.get(level, "INFO")
            logger.log(mapped, "mcp {}: {}", server, params.data)

        return _on_log

    def _make_message_handler(self, server: str):
        async def _on_message(message: types.ServerNotification | Exception) -> None:
            if isinstance(message, Exception):
                logger.warning("mcp {}: transport exception: {}", server, message)
                return
            if isinstance(message, types.ToolListChangedNotification):
                await self._refresh_tools(server)
                from ancilla_bot.mcp.bridge import sync_registry_from_manager

                sync_registry_from_manager(self)
            elif isinstance(message, types.ResourceListChangedNotification):
                await self._refresh_resources(server)
            elif isinstance(message, types.PromptListChangedNotification):
                await self._refresh_prompts(server)

        return _on_message

    async def _refresh_all(self, server: str) -> None:
        await self._refresh_tools(server)
        await self._refresh_resources(server)
        await self._refresh_prompts(server)

    def _runtime(self, server: str) -> ServerRuntime | None:
        with self._lock:
            return self._servers.get(server)

    async def _refresh_tools(self, server: str) -> None:
        rt = self._runtime(server)
        if rt is None or rt.capabilities.tools is None:
            return
        tools = await self._paginate_tools(rt.session)
        with self._lock:
            if server in self._servers:
                self._servers[server].tools = tools

    async def _refresh_resources(self, server: str) -> None:
        rt = self._runtime(server)
        if rt is None or rt.capabilities.resources is None:
            return
        resources = await self._paginate_resources(rt.session)
        with self._lock:
            if server in self._servers:
                self._servers[server].resources = resources

    async def _refresh_prompts(self, server: str) -> None:
        rt = self._runtime(server)
        if rt is None or rt.capabilities.prompts is None:
            return
        prompts = await self._paginate_prompts(rt.session)
        with self._lock:
            if server in self._servers:
                self._servers[server].prompts = prompts

    async def _paginate_tools(self, session: ClientSession) -> list[types.Tool]:
        items: list[types.Tool] = []
        cursor: str | None = None
        while True:
            params = types.PaginatedRequestParams(cursor=cursor) if cursor else None
            result = await session.list_tools(params=params)
            items.extend(result.tools)
            cursor = result.next_cursor
            if not cursor:
                break
        return items

    async def _paginate_resources(self, session: ClientSession) -> list[types.Resource]:
        items: list[types.Resource] = []
        cursor: str | None = None
        while True:
            params = types.PaginatedRequestParams(cursor=cursor) if cursor else None
            result = await session.list_resources(params=params)
            items.extend(result.resources)
            cursor = result.next_cursor
            if not cursor:
                break
        return items

    async def _paginate_prompts(self, session: ClientSession) -> list[types.Prompt]:
        items: list[types.Prompt] = []
        cursor: str | None = None
        while True:
            params = types.PaginatedRequestParams(cursor=cursor) if cursor else None
            result = await session.list_prompts(params=params)
            items.extend(result.prompts)
            cursor = result.next_cursor
            if not cursor:
                break
        return items

    async def _call_tool_async(
        self,
        server: str,
        name: str,
        arguments: dict[str, Any],
    ) -> str:
        rt = self._runtime(server)
        if rt is None:
            return f"Error: unknown MCP server: {server}"
        try:
            result = await rt.session.call_tool(name, arguments=arguments)
        except Exception as exc:
            return f"Error: {exc}"
        if not isinstance(result, types.CallToolResult):
            return f"Error: unexpected tool result type: {type(result).__name__}"
        return stringify_call_tool_result(result)

    async def _read_resource_async(self, server: str, uri: str) -> str:
        rt = self._runtime(server)
        if rt is None:
            return f"Error: unknown MCP server: {server}"
        try:
            result = await rt.session.read_resource(uri)
        except Exception as exc:
            return f"Error: {exc}"
        if not isinstance(result, types.ReadResourceResult):
            return f"Error: unexpected resource result type: {type(result).__name__}"
        return stringify_resource_contents(result)

    async def _get_prompt_async(
        self,
        server: str,
        name: str,
        arguments: dict[str, str],
    ) -> str:
        rt = self._runtime(server)
        if rt is None:
            return f"Error: unknown MCP server: {server}"
        try:
            result = await rt.session.get_prompt(name, arguments=arguments or None)
        except Exception as exc:
            return f"Error: {exc}"
        if not isinstance(result, types.GetPromptResult):
            return f"Error: unexpected prompt result type: {type(result).__name__}"
        return stringify_prompt_result(result)


_MANAGER: McpManager | None = None
_MANAGER_LOCK = threading.Lock()


def get_manager() -> McpManager:
    global _MANAGER
    with _MANAGER_LOCK:
        if _MANAGER is None:
            _MANAGER = McpManager()
        return _MANAGER
