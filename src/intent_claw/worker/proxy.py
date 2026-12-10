"""WorkerProxy — gateway-side proxy that sends commands to a worker via WS."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from intent_claw.worker.protocol import WsMessage, WsMessageType, WsResponse

if TYPE_CHECKING:
    from intent_claw.models.api import MutationResult
    from intent_claw.models.execution import ExecutionRequest
    from intent_claw.models.task import PoolItemInfo, PoolStatusResponse, PoolSubmitRequest
    from intent_claw.worker.registry import WorkerRegistry
    from intent_core.models.agent import AgentResponse

log = logging.getLogger(__name__)


class WorkerProxy:
    """Routes commands to a connected worker through the WorkerRegistry WS channel."""

    def __init__(self, workspace: str, registry: "WorkerRegistry") -> None:
        self._workspace = workspace
        self._registry = registry

    def _worker_id(self) -> str:
        conn = self._registry.get_for_workspace(self._workspace)
        if conn is None:
            raise RuntimeError(f"No worker connected for workspace '{self._workspace}'")
        return conn.info.worker_id

    async def _send(
        self,
        msg_type: WsMessageType,
        payload: dict[str, object] | None = None,
        *,
        timeout: float = 300.0,
    ) -> WsResponse:
        wid = self._worker_id()
        msg = WsMessage(type=msg_type, payload=payload)
        resp = await self._registry.send_and_wait(wid, msg, timeout=timeout)
        if not resp.ok:
            raise RuntimeError(resp.error or f"Worker command '{msg_type}' failed")
        return resp

    # ── Execution ──────────────────────────────────────────────────

    async def submit(
        self,
        request: "ExecutionRequest",
        *,
        wait: bool = True,
        queue_timeout: float | None = None,
        execution_timeout: float | None = None,
    ) -> "AgentResponse | None":
        timeout = execution_timeout or 300.0
        resp = await self._send(WsMessageType.EXECUTE, {
            "request": request.model_dump(mode="json"),
            "wait": wait,
            "queue_timeout": queue_timeout,
            "execution_timeout": execution_timeout,
            "as_input": False,
            "publish_event": True,
        }, timeout=timeout + 30.0)
        return self._parse_agent_response(resp)

    async def submit_input(
        self,
        request: "ExecutionRequest",
        *,
        wait: bool = False,
        queue_timeout: float | None = None,
        execution_timeout: float | None = None,
        publish_event: bool = True,
    ) -> "AgentResponse | None":
        timeout = execution_timeout or 300.0
        resp = await self._send(WsMessageType.EXECUTE, {
            "request": request.model_dump(mode="json"),
            "wait": wait,
            "queue_timeout": queue_timeout,
            "execution_timeout": execution_timeout,
            "as_input": True,
            "publish_event": publish_event,
        }, timeout=timeout + 30.0)
        return self._parse_agent_response(resp)

    async def shutdown(self) -> None:
        pass

    # ── Pool operations ────────────────────────────────────────────

    async def pool_status(self) -> "PoolStatusResponse":
        from intent_claw.models.task import PoolStatusResponse
        resp = await self._send(WsMessageType.POOL_STATUS, timeout=10.0)
        return PoolStatusResponse.model_validate(resp.payload)

    async def list_pool_items(self, *, status: str = "", limit: int = 20) -> "list[PoolItemInfo]":
        from intent_claw.models.task import PoolItemInfo
        resp = await self._send(WsMessageType.POOL_LIST, {"status": status, "limit": limit}, timeout=10.0)
        items = resp.payload if isinstance(resp.payload, list) else []
        return [PoolItemInfo.model_validate(i) for i in items]

    async def submit_pool_item(self, body: "PoolSubmitRequest") -> "MutationResult":
        from intent_claw.models.api import MutationResult
        resp = await self._send(WsMessageType.POOL_SUBMIT, body.model_dump(mode="json"), timeout=30.0)
        return MutationResult.model_validate(resp.payload)

    async def cancel_pool_item(self, item_id: str) -> "MutationResult":
        from intent_claw.models.api import MutationResult
        resp = await self._send(WsMessageType.POOL_CANCEL, {"item_id": item_id}, timeout=10.0)
        return MutationResult.model_validate(resp.payload)

    # ── Lifecycle commands ────────────────────────────────────────

    async def reload_config(self) -> None:
        """Signal the worker to reload its configuration."""
        await self._send(WsMessageType.CONFIG_RELOAD, timeout=30.0)

    # ── Internal ───────────────────────────────────────────────────

    @staticmethod
    def _parse_agent_response(resp: WsResponse) -> "AgentResponse | None":
        data = resp.payload
        if not isinstance(data, dict) or "response" not in data:
            return None
        raw = data["response"]
        if raw is None:
            return None
        from intent_core.models.agent import AgentResponse
        return AgentResponse.model_validate(raw)
