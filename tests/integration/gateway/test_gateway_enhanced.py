"""End-to-end tests for gateway enhancements:
- CronStore SQLite persistence
- CronScheduler persistence integration
- Gateway routes: /health, /channels, /catalog
- Workspace CRUD and lifecycle
- Cron CRUD with persistence
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from intent_core.models.agent import AgentResponse
from intent_core.runtime.event import EventBus
from intent_claw.ingress.channel_manager import ChannelManager
from intent_claw.cron.store import CronStore
from intent_claw.cron.scheduler import CronScheduler
from intent_claw.gateway.app import create_app
from intent_claw.workspace.manager import WorkspaceManager


# ── Fixtures ──────────────────────────────────────────────────────────

def _mock_executor():
    ex = MagicMock()
    ex.run = AsyncMock(return_value=AgentResponse(message="mock reply", raw_response="mock reply", usage={}))
    ex.disconnect = AsyncMock()
    return ex


def _make_app(tmp_path: Path, event_bus: EventBus | None = None):
    """Build a fully-wired FastAPI app with mocked executor."""
    from intent_core.config.manager import AideConfig
    from intent_claw.ingress.gateway import ExecutionGateway
    from intent_claw.ingress.store import ChannelStore
    from intent_claw.store import init_global_db, set_global_root

    set_global_root(tmp_path)
    init_global_db()

    eb = event_bus or EventBus()
    ex = _mock_executor()
    config = AideConfig(claw={"workspace": str(tmp_path)})
    cron = CronScheduler()

    workspace_manager = WorkspaceManager(
        config=config, executor=ex,
        event_bus=eb, cron_scheduler=cron,
    )

    gateway = ExecutionGateway(workspace_manager)
    cron.bind(gateway)
    workspace_manager.set_gateway(gateway)
    channel_store = ChannelStore()
    channel_manager = ChannelManager(eb, gateway)

    app = create_app(
        workspace_manager=workspace_manager,
        event_bus=eb,
        cron_scheduler=cron,
        channel_manager=channel_manager,
        gateway=gateway,
        channel_store=channel_store,
        enable_worker_registry=False,
    )
    return app, cron, channel_manager, workspace_manager, eb


# ── 1. CronStore SQLite round-trip ────────────────────────────────────

class TestCronStore:
    @pytest.fixture(autouse=True)
    def setup_db(self, tmp_path):
        from intent_claw.store import init_global_db, set_global_root, reset_engines
        set_global_root(tmp_path)
        init_global_db()
        yield
        reset_engines()

    def test_save_load_delete(self):
        store = CronStore()

        store.save("j1", "*/5 * * * *", "hello", "test-job")
        jobs = store.load_all()
        assert len(jobs) == 1
        assert jobs[0].id == "j1"
        assert jobs[0].cron_expr == "*/5 * * * *"
        assert jobs[0].prompt == "hello"
        assert jobs[0].name == "test-job"
        assert jobs[0].created_at != ""

        store.delete("j1")
        assert len(store.load_all()) == 0

    def test_save_multiple_and_overwrite(self):
        store = CronStore()

        store.save("a", "0 * * * *", "p1", "n1")
        store.save("b", "0 0 * * *", "p2", "n2")
        assert len(store.load_all()) == 2

        # overwrite existing
        store.save("a", "1 * * * *", "p1-updated", "n1")
        jobs = {j.id: j for j in store.load_all()}
        assert len(jobs) == 2
        assert jobs["a"].cron_expr == "1 * * * *"
        assert jobs["a"].prompt == "p1-updated"

    def test_delete_nonexistent(self):
        store = CronStore()
        store.delete("nope")  # should not raise


# ── 2. Gateway HTTP endpoints ─────────────────────────────────────────

class TestGatewayRoutes:
    @pytest.fixture
    async def client(self, tmp_path):
        app, cron, channel_manager, workspace_manager, eb = _make_app(tmp_path)
        await cron.start()
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            yield c
        await cron.stop()
        from intent_claw.store import reset_engines
        reset_engines()

    async def test_health(self, client):
        r = await client.get("/health")
        assert r.status_code == 200
        data = r.json()
        assert data["status"] == "ok"
        assert "uptime" in data

    async def test_channels_empty(self, client):
        r = await client.get("/channels")
        assert r.status_code == 200
        assert r.json()["channels"] == []

    async def test_cron_list(self, client):
        r = await client.get("/cron")
        assert r.status_code == 200
        assert isinstance(r.json()["jobs"], list)


# ── 3. Workspace CRUD ─────────────────────────────────────────────────

class TestWorkspaceCRUD:
    @pytest.fixture
    async def client(self, tmp_path):
        app, cron, channel_manager, workspace_manager, eb = _make_app(tmp_path)
        await cron.start()
        self._tmp_path = tmp_path
        self._cron = cron
        self._workspace_manager = workspace_manager
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            yield c
        await cron.stop()
        from intent_claw.store import reset_engines
        reset_engines()

    def _make_project(self, name: str) -> Path:
        import subprocess
        project = self._tmp_path / name
        project.mkdir()
        subprocess.run(["git", "init"], cwd=str(project), capture_output=True)
        subprocess.run(["git", "commit", "--allow-empty", "-m", "initial"], cwd=str(project), capture_output=True)
        return project

    async def test_create_and_list(self, client):
        project = self._make_project("test-project")
        r = await client.post("/workspaces", json={
            "name": "test-ws", "description": "test",
            "project_root": str(project),
        })
        assert r.status_code == 201
        data = r.json()
        assert data["name"] == "test-ws"
        assert data["description"] == "test"
        assert data["project_root"] == str(project)

        r = await client.get("/workspaces")
        assert r.status_code == 200
        workspaces = r.json()["workspaces"]
        assert len(workspaces) == 1
        assert workspaces[0]["name"] == "test-ws"

    async def test_get_workspace(self, client):
        project = self._make_project("ws1-project")
        await client.post("/workspaces", json={
            "name": "ws1", "project_root": str(project),
        })
        r = await client.get("/workspaces/ws1")
        assert r.status_code == 200
        assert r.json()["name"] == "ws1"

    async def test_get_not_found(self, client):
        r = await client.get("/workspaces/nonexistent")
        assert r.status_code == 404

    async def test_update_workspace(self, client):
        project = self._make_project("ws2-project")
        await client.post("/workspaces", json={
            "name": "ws2", "project_root": str(project),
        })
        r = await client.put("/workspaces/ws2", json={"description": "updated"})
        assert r.status_code == 200
        assert r.json()["description"] == "updated"

    async def test_delete_workspace(self, client):
        project = self._make_project("ws3-project")
        await client.post("/workspaces", json={
            "name": "ws3", "project_root": str(project),
        })
        r = await client.delete("/workspaces/ws3")
        assert r.status_code == 200
        assert r.json()["deleted"] is True

        r = await client.get("/workspaces/ws3")
        assert r.status_code == 404

    async def test_duplicate_create(self, client):
        project = self._make_project("dup-project")
        await client.post("/workspaces", json={
            "name": "dup", "project_root": str(project),
        })
        r = await client.post("/workspaces", json={
            "name": "dup", "project_root": str(project),
        })
        assert r.status_code == 201


class TestWorkspaceProjectRoot:
    @pytest.fixture
    async def setup(self, tmp_path):
        app, cron, channel_manager, workspace_manager, eb = _make_app(tmp_path)
        await cron.start()
        transport = ASGITransport(app=app)
        import subprocess
        project_dir = tmp_path / "my-project"
        project_dir.mkdir()
        subprocess.run(["git", "init"], cwd=str(project_dir), capture_output=True)
        subprocess.run(["git", "commit", "--allow-empty", "-m", "initial"], cwd=str(project_dir), capture_output=True)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            yield c, workspace_manager, project_dir
        await cron.stop()
        from intent_claw.store import reset_engines
        reset_engines()

    async def test_create_with_project_root(self, setup):
        client, mgr, project_dir = setup
        r = await client.post("/workspaces", json={
            "name": "attached", "project_root": str(project_dir),
        })
        assert r.status_code == 201
        data = r.json()
        assert data["project_root"] == str(project_dir)

        # Verify config_root resolved
        config_root = mgr.resolve_config_root("attached")
        assert config_root == project_dir.resolve() / ".aide"

        # Verify config subdirs created inside the unified .aide workspace root.
        ws_dir = project_dir / ".aide"
        assert (ws_dir / "skills").is_dir()
        assert (ws_dir / "patterns").is_dir()
        assert (ws_dir / "connectors").is_dir()
        assert (ws_dir / "tools").is_dir()

    async def test_skill_written_to_workspace_dir(self, setup):
        client, mgr, project_dir = setup
        await client.post("/workspaces", json={
            "name": "attached", "project_root": str(project_dir),
        })
        r = await client.put("/workspaces/attached/skills/test_skill", json={
            "content": "# Test skill content",
            "description": "A test skill",
        })
        assert r.status_code == 200
        skill_file = project_dir / ".aide" / "skills" / "test_skill" / "SKILL.md"
        assert skill_file.exists()
        assert "Test skill content" in skill_file.read_text(encoding="utf-8")


# ── 4. Workspace status ──────────────────────────────────────────────

class TestWorkspaceStatus:
    @pytest.fixture
    async def client(self, tmp_path):
        app, cron, channel_manager, workspace_manager, eb = _make_app(tmp_path)
        await cron.start()
        self._tmp_path = tmp_path
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            yield c
        await workspace_manager.stop()
        await cron.stop()
        from intent_claw.store import reset_engines
        reset_engines()

    async def test_status_not_started(self, client):
        import subprocess
        project = self._tmp_path / "idle-project"
        project.mkdir()
        subprocess.run(["git", "init"], cwd=str(project), capture_output=True)
        subprocess.run(["git", "commit", "--allow-empty", "-m", "initial"], cwd=str(project), capture_output=True)
        await client.post("/workspaces", json={
            "name": "idle", "project_root": str(project),
        })
        r = await client.get("/workspaces/idle/status")
        assert r.status_code == 200
        data = r.json()
        assert data["enabled"] is False
        assert data["loop_running"] is False

    async def test_status_not_found(self, client):
        r = await client.get("/workspaces/nope/status")
        assert r.status_code == 404


# ── 5. Catalog ───────────────────────────────────────────────────────

class TestCatalog:
    @pytest.fixture
    async def client(self, tmp_path):
        app, cron, channel_manager, workspace_manager, eb = _make_app(tmp_path)
        await cron.start()
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            yield c
        await cron.stop()
        from intent_claw.store import reset_engines
        reset_engines()

    async def test_catalog_returns_structure(self, client):
        r = await client.get("/workspaces/catalog")
        assert r.status_code == 200
        data = r.json()
        assert "patterns" in data
        assert "skills" in data
        assert "tools" in data
        assert "connectors" in data


# ── 6. Channels with registered channel ───────────────────────────────

class TestChannelsEndpoint:
    async def test_channels_with_dummy(self, tmp_path):
        from intent_claw.channels.base import BaseChannel
        from intent_claw.models.ingress import SourceConfig

        class DummyChannel(BaseChannel):
            async def start(self, event_bus): pass
            async def stop(self): pass
            async def send(self, msg): pass

        app, cron, channel_manager, workspace_manager, eb = _make_app(tmp_path)
        channel_manager.add("telegram", DummyChannel(SourceConfig(name="telegram")))
        channel_manager.add("dingtalk", DummyChannel(SourceConfig(name="dingtalk")))
        await cron.start()

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            r = await c.get("/channels")

        data = r.json()
        names = [ch["name"] for ch in data["channels"]]
        assert "telegram" in names
        assert "dingtalk" in names
        assert all(ch["enabled"] is True for ch in data["channels"])

        await cron.stop()
        from intent_claw.store import reset_engines
        reset_engines()

    async def test_put_github_channel_starts(self, tmp_path):
        app, cron, channel_manager, workspace_manager, eb = _make_app(tmp_path)
        await cron.start()

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            r = await c.put("/channels/github", json={
                "type": "github",
                "enabled": True,
                "token": "test-token",
                "repo": "owner/repo",
            })

        data = r.json()
        assert r.status_code == 200
        assert data["saved"] is True
        assert data["started"] is True
        assert "error" not in data
        assert channel_manager.get("github") is not None

        await cron.stop()
        from intent_claw.store import reset_engines
        reset_engines()
