"""End-to-end: start gateway server, connect worker via WebSocket, verify full cycle."""

from __future__ import annotations

import asyncio
import json
import socket

import httpx
import pytest
import uvicorn
import websockets
from fastapi import FastAPI, WebSocket
from starlette.websockets import WebSocketDisconnect

from intent_claw.worker.protocol import WsMessage, WsResponse
from intent_claw.worker.registry import WorkerRegistry


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _create_gateway_app() -> tuple[FastAPI, WorkerRegistry]:
    app = FastAPI()
    registry = WorkerRegistry()
    app.state.worker_registry = registry
    app.state.received_events: list[dict] = []

    @app.websocket("/ws/worker")
    async def worker_ws(ws: WebSocket):
        await ws.accept()
        wid = None
        try:
            raw = await ws.receive_text()
            first = WsMessage.model_validate_json(raw)
            if first.type != "register" or not isinstance(first.payload, dict):
                await ws.close(code=4001)
                return
            p = first.payload
            info = registry.register(
                p.get("worker_id", ""), p.get("workspace", ""), ws,
                pid=p.get("pid", 0),
            )
            wid = info.worker_id
            ack = WsMessage(type="registered", payload={"worker_id": wid})
            await ws.send_text(ack.model_dump_json())
            while True:
                raw = await ws.receive_text()
                msg = WsMessage.model_validate_json(raw)
                if msg.type == "event" and msg.payload is not None:
                    app.state.received_events.append(msg.payload)
                elif msg.type == "heartbeat":
                    registry.touch(wid)
                elif msg.type == "response" and msg.request_id:
                    registry.resolve_response(msg.request_id, WsResponse.model_validate_json(raw))
        except WebSocketDisconnect:
            pass
        finally:
            if wid:
                registry.unregister(wid)

    @app.get("/workers")
    async def list_workers():
        return [w.model_dump() for w in registry.list_workers()]

    return app, registry


async def _start_server(app: FastAPI) -> tuple[uvicorn.Server, int, asyncio.Task]:
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    task = asyncio.create_task(server.serve())
    for _ in range(50):
        await asyncio.sleep(0.05)
        if server.started:
            break
    return server, port, task


def _ws_msg(type: str, payload=None, request_id: str = "") -> str:
    return WsMessage(type=type, payload=payload, request_id=request_id).model_dump_json()


@pytest.mark.asyncio
async def test_worker_connects_registers_and_receives_execute():
    app, registry = _create_gateway_app()
    server, port, server_task = await _start_server(app)

    try:
        async with websockets.connect(f"ws://127.0.0.1:{port}/ws/worker") as ws:
            # Register
            await ws.send(_ws_msg("register", {"worker_id": "w-1", "workspace": "ws-test", "pid": 999}))
            resp = WsMessage.model_validate_json(await ws.recv())
            assert resp.type == "registered"
            assert resp.payload["worker_id"] == "w-1"

            # Verify via REST
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as http:
                r = await http.get("/workers")
                workers = r.json()
                assert len(workers) == 1
                assert workers[0]["worker_id"] == "w-1"
                assert workers[0]["workspace"] == "ws-test"
                assert workers[0]["status"] == "connected"
                assert workers[0]["pid"] == 999

            # Worker → gateway: event
            await ws.send(_ws_msg("event", {"event_type": "TextPartEvent", "session_id": "s-1", "data": {"text": "hello"}}))
            await asyncio.sleep(0.05)
            assert len(app.state.received_events) == 1
            assert app.state.received_events[0]["event_type"] == "TextPartEvent"

            # Gateway → worker: execute via send_to_worker
            msg = WsMessage(type="execute", payload={"request": {"content": "run scan"}})
            await registry.send_to_worker("w-1", msg)
            raw = await asyncio.wait_for(ws.recv(), timeout=2.0)
            received = WsMessage.model_validate_json(raw)
            assert received.type == "execute"
            assert received.payload["request"]["content"] == "run scan"

            # Heartbeat
            await ws.send(_ws_msg("heartbeat"))
            await asyncio.sleep(0.05)

        # After disconnect → worker removed
        await asyncio.sleep(0.1)
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as http:
            r = await http.get("/workers")
            assert r.json() == []
    finally:
        server.should_exit = True
        await server_task


