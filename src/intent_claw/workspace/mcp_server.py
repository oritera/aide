"""Per-workspace persistent MCP HTTP server.

Starts a streamable-HTTP MCP server backed by the workspace's shared
tool manager and Instance so that Codex, Claude Code, and any other
MCP-aware executor can connect to a single long-lived endpoint.
"""

import asyncio
from contextlib import AbstractContextManager, suppress
import logging
import socket
from typing import TYPE_CHECKING, Protocol
from urllib.parse import parse_qs

import uvicorn

from intent_core.models.types import RuntimeMap
from mtp.adapters.mcp_server import MCPAdapter
from intent_claw.models.runtime import RequestContext
from intent_core.models.node import Node
from intent_core.models.runtime_control import RuntimeControlScope
from intent_core.models.types import ToolFilter, ToolPolicy
from intent_core.runtime.bridge import RuntimeBridge, reset_bridge, set_bridge
from intent_core.runtime.control import (
    decode_runtime_control_scope,
    apply_runtime_control_metadata,
)
from intent_core.runtime import tool_registrar
from intent_core.runtime.telemetry import activate_execution, activate_node, lookup_apg_context

if TYPE_CHECKING:
    from mtp.infra.registry import Registry
    from mtp.runtime import Instance

log = logging.getLogger(__name__)

__all__ = ["WorkspaceMCPServer"]


class _WorkspaceToolManagerLike(Protocol):
    """Synchronous activation contract required by the ASGI wrapper."""

    registry: "Registry"

    def instance_for_registry(
        self,
        *,
        instance: "Instance",
        registry: "Registry | None" = None,
    ) -> "Instance":
        ...

    def activate(
        self,
        *,
        instance: "Instance",
        registry: "Registry | None" = None,
        request_context: RequestContext | None = None,
        tool_policy: "ToolPolicy | None" = None,
    ) -> AbstractContextManager["Registry"]:
        ...

    def tool_policy_for_tools(self, toolset_keys: list[str] | None) -> ToolPolicy:
        ...


class _WorkspaceToolContextApp:
    """Wrap the MCP app so every request runs inside workspace tool context."""

    def __init__(
        self,
        app,
        tool_manager: _WorkspaceToolManagerLike,
        instance: "Instance",
        registry: "Registry",
    ) -> None:
        self._app = app
        self._tool_manager = tool_manager
        self._instance = instance
        self._registry = registry

    def _node_tool_scope(
        self,
        control: RuntimeControlScope | None,
    ) -> tuple["Registry", ToolPolicy | None]:
        if control is None or control.node_type is None:
            return self._registry, None

        task_policy = self._task_tool_policy(control)
        node = Node(
            id=control.node_id or "__runtime__",
            name=control.node_name or control.node_id or "Runtime Node",
            type=control.node_type,
            prompt="",
        )
        node_policy = ToolPolicy(
            hidden_builtins=tool_registrar.hidden_builtin_tools_for_node(
                node,
                evaluate_mode=control.evaluate_mode,
            ),
        )
        tool_policy = task_policy.merge(node_policy)
        active_registry = self._registry
        if tool_policy.hidden_tools:
            active_registry = tool_registrar.registry_without_tools(
                active_registry,
                tool_policy.hidden_tools,
            ) or active_registry
        tool_filter: ToolFilter | None = tool_registrar.default_tool_filter_for_node(node)
        registry = tool_registrar.filtered_registry(active_registry, tool_filter)
        return (registry or active_registry, tool_policy)

    def _task_tool_policy(self, control: RuntimeControlScope) -> ToolPolicy:
        return self._tool_manager.tool_policy_for_tools(control.task_tools)

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") not in {"http", "websocket"}:
            await self._app(scope, receive, send)
            return
        bridge_token = None
        req_ctx = None
        control = None
        query_string = scope.get("query_string", b"")
        if isinstance(query_string, bytes):
            params = parse_qs(query_string.decode("utf-8"), keep_blank_values=True)
            from intent_core.models.constants import RUNTIME_CONTROL_QUERY_PARAM

            values = params.get(RUNTIME_CONTROL_QUERY_PARAM) or []
            control = decode_runtime_control_scope(values[0]) if values else None
            if control is not None:
                metadata: RuntimeMap = {}
                apply_runtime_control_metadata(metadata, control)
                req_ctx = RequestContext(
                    channel=control.channel,
                    session_id=control.session_id,
                    metadata=metadata,
                )
                bridge = RuntimeBridge(
                    get_session_id=lambda: (
                        f"{req_ctx.channel}:{req_ctx.session_id}"
                        if req_ctx.channel and req_ctx.session_id
                        else req_ctx.session_id
                    ),
                    get_metadata=lambda: req_ctx.metadata,
                )
                bridge_token = set_bridge(bridge)
        active_registry, tool_policy = self._node_tool_scope(control)
        try:
            with self._tool_manager.activate(
                instance=self._instance,
                registry=active_registry,
                request_context=req_ctx,
                tool_policy=tool_policy,
            ):
                if control is not None:
                    with activate_execution(control.execution_id or ""):
                        apg_ctx = lookup_apg_context(control.execution_id or "", control.node_id or "")
                        with activate_node(control.node_id or "", control.node_name or "", apg_context=apg_ctx):
                            await self._app(scope, receive, send)
                else:
                    await self._app(scope, receive, send)
        finally:
            if bridge_token is not None:
                reset_bridge(bridge_token)


