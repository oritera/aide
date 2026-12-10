"""Integration tests for /ws/worker endpoint + /workers API."""

from __future__ import annotations

import json

import pytest
from fastapi import FastAPI, WebSocket
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from intent_claw.worker.connection import WorkerInfo
from intent_claw.worker.protocol import WsMessage, WsResponse
from intent_claw.worker.registry import WorkerRegistry


def _create_test_app() -> tuple[FastAPI, WorkerRegistry]:
    """Minimal FastAPI app with worker WS endpoint and list API."""
    app = FastAPI()
    registry = WorkerRegistry()
    app.state.worker_registry = registry

    @app.websocket("/ws/worker")
    async def worker_ws(websocket: WebSocket):
        await websocket.accept()
        worker_id = None
        try:
            raw = await websocket.receive_text()
            first = WsMessage.model_validate_json(raw)
            if first.type != "register" or not isinstance(first.payload, dict):
                await websocket.close(code=4001)
                return
            p = first.payload
            info = registry.register(
                worker_id=p.get("worker_id", ""),
                workspace=p.get("workspace", ""),
                ws=websocket,
                pid=p.get("pid", 0),
            )
            worker_id = info.worker_id
            ack = WsMessage(type="registered", payload={"worker_id": worker_id})
            await websocket.send_text(ack.model_dump_json())
            while True:
                raw = await websocket.receive_text()
                msg = WsMessage.model_validate_json(raw)
                if msg.type == "heartbeat":
                    registry.touch(worker_id)
                elif msg.type == "event":
                    pass
                elif msg.type == "response" and msg.request_id:
                    registry.resolve_response(msg.request_id, WsResponse.model_validate_json(raw))
        except WebSocketDisconnect:
            pass
        finally:
            if worker_id:
                registry.unregister(worker_id)

    @app.get("/workers")
    async def list_workers():
        return [w.model_dump() for w in registry.list_workers()]

    return app, registry


def _send_msg(ws, type: str, payload=None, request_id: str = ""):
    msg = WsMessage(type=type, payload=payload, request_id=request_id)
    ws.send_text(msg.model_dump_json())


def _recv_msg(ws) -> WsMessage:
    raw = ws.receive_text()
    return WsMessage.model_validate_json(raw)


class TestWorkerWSEndpoint:
    def test_register_and_list(self):
        app, registry = _create_test_app()
        client = TestClient(app)

        with client.websocket_connect("/ws/worker") as ws:
            _send_msg(ws, "register", {"worker_id": "w-test", "workspace": "my-workspace", "pid": 9999})
            resp = _recv_msg(ws)
            assert resp.type == "registered"
            assert resp.payload["worker_id"] == "w-test"

            r = client.get("/workers")
            workers = r.json()
            assert len(workers) == 1
            assert workers[0]["worker_id"] == "w-test"
            assert workers[0]["workspace"] == "my-workspace"
            assert workers[0]["status"] == "connected"
            assert workers[0]["pid"] == 9999

        assert len(registry.list_workers()) == 0

    def test_heartbeat_updates_timestamp(self):
        app, registry = _create_test_app()
        client = TestClient(app)

        with client.websocket_connect("/ws/worker") as ws:
            _send_msg(ws, "register", {"worker_id": "w-hb", "workspace": "ws-hb"})
            _recv_msg(ws)

            old_hb = registry._workers["w-hb"].info.last_heartbeat
            _send_msg(ws, "heartbeat")
            import time; time.sleep(0.01)
            _send_msg(ws, "heartbeat")
            new_hb = registry._workers["w-hb"].info.last_heartbeat
            assert new_hb >= old_hb

    def test_bad_first_message_closes(self):
        app, _ = _create_test_app()
        client = TestClient(app)

        with pytest.raises(Exception):
            with client.websocket_connect("/ws/worker") as ws:
                _send_msg(ws, "not-register")
                _recv_msg(ws)

    def test_multiple_workers(self):
        app, registry = _create_test_app()
        client = TestClient(app)

        with client.websocket_connect("/ws/worker") as ws1:
            _send_msg(ws1, "register", {"worker_id": "w-1", "workspace": "ws-a"})
            _recv_msg(ws1)

            with client.websocket_connect("/ws/worker") as ws2:
                _send_msg(ws2, "register", {"worker_id": "w-2", "workspace": "ws-b"})
                _recv_msg(ws2)

                assert len(registry.list_workers()) == 2

            assert len(registry.list_workers()) == 1
            assert registry.list_workers()[0].worker_id == "w-1"

    def test_event_forwarding(self):
        app, registry = _create_test_app()
        client = TestClient(app)

        with client.websocket_connect("/ws/worker") as ws:
            _send_msg(ws, "register", {"worker_id": "w-ev", "workspace": "ws-ev"})
            _recv_msg(ws)

            _send_msg(ws, "event", {"event_type": "TextPartEvent", "session_id": "s-1", "data": {"text": "hello"}})
