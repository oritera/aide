"""ExecutionGateway — unified cross-workspace execution entrypoint."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from intent_claw.models.execution import ExecutionRequest
from intent_claw.models.ingress import ChannelBinding

if TYPE_CHECKING:
    from intent_core.models.agent import AgentResponse
    from intent_claw.worker.registry import WorkerRegistry
    from intent_claw.workspace.manager import WorkspaceManager

log = logging.getLogger(__name__)


@runtime_checkable
class WorkspaceExecutor(Protocol):
    """Structural contract shared by SessionScheduler (worker mode) and WorkerProxy (gateway mode)."""

    async def submit(
        self,
        request: ExecutionRequest,
        *,
        wait: bool = True,
        queue_timeout: float | None = None,
        execution_timeout: float | None = None,
    ) -> AgentResponse | None: ...

    async def submit_input(
        self,
        request: ExecutionRequest,
        *,
        wait: bool = False,
        queue_timeout: float | None = None,
        execution_timeout: float | None = None,
        publish_event: bool = True,
    ) -> AgentResponse | None: ...


class ExecutionGateway:
    """Resolve workspace and deliver a request.

    In **gateway mode** (registry set): routes through WorkerRegistry → WS → worker.
    In **worker mode** (no registry): executes locally via WorkspaceManager.
    """

    def __init__(
        self,
        wm: "WorkspaceManager",
        *,
        default_workspace: str = "",
        registry: "WorkerRegistry | None" = None,
    ) -> None:
        self._wm = wm
        self._default_workspace = default_workspace
        self._registry = registry
        self._bindings: dict[tuple[str, str], str] = {}

    @property
    def default_workspace(self) -> str:
        return self._default_workspace

    def set_default_workspace(self, workspace: str) -> None:
        self._default_workspace = workspace

    @property
    def workspace_manager(self) -> "WorkspaceManager":
        return self._wm

    def set_registry(self, registry: "WorkerRegistry") -> None:
        self._registry = registry

    def register_bindings(self, workspace: str, bindings: list[ChannelBinding]) -> None:
        for binding in bindings:
            if binding.session_id:
                self._bindings[(binding.channel, binding.session_id)] = workspace

    def unregister_bindings(self, workspace: str) -> None:
        self._bindings = {k: v for k, v in self._bindings.items() if v != workspace}

    def resolve(self, request: ExecutionRequest) -> str:
        workspace = self._bindings.get((request.channel, request.session_id))
        if workspace:
            return workspace
        workspace = self._resolve_from_db(request.channel, request.session_id)
        if workspace:
            self._bindings[(request.channel, request.session_id)] = workspace
            return workspace
        raise ValueError(f"Cannot resolve workspace for {request.channel}:{request.session_id}")

    def _resolve_from_db(self, channel: str, session_id: str) -> str | None:
        from intent_claw.workspace.binding_store import BindingStore
        return BindingStore().get_workspace(channel, session_id)

    async def deliver(
        self,
        request: ExecutionRequest,
        *,
        workspace: str = "",
        wait: bool = True,
        queue_timeout: float | None = None,
        execution_timeout: float | None = None,
    ) -> "AgentResponse | None":
        if not workspace:
            workspace = self.resolve(request)
        executor = await self._get_executor(workspace)
        return await self._submit(
            executor, workspace, request,
            wait=wait, queue_timeout=queue_timeout,
            execution_timeout=execution_timeout, as_input=False,
        )

    async def submit_input(
        self,
        request: ExecutionRequest,
        *,
        workspace: str = "",
        wait: bool = False,
        queue_timeout: float | None = None,
        execution_timeout: float | None = None,
        publish_event: bool = True,
    ) -> "AgentResponse | None":
        if not workspace:
            workspace = self.resolve(request)
        executor = await self._get_executor(workspace)
        return await self._submit(
            executor, workspace, request,
            wait=wait, queue_timeout=queue_timeout,
            execution_timeout=execution_timeout,
            as_input=True, publish_event=publish_event,
        )

    async def _get_executor(self, workspace: str) -> WorkspaceExecutor:
        """Get executor for workspace — via registry (gateway) or local (worker)."""
        if self._registry is not None:
            from intent_claw.worker.proxy import WorkerProxy
            conn = self._registry.get_for_workspace(workspace)
            if conn is None:
                await self._wm.start_workspace(workspace)
                await self._registry.wait_for_worker(workspace, timeout=30.0)
            return WorkerProxy(workspace, self._registry)
        return await self._wm.ensure_started(workspace)

    async def _submit(
        self,
        executor: WorkspaceExecutor,
        workspace: str,
        request: ExecutionRequest,
        *,
        wait: bool,
        queue_timeout: float | None,
        execution_timeout: float | None,
        as_input: bool,
        publish_event: bool = True,
    ) -> "AgentResponse | None":
        if request.channel and request.session_id:
            self._wm.bind_workspace(workspace, request.channel, request.session_id)
        submit = executor.submit_input if as_input else executor.submit
        kwargs: dict = {
            "wait": wait,
            "queue_timeout": queue_timeout,
            "execution_timeout": execution_timeout,
        }
        if as_input:
            kwargs["publish_event"] = publish_event
        return await submit(request, **kwargs)
