from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest

from intent_claw.ioa.models import Node
from intent_claw.ioa.task_identity import (
    TaskIOANodeStore,
    ensure_task_ioa_node,
    resolve_task_from_ioa_node,
)
from intent_claw.store import get_global_engine, init_global_db, reset_engines, set_global_root


class _FakeIOAClient:
    def __init__(self, base_url: str, **kwargs: object) -> None:
        self.base_url = base_url
        self.token: str | None = kwargs.get("token")
        self.node_id: str | None = kwargs.get("node_id")
        self._register_resp: dict[str, Any] = {}
        self._nodes: dict[str, Node] = {}

    async def register(self, access_key: str, name: str, meta: dict[str, Any] | None = None) -> dict[str, Any]:
        resp = {"id": f"node-{name}", "name": name, "token": f"tok-{name}"}
        self._register_resp = resp
        self.token = resp["token"]
        self.node_id = resp["id"]
        return resp

    async def get_node(self, node_id: str) -> Node:
        if node_id in self._nodes:
            return self._nodes[node_id]
        request = httpx.Request("GET", f"{self.base_url}/nodes/{node_id}")
        response = httpx.Response(404, request=request)
        raise httpx.HTTPStatusError("not found", request=request, response=response)

    async def close(self) -> None:
        pass


@pytest.fixture(autouse=True)
def _patch_ioa_client(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("intent_claw.ioa.client.IOAClient", _FakeIOAClient)


@pytest.mark.anyio
async def test_ensure_task_ioa_node_persists_internal_mapping(tmp_path) -> None:
    reset_engines()
    set_global_root(tmp_path)
    init_global_db()
    try:
        node_id, token = await ensure_task_ioa_node(
            "http://ioa.test", "test-ak", "ws", "task-1",
        )

        assert node_id == "node-aide.task.ws.task-1"
        assert token == "tok-aide.task.ws.task-1"
        record = TaskIOANodeStore().get("ws", "task-1")
        assert record is not None
        assert record.ioa_node_id == node_id
        assert record.ioa_token == token
        assert record.node_name == "aide.task.ws.task-1"
        assert resolve_task_from_ioa_node(node_id) == record

        node_id2, token2 = await ensure_task_ioa_node(
            "http://ioa.test", "test-ak", "ws", "task-1",
        )
        assert node_id2 == node_id
        assert token2 == token
    finally:
        reset_engines()


@pytest.mark.anyio
async def test_ensure_task_ioa_node_rebuilds_stale_internal_mapping(tmp_path) -> None:
    reset_engines()
    set_global_root(tmp_path)
    init_global_db()
    try:
        store = TaskIOANodeStore()
        store.save("ws", "task-1", "missing-node", "aide.task.ws.task-1", ioa_token="stale-tok")

        node_id, token = await ensure_task_ioa_node(
            "http://ioa.test", "test-ak", "ws", "task-1",
        )

        assert node_id == "node-aide.task.ws.task-1"
        assert token == "tok-aide.task.ws.task-1"
        record = TaskIOANodeStore().get("ws", "task-1")
        assert record is not None
        assert record.ioa_node_id == node_id
        assert record.ioa_token == token
    finally:
        reset_engines()


def test_task_ioa_store_migrates_legacy_tokenless_schema(tmp_path) -> None:
    reset_engines()
    set_global_root(tmp_path)
    try:
        engine = get_global_engine()
        with engine.begin() as conn:
            conn.exec_driver_sql(
                """
                CREATE TABLE IF NOT EXISTS task_ioa_nodes (
                    workspace VARCHAR NOT NULL,
                    task_id VARCHAR NOT NULL,
                    ioa_node_id VARCHAR NOT NULL,
                    node_name VARCHAR NOT NULL,
                    created_at VARCHAR NOT NULL,
                    updated_at VARCHAR NOT NULL,
                    PRIMARY KEY (workspace, task_id)
                )
                """
            )

        store = TaskIOANodeStore()
        record = store.save("ws", "task-legacy", "node-legacy", "aide.task.ws.task-legacy", ioa_token="tok-legacy")

        assert record.ioa_token == "tok-legacy"
        assert store.get("ws", "task-legacy").ioa_token == "tok-legacy"
    finally:
        reset_engines()
