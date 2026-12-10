"""GatewayLink — worker-side persistent WebSocket connection to gateway."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from typing import TYPE_CHECKING, Any, Awaitable, Callable
from uuid import uuid4

import websockets
from websockets.asyncio.client import ClientConnection

from intent_claw.worker.protocol import WsMessage, WsMessageType, WsResponse

if TYPE_CHECKING:
    from intent_core.runtime.event import EventBus

log = logging.getLogger(__name__)

CommandHandler = Callable[[dict[str, Any]], Awaitable[Any]]


def _log_event_forward_error(future: Any) -> None:
    try:
        future.result()
    except Exception:
        log.debug("Event forward failed", exc_info=True)


class GatewayLink:
    """Worker-side link to gateway. Bridges local EventBus ↔ gateway WS."""

    def __init__(
        self,
        gateway_url: str,
        workspace: str,
        event_bus: "EventBus",
        *,
        on_execute: CommandHandler | None = None,
        on_pool_status: CommandHandler | None = None,
        on_pool_list: CommandHandler | None = None,
        on_pool_submit: CommandHandler | None = None,
        on_pool_cancel: CommandHandler | None = None,
        on_config_reload: CommandHandler | None = None,
    ) -> None:
        base = gateway_url.rstrip("/")
        self._url = base.replace("http://", "ws://").replace("https://", "wss://") + "/ws/worker"
        self._workspace = workspace
        self._bus = event_bus
        self._handlers: dict[str, CommandHandler] = {}
        if on_execute:
            self._handlers["execute"] = on_execute
        if on_pool_status:
            self._handlers["pool_status"] = on_pool_status
        if on_pool_list:
            self._handlers["pool_list"] = on_pool_list
        if on_pool_submit:
            self._handlers["pool_submit"] = on_pool_submit
        if on_pool_cancel:
            self._handlers["pool_cancel"] = on_pool_cancel
        if on_config_reload:
            self._handlers["config_reload"] = on_config_reload
        self._worker_id = f"w-{uuid4().hex[:8]}"
        self._ws: ClientConnection | None = None
        self._running = False
        self._event_forwarder: Callable[[object], None] | None = None

    @property
    def worker_id(self) -> str:
        return self._worker_id

    async def connect_and_serve(self, *, max_retries: int = 0) -> None:
        """Connect to gateway, register, then serve bidirectionally until closed.

        If max_retries > 0, reconnect on disconnection with exponential backoff.
        """
        if max_retries <= 0:
            await self._connect_once()
            return

        for attempt in range(max_retries):
            try:
                await self._connect_once()
                return
            except (OSError, websockets.exceptions.ConnectionClosed) as exc:
                if attempt >= max_retries - 1:
                    log.error("Gateway connection failed after %d attempts", max_retries)
                    raise
                backoff = min(30.0, 1.0 * (2 ** attempt))
                log.warning(
                    "Gateway connection lost (attempt %d/%d): %s. Retry in %.0fs",
                    attempt + 1, max_retries, exc, backoff,
                )
                await asyncio.sleep(backoff)

    async def _connect_once(self) -> None:
        """Single connection attempt."""
        log.info("Connecting to gateway %s (workspace=%s)", self._url, self._workspace)
        async with websockets.connect(self._url) as ws:
            self._ws = ws
            self._running = True

            reg = WsMessage(type=WsMessageType.REGISTER, payload={
                "worker_id": self._worker_id,
                "workspace": self._workspace,
                "pid": os.getpid(),
            })
            await ws.send(reg.model_dump_json())
            resp = json.loads(await ws.recv())
            if resp.get("type") != WsMessageType.REGISTERED:
                raise RuntimeError(f"Registration failed: {resp}")
            log.info("Registered with gateway as %s", self._worker_id)

            self._bridge_events(ws)
            try:
                await asyncio.gather(
                    self._recv_loop(ws),
                    self._heartbeat_loop(ws),
                )
            finally:
                self._running = False
                self._ws = None
                self._unbridge_events()

    async def _recv_loop(self, ws: ClientConnection) -> None:
        async for raw in ws:
            try:
                msg = WsMessage.model_validate_json(raw)
            except Exception:
                continue
            handler = self._handlers.get(msg.type)
            if handler is not None:
                asyncio.create_task(self._handle_command(ws, msg, handler))
            elif msg.type == WsMessageType.PING:
                await ws.send(WsMessage(type=WsMessageType.HEARTBEAT).model_dump_json())

    async def _handle_command(
        self, ws: ClientConnection, msg: WsMessage, handler: CommandHandler,
    ) -> None:
        try:
            result = await handler(msg.payload if isinstance(msg.payload, dict) else {})
            resp = WsResponse(request_id=msg.request_id, ok=True, payload=result)
        except Exception as exc:
            log.warning("Command %s failed: %s", msg.type, exc, exc_info=True)
            resp = WsResponse(request_id=msg.request_id, ok=False, error=str(exc))
        try:
            await ws.send(resp.model_dump_json())
        except Exception:
            log.debug("Failed to send response for %s", msg.request_id, exc_info=True)

    async def _heartbeat_loop(self, ws: ClientConnection) -> None:
        while self._running:
            await asyncio.sleep(15)
            try:
                await ws.send(WsMessage(type=WsMessageType.HEARTBEAT).model_dump_json())
            except Exception:
                break

    def _bridge_events(self, ws: ClientConnection) -> None:
        """Forward all local EventBus events to gateway via WS."""
        from intent_core.web.protocol import serialize_event
        loop = asyncio.get_running_loop()

        async def _send_event(data: str) -> None:
            if not self._running:
                return
            try:
                await ws.send(data)
            except Exception:
                log.debug("Event forward send failed", exc_info=True)

        def _fwd(event: object) -> None:
            if not self._running:
                return
            try:
                raw = serialize_event(event)
                payload = json.loads(raw) if isinstance(raw, str) else raw
                msg = WsMessage(type=WsMessageType.EVENT, payload=payload)
                data = msg.model_dump_json()
                if loop.is_closed():
                    return
                future = asyncio.run_coroutine_threadsafe(_send_event(data), loop)
                future.add_done_callback(_log_event_forward_error)
            except Exception:
                log.debug("Event forward failed", exc_info=True)

        self._bus.subscribe_all(_fwd)
        self._event_forwarder = _fwd

    def _unbridge_events(self) -> None:
        if self._event_forwarder is None:
            return
        try:
            self._bus.unsubscribe_all(self._event_forwarder)
        except Exception:
            log.debug("Event bridge unsubscribe failed", exc_info=True)
        finally:
            self._event_forwarder = None

    async def close(self) -> None:
        self._running = False
        self._unbridge_events()
        if self._ws is not None:
            await self._ws.close()
