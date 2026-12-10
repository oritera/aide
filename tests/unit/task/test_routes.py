"""Tests for Task API routes — HTTP layer."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from intent_claw.gateway.routes.tasks import task_router
from intent_claw.ingress.gateway import ExecutionGateway
from intent_claw.store import init_global_db, reset_engines, set_global_root
from intent_claw.worker.registry import WorkerRegistry


def _make_deps(tmp_path: Path, **overrides: Any) -> SimpleNamespace:
    reset_engines()
    set_global_root(tmp_path)
    init_global_db()

    config_root = tmp_path / "ws"
    (config_root / "tasks").mkdir(parents=True)
    (config_root / ".aide" / "sessions").mkdir(parents=True)

    workspace_manager = overrides.pop("workspace_manager", None)
    if workspace_manager is None:
        workspace_manager = MagicMock()
        workspace_manager.get_workspace = MagicMock(return_value=SimpleNamespace(name="ws"))
        workspace_manager.resolve_config_root = MagicMock(return_value=config_root)
        workspace_manager.resolve_data_root = MagicMock(return_value=config_root)
        workspace_manager.get_instance = MagicMock(return_value=None)

    gateway = overrides.pop("gateway", None)
    if gateway is None:
        gateway = ExecutionGateway(workspace_manager, default_workspace="ws")

    return SimpleNamespace(
        workspace_manager=workspace_manager,
        event_bus=overrides.pop("event_bus", MagicMock()),
        cron_scheduler=overrides.pop("cron_scheduler", MagicMock()),
        channel_manager=MagicMock(),
        gateway=gateway,
        channel_store=overrides.pop("channel_store", MagicMock()),
        connector_manager=overrides.pop("connector_manager", MagicMock()),
    )


def _make_client(tmp_path: Path, **overrides: Any) -> TestClient:
    app = FastAPI()
    app.state.deps = _make_deps(tmp_path, **overrides)
    app.state.worker_registry = WorkerRegistry()
    app.include_router(task_router)
    return TestClient(app)


class TestTaskRoutes:
    def test_list_empty(self, tmp_path: Path) -> None:
        client = _make_client(tmp_path)
        resp = client.get("/workspaces/ws/tasks")
        assert resp.status_code == 200
        assert resp.json() == []

    def test_create_and_list(self, tmp_path: Path) -> None:
        client = _make_client(tmp_path)
        resp = client.post("/workspaces/ws/tasks", json={
            "name": "my-task",
            "description": "Test task",
            "task_md": "你是一个分析师",
        })
        assert resp.status_code == 200
        task_id = resp.json()["id"]
        assert resp.json()["ok"] is True

        resp = client.get("/workspaces/ws/tasks")
        tasks = resp.json()
        assert len(tasks) == 1
        assert tasks[0]["id"] == task_id
        assert tasks[0]["name"] == "my-task"

    def test_get_task(self, tmp_path: Path) -> None:
        client = _make_client(tmp_path)
        resp = client.post("/workspaces/ws/tasks", json={"name": "get-me"})
        task_id = resp.json()["id"]

        resp = client.get(f"/workspaces/ws/tasks/{task_id}")
        assert resp.status_code == 200
        assert resp.json()["name"] == "get-me"

    def test_get_task_not_found(self, tmp_path: Path) -> None:
        client = _make_client(tmp_path)
        resp = client.get("/workspaces/ws/tasks/nonexistent")
        assert resp.status_code == 404

    def test_update_task(self, tmp_path: Path) -> None:
        client = _make_client(tmp_path)
        resp = client.post("/workspaces/ws/tasks", json={"name": "update-me"})
        task_id = resp.json()["id"]

        resp = client.put(f"/workspaces/ws/tasks/{task_id}", json={"description": "Updated"})
        assert resp.status_code == 200
        assert resp.json()["ok"] is True

    def test_delete_task(self, tmp_path: Path) -> None:
        client = _make_client(tmp_path)
        resp = client.post("/workspaces/ws/tasks", json={"name": "delete-me"})
        task_id = resp.json()["id"]

        resp = client.delete(f"/workspaces/ws/tasks/{task_id}")
        assert resp.status_code == 200

        resp = client.get(f"/workspaces/ws/tasks/{task_id}")
        assert resp.status_code == 404

    def test_enable_disable(self, tmp_path: Path) -> None:
        client = _make_client(tmp_path)
        resp = client.post("/workspaces/ws/tasks", json={"name": "toggle"})
        task_id = resp.json()["id"]

        resp = client.put(f"/workspaces/ws/tasks/{task_id}/disable")
        assert resp.json()["ok"] is True

        resp = client.put(f"/workspaces/ws/tasks/{task_id}/enable")
        assert resp.json()["ok"] is True

    def test_create_duplicate_returns_409(self, tmp_path: Path) -> None:
        client = _make_client(tmp_path)
        client.post("/workspaces/ws/tasks", json={"name": "dup"})
        resp = client.post("/workspaces/ws/tasks", json={"name": "dup"})
        assert resp.status_code == 409

    def test_workspace_not_found(self, tmp_path: Path) -> None:
        workspace_manager = MagicMock()
        workspace_manager.get_workspace = MagicMock(return_value=None)
        client = _make_client(tmp_path, workspace_manager=workspace_manager)

        resp = client.get("/workspaces/unknown/tasks")
        assert resp.status_code == 404