@pytest.mark.asyncio
async def test_two_workers_independent_routing():
    app, registry = _create_gateway_app()
    server, port, server_task = await _start_server(app)

    try:
        url = f"ws://127.0.0.1:{port}/ws/worker"
        async with websockets.connect(url) as ws1, websockets.connect(url) as ws2:
            await ws1.send(_ws_msg("register", {"worker_id": "w-a", "workspace": "alpha"}))
            await ws2.send(_ws_msg("register", {"worker_id": "w-b", "workspace": "beta"}))
            r1 = WsMessage.model_validate_json(await ws1.recv())
            r2 = WsMessage.model_validate_json(await ws2.recv())
            assert r1.type == "registered"
            assert r2.type == "registered"

            assert len(registry.list_workers()) == 2

            # Route execute to specific workspace
            conn = registry.get_for_workspace("beta")
            assert conn is not None
            msg = WsMessage(type="execute", payload={"request": {"target": "beta-only"}})
            await registry.send_to_worker(conn.info.worker_id, msg)
            raw = await asyncio.wait_for(ws2.recv(), timeout=2.0)
            received = WsMessage.model_validate_json(raw)
            assert received.payload["request"]["target"] == "beta-only"

        await asyncio.sleep(0.1)
        assert len(registry.list_workers()) == 0
    finally:
        server.should_exit = True
        await server_task


@pytest.mark.asyncio
async def test_gateway_waits_for_worker_to_connect():
    app, registry = _create_gateway_app()
    server, port, server_task = await _start_server(app)

    try:
        async def _delayed_connect():
            await asyncio.sleep(0.15)
            ws = await websockets.connect(f"ws://127.0.0.1:{port}/ws/worker")
            await ws.send(_ws_msg("register", {"worker_id": "w-late", "workspace": "lazy"}))
            await ws.recv()
            return ws

        connect_task = asyncio.create_task(_delayed_connect())
        conn = await registry.wait_for_worker("lazy", timeout=5.0)
        assert conn.info.worker_id == "w-late"

        ws = await connect_task
        await ws.close()
    finally:
        server.should_exit = True
        await server_task


@pytest.mark.asyncio
async def test_send_and_wait_request_reply():
    """Gateway sends a command, worker responds, gateway gets the result."""
    app, registry = _create_gateway_app()
    server, port, server_task = await _start_server(app)

    try:
        async with websockets.connect(f"ws://127.0.0.1:{port}/ws/worker") as ws:
            await ws.send(_ws_msg("register", {"worker_id": "w-rr", "workspace": "rr-test"}))
            await ws.recv()

            async def _worker_respond():
                raw = await asyncio.wait_for(ws.recv(), timeout=5.0)
                cmd = WsMessage.model_validate_json(raw)
                assert cmd.type == "pool_status"
                assert cmd.request_id != ""
                resp = WsResponse(
                    request_id=cmd.request_id,
                    ok=True,
                    payload={"active": 2, "pending": 3},
                )
                await ws.send(resp.model_dump_json())

            respond_task = asyncio.create_task(_worker_respond())
            msg = WsMessage(type="pool_status")
            result = await registry.send_and_wait("w-rr", msg, timeout=5.0)
            assert result.ok is True
            assert result.payload["active"] == 2
            assert result.payload["pending"] == 3
            await respond_task
    finally:
        server.should_exit = True
        await server_task


@pytest.mark.asyncio
async def test_send_and_wait_worker_disconnect_cancels_future():
    """If worker disconnects mid-request, the pending future raises."""
    app, registry = _create_gateway_app()
    server, port, server_task = await _start_server(app)

    try:
        ws = await websockets.connect(f"ws://127.0.0.1:{port}/ws/worker")
        await ws.send(_ws_msg("register", {"worker_id": "w-dc", "workspace": "dc-test"}))
        await ws.recv()

        msg = WsMessage(type="pool_status")
        # Start waiting, then disconnect
        wait_task = asyncio.create_task(registry.send_and_wait("w-dc", msg, timeout=10.0))
        await asyncio.sleep(0.05)
        await ws.close()
        await asyncio.sleep(0.2)

        with pytest.raises(RuntimeError, match="disconnected"):
            await wait_task
    finally:
        server.should_exit = True
        await server_task
