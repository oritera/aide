"""FastAPI application factory."""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING

from fastapi import FastAPI, WebSocket
from fastapi.middleware.cors import CORSMiddleware

from .deps import AppDependencies
from .routes import (
    platform_router,
    workspace_router,
    workspace_channel_router,
    skill_router,
    pattern_router,
    cron_router,
    resource_router,
    webhook_router,
    registry_router,
    task_router,
    memory_router,
    config_router,
    ioa_router,
)
from .routes.workers import worker_router
from intent_core.web.bridge import EventWebSocketBridge
from intent_claw.worker.protocol import WsResponse
from intent_claw.worker.registry import WorkerRegistry

if TYPE_CHECKING:
    from intent_core.runtime.event import EventBus
    from intent_claw.cron.scheduler import CronScheduler
    from intent_claw.ingress.channel_manager import ChannelManager
    from intent_claw.connector.manager import ConnectorManager
    from intent_claw.ingress.gateway import ExecutionGateway
    from intent_claw.ingress.store import ChannelStore
    from intent_claw.workspace.manager import WorkspaceManager

log = logging.getLogger(__name__)


def _publish_worker_event(
    event_bus: "EventBus",
    payload: object,
    *,
    workspace_manager: "WorkspaceManager | None" = None,
    workspace: str = "",
) -> bool:
    if not isinstance(payload, dict):
        return False
    event_type = payload.get("event_type")
    data = payload.get("data")
    if not isinstance(event_type, str) or not isinstance(data, dict):
        return False

    if event_type == "AOPEvent":
        if workspace_manager is None or not workspace:
            return False
        try:
            from google.protobuf.json_format import MessageToDict, ParseDict

            from intent_core.aop.event_pb2 import Event as AOPEvent
            from intent_core.tracing.models import EventRecord

            event = ParseDict(data, AOPEvent())
            if not event.session_id:
                return False
            timestamp = (
                event.emitted_at.ToJsonString()
                if event.HasField("emitted_at")
                else str(payload.get("timestamp") or "") or None
            )
            workspace_manager.session_manager(workspace).append_event(
                event.session_id,
                EventRecord(
                    event_type="AOPEvent",
                    session_id=event.session_id,
                    timestamp=timestamp,
                    data=MessageToDict(event, preserving_proto_field_name=False),
                ),
            )
            event_bus.publish(event)
            return True
        except Exception:
            log.warning(
                "Failed to persist worker AOP event for workspace %s",
                workspace,
                exc_info=True,
            )
            return False

    try:
        from intent_core.models.event import BaseEvent, EventRequestContext
        from intent_core.tracing.reconstitute import reconstitute_event
    except Exception:
        return False

    event = reconstitute_event(event_type, data)
    if event is None:
        return False

    if isinstance(event, BaseEvent):
        session_id = str(payload.get("session_id") or data.get("session_id") or "")
        channel = str(data.get("channel") or "")
        task_id = str(data.get("task_id") or "")
        metadata = data.get("metadata")
        event.bind_request_context(
            EventRequestContext(
            channel=channel,
            session_id=session_id,
            task_id=task_id,
            metadata=metadata if isinstance(metadata, dict) else {},
            publish_outbound=bool(data.get("publish_outbound", False)),
            )
        )

    event_bus.publish(event)
    return True


