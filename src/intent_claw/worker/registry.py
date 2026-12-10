"""WorkerRegistry — gateway-side registry of connected workers."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from uuid import uuid4

from starlette.websockets import WebSocket

from intent_claw.worker.connection import WorkerConnection, WorkerInfo, WorkerStatus
from intent_claw.worker.protocol import WsMessage, WsResponse

log = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class WorkerRegistry:
    """Tracks all worker WebSocket connections on the gateway."""

    def __init__(self) -> None:
        self._workers: dict[str, WorkerConnection] = {}
        self._by_workspace: dict[str, str] = {}
        self._waiters: dict[str, asyncio.Event] = {}
        self._pending: dict[str, asyncio.Future[WsResponse]] = {}
        self._worker_pending: dict[str, set[str]] = {}

    def register(
        self,
        worker_id: str,
        workspace: str,
        ws: WebSocket,
        *,
        pid: int = 0,
        host: str = "",
    ) -> WorkerInfo:
        now = _now()
        info = WorkerInfo(
            worker_id=worker_id,
            workspace=workspace,
            status=WorkerStatus.CONNECTED,
            host=host,
            pid=pid,
            connected_at=now,
            last_heartbeat=now,
        )
        self._workers[worker_id] = WorkerConnection(info=info, ws=ws)
        self._by_workspace[workspace] = worker_id
        waiter = self._waiters.pop(workspace, None)
        if waiter is not None:
            waiter.set()
        log.info("Worker registered: %s → %s", worker_id, workspace)
        return info

    def unregister(self, worker_id: str) -> None:
        conn = self._workers.pop(worker_id, None)
        if conn is None:
            return
        workspace = conn.info.workspace
        if self._by_workspace.get(workspace) == worker_id:
            replacement_id = ""
            for candidate_id, candidate in self._workers.items():
                if candidate.info.workspace == workspace:
                    replacement_id = candidate_id
                    break
            if replacement_id:
                self._by_workspace[workspace] = replacement_id
            else:
                self._by_workspace.pop(workspace, None)
        for rid in self._worker_pending.pop(worker_id, set()):
            future = self._pending.pop(rid, None)
            if future is not None and not future.done():
                future.set_exception(RuntimeError(f"Worker {worker_id} disconnected"))
        log.info("Worker unregistered: %s", worker_id)

    def touch(self, worker_id: str) -> None:
        conn = self._workers.get(worker_id)
        if conn:
            conn.info.last_heartbeat = _now()

    def get_for_workspace(self, workspace: str) -> WorkerConnection | None:
        wid = self._by_workspace.get(workspace)
        return self._workers.get(wid) if wid else None

    def list_workers(self) -> list[WorkerInfo]:
        return [c.info for c in self._workers.values()]

    async def send_to_worker(self, worker_id: str, msg: WsMessage) -> None:
        conn = self._workers.get(worker_id)
        if conn is None:
            raise RuntimeError(f"Worker {worker_id} not connected")
        await conn.ws.send_text(msg.model_dump_json())

    async def send_and_wait(
        self,
        worker_id: str,
        msg: WsMessage,
        *,
        timeout: float = 300.0,
    ) -> WsResponse:
        request_id = uuid4().hex[:12]
        msg.request_id = request_id

        loop = asyncio.get_running_loop()
        future: asyncio.Future[WsResponse] = loop.create_future()
        self._pending[request_id] = future
        self._worker_pending.setdefault(worker_id, set()).add(request_id)

        try:
            await self.send_to_worker(worker_id, msg)
            return await asyncio.wait_for(future, timeout=timeout)
        except asyncio.TimeoutError:
            raise TimeoutError(f"Worker {worker_id} did not respond within {timeout}s")
        finally:
            self._pending.pop(request_id, None)
            pending_set = self._worker_pending.get(worker_id)
            if pending_set is not None:
                pending_set.discard(request_id)

    def resolve_response(self, request_id: str, response: WsResponse) -> None:
        future = self._pending.get(request_id)
        if future is not None and not future.done():
            future.set_result(response)

    async def wait_for_worker(self, workspace: str, timeout: float = 30.0) -> WorkerConnection:
        conn = self.get_for_workspace(workspace)
        if conn is not None:
            return conn
        event = self._waiters.setdefault(workspace, asyncio.Event())
        try:
            await asyncio.wait_for(event.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            self._waiters.pop(workspace, None)
            raise TimeoutError(f"Worker for '{workspace}' did not connect within {timeout}s")
        conn = self.get_for_workspace(workspace)
        if conn is None:
            raise RuntimeError(f"Worker for '{workspace}' registered but immediately disconnected")
        return conn