class WorkspaceMCPServer:
    """Manage a per-workspace MCP HTTP server lifecycle."""

    def __init__(
        self,
        tool_manager: _WorkspaceToolManagerLike,
        instance: "Instance",
        *,
        host: str = "127.0.0.1",
        registry: "Registry | None" = None,
    ) -> None:
        self._tool_manager = tool_manager
        self._host = host
        self._registry = registry or tool_manager.registry
        self._instance = tool_manager.instance_for_registry(
            instance=instance,
            registry=self._registry,
        )
        self._port: int = 0
        self._server: uvicorn.Server | None = None
        self._socket: socket.socket | None = None
        self._task: asyncio.Task[None] | None = None
        self._url: str = ""

    @property
    def url(self) -> str:
        return self._url

    def _listener_socket(self) -> socket.socket:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((self._host, 0))
        sock.listen()
        sock.setblocking(False)
        return sock

    def _wrap_app(self, app):
        return _WorkspaceToolContextApp(
            app,
            self._tool_manager,
            self._instance,
            self._registry,
        )

    async def _wait_until_started(self) -> None:
        server = self._server
        task = self._task
        if server is None or task is None:
            raise RuntimeError("MCP server start requested without an active server task")
        for _ in range(30):
            if server.started:
                return
            if task.done():
                if task.cancelled():
                    raise RuntimeError("MCP server startup task was cancelled")
                exc = task.exception()
                if exc is not None:
                    raise RuntimeError("MCP server exited during startup") from exc
                raise RuntimeError("MCP server exited before reporting ready")
            await asyncio.sleep(0.1)
        raise TimeoutError("MCP server did not report started within timeout")

    async def start(self) -> str:
        """Start the MCP HTTP server and return the streamable-HTTP URL."""
        if self._task is not None and not self._task.done() and self._url:
            return self._url

        adapter = MCPAdapter(
            instance=self._instance,
            registry=self._registry,
            aggregate=False,
        )
        fastmcp_server = adapter.server_http()
        app = self._wrap_app(fastmcp_server.http_app(
            path="/mcp",
            transport="streamable-http",
        ))

        self._socket = self._listener_socket()
        self._port = self._socket.getsockname()[1]

        config = uvicorn.Config(
            app,
            host=self._host,
            port=self._port,
            log_level="warning",
        )
        self._server = uvicorn.Server(config)
        self._task = asyncio.create_task(self._server.serve(sockets=[self._socket]))

        try:
            await self._wait_until_started()
        except Exception:
            await self.stop()
            raise

        self._url = f"http://{self._host}:{self._port}/mcp"
        return self._url

    async def stop(self) -> None:
        """Gracefully shut down the server."""
        if self._server is not None:
            self._server.should_exit = True
        if self._task is not None:
            try:
                await asyncio.wait_for(asyncio.shield(self._task), timeout=5.0)
            except asyncio.TimeoutError:
                self._task.cancel()
                with suppress(asyncio.CancelledError):
                    await self._task
            except asyncio.CancelledError:
                log.debug("MCP server task cancelled during shutdown")
            except Exception:
                log.debug("MCP server task ended during shutdown", exc_info=True)
            finally:
                self._task = None
        if self._socket is not None:
            with suppress(OSError):
                self._socket.close()
            self._socket = None
        self._server = None
        self._url = ""
        self._port = 0