def create_app(
    workspace_manager: WorkspaceManager,
    event_bus: EventBus,
    cron_scheduler: CronScheduler,
    channel_manager: ChannelManager,
    gateway: ExecutionGateway | None = None,
    channel_store: ChannelStore | None = None,
    connector_manager: "ConnectorManager | None" = None,
    enable_worker_registry: bool = True,
) -> FastAPI:
    app = FastAPI(title="intent-claw gateway")
    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=r"https?://(localhost|127\.0\.0\.1|\[::1\])(:\d+)?",
        allow_methods=["*"],
        allow_headers=["*"],
    )
    worker_registry = WorkerRegistry()
    if gateway is not None and enable_worker_registry:
        gateway.set_registry(worker_registry)

    app.state.deps = AppDependencies(
        workspace_manager=workspace_manager,
        event_bus=event_bus,
        cron_scheduler=cron_scheduler,
        channel_manager=channel_manager,
        gateway=gateway,
        channel_store=channel_store,
        connector_manager=connector_manager,
    )
    viewer_bridge = EventWebSocketBridge(event_bus)
    app.state.viewer_bridge = viewer_bridge
    app.state.worker_registry = worker_registry
    if gateway is not None:
        from intent_claw.gateway.aop_service import AOPService

        app.state.aop_service = AOPService(workspace_manager, gateway, event_bus)

    for r in (
        platform_router,
        workspace_router,
        workspace_channel_router,
        skill_router,
        pattern_router,
        cron_router,
        resource_router,
        webhook_router,
        registry_router,
        worker_router,
        task_router,
        memory_router,
        config_router,
        ioa_router,
    ):
        app.include_router(r)

    # External domain routers
    from intent_claw.ingress.routes import ingress_router

    app.include_router(ingress_router)

    from intent_claw.connector.routes import connector_router

    app.include_router(connector_router)

    @app.get("/debug/eventbus", include_in_schema=False)
    async def debug_eventbus():
        """Diagnostic: dump EventBus internal state."""
        import asyncio as _asyncio
        import time as _time

        bus = app.state.deps.event_bus
        proc = bus._processor_task
        now = _time.time()
        return {
            "global_subscribers": len(bus._global_subscribers),
            "typed_subscribers": {
                t.__name__: len(h) for t, h in bus._subscribers.items()
            },
            "tracked_queued": bus._tracked_queued,
            "tracked_inflight": bus._tracked_inflight,
            "handling_event": bus._handling_event,
            "processor_task_alive": proc is not None and not proc.done(),
            "processor_task_done": proc.done() if proc is not None else None,
            "attached_loop_running": (
                (bus._attached_loop is not None and bus._attached_loop.is_running())
                if bus._attached_loop
                else None
            ),
            "channel_size": len(bus._channel),
            "dbg_published": bus._dbg_published,
            "dbg_handled": bus._dbg_handled,
            "dbg_last_published_type": bus._dbg_last_published_type,
            "dbg_last_handled_type": bus._dbg_last_handled_type,
            "dbg_secs_since_last_publish": (
                (now - bus._dbg_last_published_at)
                if bus._dbg_last_published_at
                else None
            ),
            "dbg_secs_since_last_handle": (
                (now - bus._dbg_last_handled_at) if bus._dbg_last_handled_at else None
            ),
            "dbg_in_handler": bus._dbg_in_handler,
        }

    @app.websocket("/ws")
    async def viewer_websocket(websocket: WebSocket) -> None:
        from starlette.websockets import WebSocketDisconnect

        await websocket.accept()
        await viewer_bridge.register(websocket)
        try:
            while True:
                data = await websocket.receive_text()
                await viewer_bridge.handle_client_message(data)
        except WebSocketDisconnect:
            pass
        except Exception as exc:
            log.warning("Viewer websocket failed: %s", exc, exc_info=True)
        finally:
            viewer_bridge.unregister(websocket)

    @app.websocket("/api/aop/application/ws")
    async def aop_websocket(websocket: WebSocket) -> None:
        import asyncio

        from starlette.websockets import WebSocketDisconnect

        from intent_core.aop import envelope_pb2, unwrap_core

        service = getattr(app.state, "aop_service", None)
        if service is None:
            await websocket.close(code=1011, reason="AOP service is unavailable")
            return
        await websocket.accept()
        send_lock = asyncio.Lock()
        handlers: set[asyncio.Task[None]] = set()
        operations: dict[str, asyncio.Task[None]] = {}

        async def handle(envelope) -> None:
            try:
                async for response in service.dispatch(envelope):
                    async with send_lock:
                        await websocket.send_bytes(response.SerializeToString())
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("AOP request failed: %s", exc, exc_info=True)

        try:
            while True:
                raw = await websocket.receive_bytes()
                envelope = envelope_pb2.Envelope.FromString(raw)
                try:
                    message = unwrap_core(envelope)
                except ValueError:
                    message = None
                if (
                    message is not None
                    and message.WhichOneof("message") == "cancel_operation"
                ):
                    target = operations.pop(message.cancel_operation.target_id, None)
                    if target is not None:
                        target.cancel()
                    continue
                task = asyncio.create_task(handle(envelope))
                handlers.add(task)
                if envelope.id:
                    operations[envelope.id] = task

                def completed(
                    done: asyncio.Task[None], operation_id: str = envelope.id
                ) -> None:
                    handlers.discard(done)
                    if operations.get(operation_id) is done:
                        operations.pop(operation_id, None)

                task.add_done_callback(completed)
        except WebSocketDisconnect:
            pass
        finally:
            for task in handlers:
                task.cancel()
            if handlers:
                await asyncio.gather(*handlers, return_exceptions=True)

    @app.websocket("/ws/worker")
    async def worker_websocket(websocket: WebSocket) -> None:
        """Worker back-connect endpoint. Workers connect here on startup."""
        from starlette.websockets import WebSocketDisconnect

        from intent_claw.worker.protocol import (
            WsMessage as _WsMsg,
            WsMessageType as _WsMT,
        )

        await websocket.accept()
        worker_id = None
        try:
            raw = await websocket.receive_text()
            first = _WsMsg.model_validate_json(raw)
            if first.type != _WsMT.REGISTER or not isinstance(first.payload, dict):
                await websocket.close(
                    code=4001, reason="First message must be register"
                )
                return
            p = first.payload
            info = worker_registry.register(
                worker_id=str(p.get("worker_id", "")),
                workspace=str(p.get("workspace", "")),
                ws=websocket,
                pid=int(p.get("pid", 0)),
                host=str(p.get("host", "")),
            )
            worker_id = info.worker_id
            ack = _WsMsg(type=_WsMT.REGISTERED, payload={"worker_id": worker_id})
            await websocket.send_text(ack.model_dump_json())

            while True:
                raw = await websocket.receive_text()
                msg = _WsMsg.model_validate_json(raw)
                if msg.type == _WsMT.EVENT and msg.payload is not None:
                    if not _publish_worker_event(
                        event_bus,
                        msg.payload,
                        workspace_manager=workspace_manager,
                        workspace=info.workspace,
                    ):
                        await viewer_bridge.broadcast_raw(json.dumps(msg.payload))
                elif msg.type == _WsMT.HEARTBEAT:
                    worker_registry.touch(worker_id)
                elif msg.type == _WsMT.RESPONSE and msg.request_id:
                    worker_registry.resolve_response(
                        msg.request_id, WsResponse.model_validate_json(raw)
                    )
        except WebSocketDisconnect:
            pass
        except Exception as exc:
            log.warning("Worker websocket failed: %s", exc, exc_info=True)
        finally:
            if worker_id:
                worker_registry.unregister(worker_id)

    return app
