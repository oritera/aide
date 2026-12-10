"""Tests for WorkerRegistry — register, unregister, lookup, wait."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from intent_claw.worker.connection import WorkerInfo, WorkerStatus
from intent_claw.worker.protocol import WsMessage
from intent_claw.worker.registry import WorkerRegistry


def _mock_ws() -> MagicMock:
    ws = MagicMock()
    ws.send_text = AsyncMock()
    return ws


class TestRegisterUnregister:
    def test_register_returns_info(self):
        reg = WorkerRegistry()
        info = reg.register("w-1", "my-ws", _mock_ws(), pid=123)
        assert info.worker_id == "w-1"
        assert info.workspace == "my-ws"
        assert info.status == WorkerStatus.CONNECTED
        assert info.pid == 123
        assert info.connected_at != ""

    def test_list_workers(self):
        reg = WorkerRegistry()
        reg.register("w-1", "ws-a", _mock_ws())
        reg.register("w-2", "ws-b", _mock_ws())
        workers = reg.list_workers()
        assert len(workers) == 2
        assert {w.worker_id for w in workers} == {"w-1", "w-2"}

    def test_unregister_removes_worker(self):
        reg = WorkerRegistry()
        reg.register("w-1", "ws-a", _mock_ws())
        assert len(reg.list_workers()) == 1
        reg.unregister("w-1")
        assert len(reg.list_workers()) == 0

    def test_unregister_nonexistent_is_noop(self):
        reg = WorkerRegistry()
        reg.unregister("does-not-exist")

    def test_get_for_workspace(self):
        reg = WorkerRegistry()
        ws = _mock_ws()
        reg.register("w-1", "ws-a", ws)
        conn = reg.get_for_workspace("ws-a")
        assert conn is not None
        assert conn.info.worker_id == "w-1"
        assert conn.ws is ws

    def test_get_for_workspace_not_found(self):
        reg = WorkerRegistry()
        assert reg.get_for_workspace("no-such") is None

    def test_get_after_unregister(self):
        reg = WorkerRegistry()
        reg.register("w-1", "ws-a", _mock_ws())
        reg.unregister("w-1")
        assert reg.get_for_workspace("ws-a") is None

    def test_re_register_same_workspace(self):
        reg = WorkerRegistry()
        reg.register("w-old", "ws-a", _mock_ws())
        reg.register("w-new", "ws-a", _mock_ws())
        conn = reg.get_for_workspace("ws-a")
        assert conn is not None
        assert conn.info.worker_id == "w-new"
        assert len(reg.list_workers()) == 2  # old still in _workers by id

    def test_unregister_old_worker_preserves_new_workspace_mapping(self):
        reg = WorkerRegistry()
        reg.register("w-old", "ws-a", _mock_ws())
        reg.register("w-new", "ws-a", _mock_ws())

        reg.unregister("w-old")

        conn = reg.get_for_workspace("ws-a")
        assert conn is not None
        assert conn.info.worker_id == "w-new"

    def test_unregister_latest_worker_falls_back_to_remaining_workspace_worker(self):
        reg = WorkerRegistry()
        reg.register("w-old", "ws-a", _mock_ws())
        reg.register("w-new", "ws-a", _mock_ws())

        reg.unregister("w-new")

        conn = reg.get_for_workspace("ws-a")
        assert conn is not None
        assert conn.info.worker_id == "w-old"


class TestTouch:
    def test_touch_updates_heartbeat(self):
        reg = WorkerRegistry()
        info = reg.register("w-1", "ws-a", _mock_ws())
        old_hb = info.last_heartbeat
        reg.touch("w-1")
        assert reg._workers["w-1"].info.last_heartbeat >= old_hb


class TestSendToWorker:
    @pytest.mark.asyncio
    async def test_send_to_connected_worker(self):
        reg = WorkerRegistry()
        ws = _mock_ws()
        reg.register("w-1", "ws-a", ws)
        msg = WsMessage(type="execute", payload={"request": {}})
        await reg.send_to_worker("w-1", msg)
        ws.send_text.assert_called_once()
        import json
        sent = json.loads(ws.send_text.call_args[0][0])
        assert sent["type"] == "execute"

    @pytest.mark.asyncio
    async def test_send_to_missing_worker_raises(self):
        reg = WorkerRegistry()
        msg = WsMessage(type="ping")
        with pytest.raises(RuntimeError, match="not connected"):
            await reg.send_to_worker("w-nope", msg)


class TestWaitForWorker:
    @pytest.mark.asyncio
    async def test_returns_immediately_if_connected(self):
        reg = WorkerRegistry()
        reg.register("w-1", "ws-a", _mock_ws())
        conn = await reg.wait_for_worker("ws-a", timeout=1.0)
        assert conn.info.worker_id == "w-1"

    @pytest.mark.asyncio
    async def test_waits_then_returns(self):
        reg = WorkerRegistry()

        async def _delayed_register():
            await asyncio.sleep(0.05)
            reg.register("w-1", "ws-a", _mock_ws())

        task = asyncio.create_task(_delayed_register())
        conn = await reg.wait_for_worker("ws-a", timeout=2.0)
        assert conn.info.worker_id == "w-1"
        await task

    @pytest.mark.asyncio
    async def test_timeout_raises(self):
        reg = WorkerRegistry()
        with pytest.raises(TimeoutError, match="did not connect"):
            await reg.wait_for_worker("ws-a", timeout=0.05)
