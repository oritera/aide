"""E2E tests for Task system — real FastAPI + real AgentLoop + mock LLM.

Run with: pytest tests/task/test_e2e.py -v
"""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from httpx import ASGITransport, AsyncClient

from intent_core.config.manager import AideConfig
from intent_core.models.agent import AgentResponse
from intent_core.models.event import TaskCustomEvent
from intent_core.runtime.event import EventBus
from intent_claw.cron.scheduler import CronScheduler
from intent_claw.gateway.app import create_app
from intent_claw.ingress.channel_manager import ChannelManager
from intent_claw.ingress.gateway import ExecutionGateway
from intent_claw.store import init_global_db, init_workspace_db, reset_engines, set_global_root
from intent_claw.workspace.manager import WorkspaceManager


def _mock_executor():
    ex = MagicMock()
    ex.run = AsyncMock(return_value=AgentResponse(
        message="mock reply", raw_response="mock reply", usage={},
    ))
    ex.disconnect = AsyncMock()
    ex.event_bus = None
    ex._registry = None
    return ex


def _init_workspace_dir(root: Path, name: str) -> Path:
    ws = root / name
    ws.mkdir(parents=True, exist_ok=True)
    for d in ("memory", "sessions", "skills", "patterns", "connectors", "tasks"):
        (ws / d).mkdir(exist_ok=True)
    (ws / ".aide" / "sessions").mkdir(parents=True, exist_ok=True)
    return ws


def _init_git(path: Path) -> None:
    subprocess.run(["git", "init"], cwd=str(path), capture_output=True, check=True)
    subprocess.run(
        ["git", "commit", "--allow-empty", "-m", "initial"],
        cwd=str(path), capture_output=True, check=True,
    )


def _make_app(tmp_path: Path):
    reset_engines()
    set_global_root(tmp_path)
    init_global_db()

    ws = _init_workspace_dir(tmp_path, "ws1")
    _init_git(ws)
    init_workspace_db(ws)

    resource_root = tmp_path / ".managed-resources"
    resource_root.mkdir(exist_ok=True)

    eb = EventBus()
    executor = _mock_executor()
    cron = CronScheduler()
    config = AideConfig(claw={"workspace": str(ws)})

    wm = WorkspaceManager(
        config=config, executor=executor, event_bus=eb,
        cron_scheduler=cron, resource_root=resource_root,
    )
    gateway = ExecutionGateway(wm, default_workspace="ws1")
    cron.bind(gateway)
    channel_manager = ChannelManager(eb, gateway)

    wm.create_workspace(name="ws1", project_root=str(ws))

    app = create_app(
        workspace_manager=wm, event_bus=eb, cron_scheduler=cron,
        channel_manager=channel_manager, gateway=gateway,
        enable_worker_registry=False,
    )
    return app, cron, wm, executor


@pytest.fixture
async def client(tmp_path):
    app, cron, wm, executor = _make_app(tmp_path)
    await cron.start()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test", timeout=30) as c:
        yield c
    await wm.stop()
    await cron.stop()
    await executor.disconnect()


class TestTaskE2E:
    @pytest.mark.asyncio
    async def test_create_run_verify(self, client: AsyncClient) -> None:
        """Full pipeline: create task → run → verify."""

        # Create task
        resp = await client.post("/workspaces/ws1/tasks", json={
            "name": "e2e-task",
            "description": "E2E test",
            "task_md": "你是一个安全分析师，分析用户提供的数据。",
            "session_mode": "new",
        })
        assert resp.status_code == 200
        task_id = resp.json()["id"]

        # Run task with source_data as user message
        resp = await client.post(f"/workspaces/ws1/tasks/{task_id}/run", json={
            "source_data": "CVE-2025-1234",
        })
        assert resp.status_code == 200
        assert resp.json()["session_id"].startswith("e2e-task:")

        # Verify task status
        deadline = asyncio.get_running_loop().time() + 2.0
        run_count = 0
        while asyncio.get_running_loop().time() < deadline:
            resp = await client.get(f"/workspaces/ws1/tasks/{task_id}")
            run_count = resp.json()["run_count"]
            if run_count >= 1:
                break
            await asyncio.sleep(0.1)
        assert run_count >= 1

    @pytest.mark.asyncio
    async def test_persistent_session(self, client: AsyncClient) -> None:
        """Persistent mode: multiple runs share the same session."""

        resp = await client.post("/workspaces/ws1/tasks", json={
            "name": "persistent-task",
            "task_md": "Monitor and analyze.",
            "session_mode": "persistent",
        })
        assert resp.status_code == 200
        task_id = resp.json()["id"]

        await client.post(f"/workspaces/ws1/tasks/{task_id}/run", json={"source_data": "check 1"})
        await client.post(f"/workspaces/ws1/tasks/{task_id}/run", json={"source_data": "check 2"})
        deadline = asyncio.get_running_loop().time() + 2.0
        run_count = 0
        while asyncio.get_running_loop().time() < deadline:
            resp = await client.get(f"/workspaces/ws1/tasks/{task_id}")
            run_count = resp.json()["run_count"]
            if run_count >= 2:
                break
            await asyncio.sleep(0.1)
        assert run_count >= 2

    @pytest.mark.asyncio
    async def test_crud_lifecycle(self, client: AsyncClient) -> None:
        """Full CRUD: create → list → update → delete."""

        resp = await client.post("/workspaces/ws1/tasks", json={
            "name": "lifecycle",
            "description": "Original",
        })
        task_id = resp.json()["id"]

        resp = await client.get("/workspaces/ws1/tasks")
        names = [t["name"] for t in resp.json()]
        assert "lifecycle" in names

        resp = await client.put(f"/workspaces/ws1/tasks/{task_id}", json={
            "description": "Updated",
        })
        assert resp.json()["ok"] is True

        resp = await client.get(f"/workspaces/ws1/tasks/{task_id}")
        assert resp.json()["description"] == "Updated"

        resp = await client.delete(f"/workspaces/ws1/tasks/{task_id}")
        assert resp.json()["ok"] is True

        resp = await client.get(f"/workspaces/ws1/tasks/{task_id}")
        assert resp.status_code == 404


class TestDefaultTask:
    def test_default_task_name_constant(self) -> None:
        from intent_claw.session.identity import DEFAULT_TASK_NAME
        assert DEFAULT_TASK_NAME == "__default__"


class TestTaskCustomEvent:
    def test_model_creation(self) -> None:
        event = TaskCustomEvent(
            task_name="my-task",
            event_name="progress",
            data={"percent": 75},
        )
        assert event.event_name == "progress"

    def test_sse_format(self) -> None:
        from intent_claw.gateway.services.sse_service import format_sse_event

        event = TaskCustomEvent(
            task_name="my-task",
            event_name="chart",
            data={"labels": ["a", "b"]},
        )
        result = format_sse_event(event)
        assert result is not None
        assert "event: task_event" in result
        assert "chart" in result


