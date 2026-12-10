"""Unit tests for gateway app wiring and route behavior."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import ANY, AsyncMock, MagicMock

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from intent_core.models.agent import AgentResponse

from intent_claw.gateway.app import create_app
from intent_claw.gateway.deps import (
    AppDependencies,
    _get_deps,
    get_channel_manager,
    get_connector_manager,
    get_cron_scheduler,
    get_event_bus,
    get_gateway,
    get_channel_store,
    get_workspace_manager,
)
from intent_claw.gateway.routes import (
    cron_router,
    memory_router,
    pattern_router,
    platform_router,
    registry_router,
    resource_router,
    skill_router,
    task_router,
    workspace_router,
)
from intent_claw.models.gateway import CronJobInfo
from intent_claw.models.workspace import (
    Catalog,
    CatalogItem,
    CatalogSkill,
    CatalogTool,
    WorkspaceInfo,
    WorkspaceStatus,
)
from intent_claw.registry.base import RegistrySkillInfo


def _make_deps(**overrides: Any) -> AppDependencies:
    channel_manager = overrides.pop("channel_manager", MagicMock())
    channel_manager.channels = getattr(channel_manager, "channels", {})
    channel_manager._channels = getattr(channel_manager, "_channels", {})
    return AppDependencies(
        workspace_manager=overrides.pop("workspace_manager", MagicMock()),
        event_bus=overrides.pop("event_bus", MagicMock()),
        cron_scheduler=overrides.pop("cron_scheduler", MagicMock()),
        channel_manager=channel_manager,
        gateway=overrides.pop(
            "gateway",
            SimpleNamespace(
                deliver=AsyncMock(return_value=AgentResponse(message="ok"))
            ),
        ),
        channel_store=overrides.pop("channel_store", MagicMock()),
        connector_manager=overrides.pop("connector_manager", MagicMock()),
    )


def _make_client(*routers, deps: AppDependencies | None = None) -> TestClient:
    app = FastAPI()
    app.state.deps = deps or _make_deps()
    for router in routers:
        app.include_router(router)
    return TestClient(app)


class TestGatewayAppAndDeps:
    def test_create_app_sets_state_and_registers_routes(self) -> None:
        from intent_config import AideConfig

        workspace_manager = MagicMock()
        workspace_manager.config = AideConfig()
        workspace_manager.runtime_state = None
        event_bus = MagicMock()
        cron_scheduler = MagicMock()
        channel_manager = MagicMock()
        gateway = MagicMock()
        channel_store = MagicMock()
        connector_manager = MagicMock()

        app = create_app(
            workspace_manager=workspace_manager,
            event_bus=event_bus,
            cron_scheduler=cron_scheduler,
            channel_manager=channel_manager,
            gateway=gateway,
            channel_store=channel_store,
            connector_manager=connector_manager,
        )

        assert app.title == "intent-claw gateway"
        assert app.state.deps.workspace_manager is workspace_manager
        assert app.state.deps.event_bus is event_bus
        assert app.state.deps.cron_scheduler is cron_scheduler
        assert app.state.deps.channel_manager is channel_manager
        assert app.state.deps.gateway is gateway
        assert app.state.deps.channel_store is channel_store
        assert app.state.deps.connector_manager is connector_manager
        gateway.set_registry.assert_called_once_with(app.state.worker_registry)

        paths = set(app.openapi()["paths"])
        assert "/workspaces" in paths
        assert "/resources/skills" in paths
        assert "/resources/connectors" in paths
        assert "/webhooks/{channel_name}" in paths
        assert "/registry/search" in paths
        assert "/channels" in paths
        assert "/workspaces/{workspace}/connectors" in paths
        assert "/ioa/status" in paths
        assert "/intent-protocol/nodes" not in paths

        client = TestClient(app)
        assert client.get("/health").status_code == 200
        response = client.get("/ioa/status")
        assert response.status_code == 200
        assert response.json()["proxy_base_url"] == "/ioa"

    def test_create_app_can_keep_local_gateway_execution(self) -> None:
        gateway = MagicMock()

        app = create_app(
            workspace_manager=MagicMock(),
            event_bus=MagicMock(),
            cron_scheduler=MagicMock(),
            channel_manager=MagicMock(),
            gateway=gateway,
            channel_store=MagicMock(),
            connector_manager=MagicMock(),
            enable_worker_registry=False,
        )

        assert hasattr(app.state, "worker_registry")
        gateway.set_registry.assert_not_called()

    def test_create_app_allows_localhost_dashboard_cors(self) -> None:
        app = create_app(
            workspace_manager=MagicMock(),
            event_bus=MagicMock(),
            cron_scheduler=MagicMock(),
            channel_manager=MagicMock(),
            gateway=MagicMock(),
            channel_store=MagicMock(),
            connector_manager=MagicMock(),
        )

        response = TestClient(app).options(
            "/workspaces",
            headers={
                "Origin": "http://127.0.0.1:5173",
                "Access-Control-Request-Method": "GET",
            },
        )

        assert response.status_code == 200
        assert (
            response.headers["access-control-allow-origin"] == "http://127.0.0.1:5173"
        )

    def test_dependency_accessors_return_bound_objects(self) -> None:
        deps = _make_deps()
        app = FastAPI()
        app.state.deps = deps
        request = SimpleNamespace(app=app)

        assert _get_deps(request) is deps
        assert get_workspace_manager(deps) is deps.workspace_manager
        assert get_event_bus(deps) is deps.event_bus
        assert get_cron_scheduler(deps) is deps.cron_scheduler
        assert get_channel_manager(deps) is deps.channel_manager
        assert get_gateway(deps) is deps.gateway
        assert get_channel_store(deps) is deps.channel_store
        assert get_connector_manager(deps) is deps.connector_manager


class TestPlatformRoutes:
    def test_health_returns_status_and_uptime(self) -> None:
        client = _make_client(platform_router)

        response = client.get("/health")

        assert response.status_code == 200
        assert response.json()["status"] == "ok"
        assert response.json()["uptime"] >= 0


class TestWorkspaceRoutes:
    def test_catalog_and_list_routes_dump_models(self) -> None:
        workspace_manager = MagicMock()
        workspace_manager.get_catalog.return_value = Catalog(
            patterns=[CatalogItem(name="report", description="Report flow")],
            skills=[
                CatalogSkill(name="review", description="Review code", always=True)
            ],
            tools=[
                CatalogTool(
                    namespace="ops",
                    toolset="ops",
                    name="shell",
                    description="Run shell",
                )
            ],
            connectors=[CatalogItem(name="github", description="GitHub events")],
            memories=[CatalogItem(name="project_fact", description="Project facts")],
        )
        workspace_manager.list_workspaces.return_value = [
            WorkspaceInfo(name="alpha", description="Primary"),
            WorkspaceInfo(name="beta", description="Secondary"),
        ]
        client = _make_client(
            workspace_router, deps=_make_deps(workspace_manager=workspace_manager)
        )

        catalog_response = client.get("/workspaces/catalog")
        list_response = client.get("/workspaces")

        assert catalog_response.status_code == 200
        assert catalog_response.json()["patterns"][0]["name"] == "report"
        assert catalog_response.json()["skills"][0]["always"] is True
        assert catalog_response.json()["memories"][0]["name"] == "project_fact"
        assert list_response.status_code == 200
        assert [item["name"] for item in list_response.json()["workspaces"]] == [
            "alpha",
            "beta",
        ]

    def test_create_workspace_maps_success_and_conflict(self) -> None:
        payload = {
            "name": "alpha",
            "description": "Primary workspace",
            "project_root": "D:/repo",
            "template": "",
            "patterns": [],
            "skills": [],
            "tools": [],
            "connectors": [],
            "tasks": [],
            "prompts": [],
            "channels": [],
            "bindings": [],
        }
        workspace_manager = MagicMock()
        workspace_manager.create_workspace.return_value = WorkspaceInfo(**payload)
        client = _make_client(
            workspace_router, deps=_make_deps(workspace_manager=workspace_manager)
        )

        response = client.post("/workspaces", json=payload)

        assert response.status_code == 201
        assert response.json()["name"] == "alpha"
        workspace_manager.create_workspace.assert_called_once()
        call_kwargs = workspace_manager.create_workspace.call_args.kwargs
        assert call_kwargs["name"] == "alpha"
        assert call_kwargs["description"] == "Primary workspace"
        assert call_kwargs["project_root"] == "D:/repo"
        assert call_kwargs["template"] == ""
        assert call_kwargs["executor"] == ""
        assert call_kwargs["patterns"] == []
        assert call_kwargs["skills"] == []
        assert call_kwargs["connectors"] == []
        assert call_kwargs["tasks"] == []
        assert call_kwargs["prompts"] == []
        assert call_kwargs["channels"] == []
        assert call_kwargs["bindings"] == []
        assert call_kwargs["sandbox"] is None

        workspace_manager = MagicMock()
        workspace_manager.create_workspace.side_effect = ValueError("Workspace exists")
        client = _make_client(
            workspace_router, deps=_make_deps(workspace_manager=workspace_manager)
        )

        response = client.post("/workspaces", json=payload)

        assert response.status_code == 409
        assert response.json()["detail"] == "Workspace exists"

    def test_get_update_and_delete_workspace_routes(self) -> None:
        workspace_manager = MagicMock()
        workspace_manager.get_workspace.return_value = WorkspaceInfo(
            name="alpha", description="Primary"
        )
        workspace_manager.update_workspace.return_value = WorkspaceInfo(
            name="alpha", description="Updated"
        )
        workspace_manager.delete_workspace = AsyncMock(return_value=True)
        client = _make_client(
            workspace_router, deps=_make_deps(workspace_manager=workspace_manager)
        )

        get_response = client.get("/workspaces/alpha")
        update_response = client.put(
            "/workspaces/alpha", json={"description": "Updated"}
        )
        delete_response = client.delete("/workspaces/alpha")

        assert get_response.status_code == 200
        assert get_response.json()["name"] == "alpha"
        assert update_response.status_code == 200
        assert update_response.json()["description"] == "Updated"
        workspace_manager.update_workspace.assert_called_once_with(
            "alpha", description="Updated"
        )
        assert delete_response.status_code == 200
        assert delete_response.json() == {"deleted": True, "name": "alpha"}
        workspace_manager.delete_workspace.assert_awaited_once_with("alpha")

    def test_workspace_routes_map_not_found_cases(self) -> None:
        workspace_manager = MagicMock()
        workspace_manager.get_workspace.return_value = None
        workspace_manager.update_workspace.return_value = None
        workspace_manager.delete_workspace = AsyncMock(return_value=False)
        client = _make_client(
            workspace_router, deps=_make_deps(workspace_manager=workspace_manager)
        )

        assert client.get("/workspaces/missing").status_code == 404
        assert (
            client.put("/workspaces/missing", json={"description": "x"}).status_code
            == 404
        )
        assert client.delete("/workspaces/missing").status_code == 404

    def test_start_stop_and_status_routes(self) -> None:
        workspace_manager = MagicMock()
        workspace_manager.get_workspace.return_value = WorkspaceInfo(name="alpha")
        workspace_manager.start_workspace = AsyncMock(
            return_value=WorkspaceStatus(name="alpha", enabled=True, loop_running=True),
        )
        workspace_manager.stop_workspace = AsyncMock(
            return_value=WorkspaceStatus(
                name="alpha", enabled=False, loop_running=False
            ),
        )
        workspace_manager.get_status.return_value = WorkspaceStatus(
            name="alpha",
            enabled=True,
            loop_running=True,
            cron_job_ids=["job-1"],
            event_subscriptions_active=True,
        )
        client = _make_client(
            workspace_router, deps=_make_deps(workspace_manager=workspace_manager)
        )

        start_response = client.post("/workspaces/alpha/start")
        stop_response = client.post("/workspaces/alpha/stop")
        status_response = client.get("/workspaces/alpha/status")

        assert start_response.status_code == 200
        assert start_response.json()["loop_running"] is True
        assert stop_response.status_code == 200
        assert stop_response.json()["enabled"] is False
        assert status_response.status_code == 200
        assert status_response.json()["cron_job_ids"] == ["job-1"]

    def test_start_and_status_routes_map_missing_workspace(self) -> None:
        workspace_manager = MagicMock()
        workspace_manager.get_workspace.return_value = None
        workspace_manager.start_workspace = AsyncMock(
            side_effect=ValueError("Workspace 'alpha' not found")
        )
        client = _make_client(
            workspace_router, deps=_make_deps(workspace_manager=workspace_manager)
        )

        start_response = client.post("/workspaces/alpha/start")
        status_response = client.get("/workspaces/alpha/status")

        assert start_response.status_code == 404
        assert start_response.json()["detail"] == "Workspace 'alpha' not found"
        assert status_response.status_code == 404

    @pytest.mark.asyncio
    async def test_trigger_workspace_builds_execution_request(self) -> None:
        from intent_claw.gateway.models import TriggerRequest
        from intent_claw.gateway.routes.workspace import trigger_workspace

        workspace_manager = MagicMock()
        workspace_manager.get_workspace.return_value = WorkspaceInfo(name="alpha")
        from intent_core.models.agent import AgentResponse

        gateway = SimpleNamespace(
            deliver=AsyncMock(return_value=AgentResponse(message="processed"))
        )
        response = await trigger_workspace(
            "alpha",
            TriggerRequest(
                prompt="run analysis",
                channel="api-chat",
                session_id="session-1",
                publish_outbound=True,
                task_id="task-42",
                metadata={"priority": "high"},
            ),
            mgr=workspace_manager,
            gateway=gateway,
        )

        assert response == {"response": "processed"}

        request = gateway.deliver.await_args.args[0]
        assert request.source == "api"
        assert request.ingress_kind == "channel"
        assert request.channel == "api-chat"
        assert request.session_id == "session-1"
        assert request.content == "run analysis"
        assert request.publish_outbound is True
        assert request.task_id == "task-42"
        assert request.workspace_name == "alpha"
        assert request.checkpoint_resume is None
        assert request.metadata == {"priority": "high"}
        assert gateway.deliver.await_args.kwargs == {"workspace": "alpha"}

    @pytest.mark.asyncio
    async def test_trigger_workspace_strips_task_id_from_metadata(self) -> None:
        from intent_claw.gateway.models import TriggerRequest
        from intent_claw.gateway.routes.workspace import trigger_workspace

        workspace_manager = MagicMock()
        workspace_manager.get_workspace.return_value = WorkspaceInfo(name="alpha")
        gateway = SimpleNamespace(
            deliver=AsyncMock(return_value=AgentResponse(message="processed"))
        )
        response = await trigger_workspace(
            "alpha",
            TriggerRequest(
                prompt="run analysis",
                channel="api-chat",
                session_id="session-1",
                metadata={"priority": "high", "task_id": "task-99"},
            ),
            mgr=workspace_manager,
            gateway=gateway,
        )

        assert response == {"response": "processed"}
        request = gateway.deliver.await_args.args[0]
        assert request.task_id == ""
        assert request.metadata == {"priority": "high"}

    @pytest.mark.asyncio
    async def test_trigger_workspace_resume_session_marks_response(
        self, tmp_path: Path
    ) -> None:
        from intent_claw.gateway.models import TriggerRequest
        from intent_claw.gateway.routes.workspace import trigger_workspace
        from intent_claw.session.manager import SessionManager

        workspace_manager = MagicMock()
        workspace_manager.get_workspace.return_value = WorkspaceInfo(name="alpha")
        workspace_manager.resolve_data_root.return_value = tmp_path
        from intent_core.tracing.models import EventRecord

        sm = SessionManager(tmp_path)
        workspace_manager.session_manager.return_value = sm
        workspace_manager.session_index_store.return_value = SimpleNamespace(
            get_session=lambda sid: None
        )
        sm.append_event(
            "sess-99",
            EventRecord(
                event_type="SessionMetadataEvent",
                session_id="sess-99",
            timestamp="2025-01-01T00:00:00",
            data={"session_id": "sess-99", "created_at": "2025-01-01T00:00:00"},
            ),
        )
        gateway = SimpleNamespace(submit_input=AsyncMock())

        response = await trigger_workspace(
            "alpha",
            TriggerRequest(
                prompt="continue",
                channel="web",
                resume_session="sess-99",
                publish_outbound=True,
                metadata={"source": "resume"},
            ),
            mgr=workspace_manager,
            gateway=gateway,
        )

        assert response == {
            "response": "",
            "resumed": True,
            "accepted": True,
            "async": True,
            "session_id": "sess-99",
        }

        request = gateway.submit_input.await_args.args[0]
        assert request.source == "api"
        assert request.ingress_kind == "channel"
        assert request.channel == "web"
        assert request.session_id == "sess-99"
        assert request.content == "continue"
        assert request.publish_outbound is True
        assert request.task_id == ""
        assert request.workspace_name == "alpha"
        assert request.metadata == {}
        assert gateway.submit_input.await_args.kwargs == {
            "workspace": "alpha",
            "wait": False,
            "publish_event": True,
        }

    @pytest.mark.asyncio
    async def test_trigger_workspace_resume_session_restores_task_binding(
        self, tmp_path: Path
    ) -> None:
        from intent_claw.gateway.models import TriggerRequest
        from intent_claw.gateway.routes.workspace import trigger_workspace
        from intent_claw.session.manager import SessionManager

        workspace_manager = MagicMock()
        workspace_manager.get_workspace.return_value = WorkspaceInfo(name="alpha")
        workspace_manager.resolve_data_root.return_value = tmp_path
        workspace_manager.session_index_store.return_value = SimpleNamespace(
            get_session=lambda sid: None
        )
        from intent_core.tracing.models import EventRecord

        sm = SessionManager(tmp_path)
        workspace_manager.session_manager.return_value = sm
        sm.append_event(
            "asset-discovery:2026-03-25",
            EventRecord(
                event_type="SessionMetadataEvent",
                session_id="asset-discovery:2026-03-25",
                timestamp="t",
                data={
                    "session_id": "asset-discovery:2026-03-25",
                    "task_id": "task-123",
                },
            ),
        )

        gateway = SimpleNamespace(submit_input=AsyncMock())

        response = await trigger_workspace(
            "alpha",
            TriggerRequest(
                prompt="批准执行",
                resume_session="asset-discovery:2026-03-25",
                publish_outbound=True,
            ),
            mgr=workspace_manager,
            gateway=gateway,
        )

        assert response == {
            "response": "",
            "resumed": True,
            "accepted": True,
            "async": True,
            "session_id": "asset-discovery:2026-03-25",
        }

        request = gateway.submit_input.await_args.args[0]
        assert gateway.submit_input.await_args.kwargs == {
            "workspace": "alpha",
            "wait": False,
            "publish_event": True,
        }
        assert request.channel == "api"
        assert request.session_id == "asset-discovery:2026-03-25"
        assert request.task_id == "task-123"
        assert request.metadata == {}

    @pytest.mark.asyncio
    async def test_trigger_workspace_sync_resume_leaves_task_run_accounting_to_scheduler(
        self,
        tmp_path: Path,
    ) -> None:
        from intent_claw.gateway.models import TriggerRequest
        from intent_claw.gateway.routes.workspace import trigger_workspace
        from intent_claw.session.manager import SessionManager
        from intent_core.tracing.models import EventRecord

        updates: list[dict[str, object]] = []

        workspace_manager = MagicMock()
        workspace_manager.get_workspace.return_value = WorkspaceInfo(name="alpha")
        workspace_manager.resolve_data_root.return_value = tmp_path
        sm = SessionManager(tmp_path)
        workspace_manager.session_manager.return_value = sm
        workspace_manager.session_index_store.return_value = SimpleNamespace(
            get_session=lambda sid: None
        )
        sm.append_event(
            "checkpoint-session",
            EventRecord(
            event_type="SessionMetadataEvent",
            session_id="checkpoint-session",
            timestamp="t",
            data={"session_id": "checkpoint-session", "task_id": "task-123"},
            ),
        )
        gateway = SimpleNamespace(
            submit_input=AsyncMock(return_value=AgentResponse(message="done"))
        )

        response = await trigger_workspace(
            "alpha",
            TriggerRequest(
                prompt="Selected option: Approve",
                resume_session="checkpoint-session",
                publish_outbound=False,
            ),
            mgr=workspace_manager,
            gateway=gateway,
        )

        assert response == {"response": "done", "resumed": True}
        assert updates == []

    @pytest.mark.asyncio
    async def test_trigger_workspace_resume_session_maps_missing_session_to_404(
        self, tmp_path: Path
    ) -> None:
        from fastapi import HTTPException
        from intent_claw.gateway.models import TriggerRequest
        from intent_claw.gateway.routes.workspace import trigger_workspace
        from intent_claw.session.manager import SessionManager

        workspace_manager = MagicMock()
        workspace_manager.get_workspace.return_value = WorkspaceInfo(name="alpha")
        workspace_manager.resolve_data_root.return_value = tmp_path
        workspace_manager.session_manager.return_value = SessionManager(tmp_path)
        gateway = SimpleNamespace(
            deliver=AsyncMock(return_value=AgentResponse(message="resumed"))
        )

        with pytest.raises(HTTPException) as exc_info:
            await trigger_workspace(
                "alpha",
                TriggerRequest(
                    prompt="批准执行",
                    resume_session="asset-discovery",
                    publish_outbound=False,
                ),
                mgr=workspace_manager,
                gateway=gateway,
            )

        assert exc_info.value.status_code == 404
        assert "not found" in str(exc_info.value.detail).lower()

    def test_trigger_and_session_routes_require_existing_workspace(
        self, tmp_path: Path
    ) -> None:
        workspace_manager = MagicMock()
        workspace_manager.get_workspace.return_value = None
        workspace_manager.resolve_data_root.return_value = tmp_path
        gateway = SimpleNamespace(
            deliver=AsyncMock(return_value=AgentResponse(message="ignored"))
        )
        client = _make_client(
            workspace_router,
            deps=_make_deps(workspace_manager=workspace_manager, gateway=gateway),
        )

        trigger_response = client.post(
            "/workspaces/missing/trigger", json={"prompt": "hello"}
        )
        session_response = client.get("/workspaces/missing/sessions")

        assert trigger_response.status_code == 404
        assert session_response.status_code == 404
        gateway.deliver.assert_not_awaited()

    def test_list_workspace_sessions_reads_data_root(self, tmp_path: Path) -> None:
        from intent_claw.session.index import SessionIndexStore

        index = SessionIndexStore(tmp_path)
        index.register_session("api:alpha", channel="api", source="manual")
        index.register_session(
            "task:beta", channel="task", source="connector", task_id="task-1"
        )
        workspace_manager = MagicMock()
        workspace_manager.get_workspace.return_value = WorkspaceInfo(name="alpha")
        workspace_manager.resolve_data_root.return_value = tmp_path
        workspace_manager.session_index_store.return_value = index
        client = _make_client(
            workspace_router, deps=_make_deps(workspace_manager=workspace_manager)
        )

        response = client.get("/workspaces/alpha/sessions")

        assert response.status_code == 200
        assert set(response.json()["sessions"]) == {"api:alpha", "task:beta"}
        records = {item["session_id"]: item for item in response.json()["records"]}
        assert records["api:alpha"]["trigger"] == "manual"
        assert records["api:alpha"]["task_id"] == ""
        assert records["task:beta"]["task_id"] == "task-1"


class TestTaskRoutes:
    def test_enrich_status_uses_active_session_index_when_pool_is_empty(self) -> None:
        from intent_claw.gateway.routes.tasks import _enrich_status
        from intent_claw.models.session import SessionStatus
        from intent_claw.models.task import TaskInfo, TaskStatus

        info = TaskInfo(id="task-1", name="Task One")
        row = SimpleNamespace(
            session_id="task:active",
            status=SessionStatus.ACTIVE,
        )

        result = _enrich_status(info, [], [row])

        assert result.status == TaskStatus.RUNNING
        assert result.active_session_id == "task:active"

    def test_list_task_sessions_reads_index_without_reindex(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from intent_claw.gateway.routes import tasks as task_routes
        from intent_claw.session.index import SessionIndexStore

        index = SessionIndexStore(tmp_path)
        index.register_session(
            "task:beta", channel="task", source="connector", task_id="task-1"
        )

        workspace_manager = MagicMock()
        workspace_manager.get_workspace.return_value = WorkspaceInfo(name="alpha")
        workspace_manager.resolve_data_root.return_value = tmp_path

        monkeypatch.setattr(
            task_routes,
            "_get_task_manager",
            lambda name, mgr, gateway, cron_scheduler=None: SimpleNamespace(
                get=lambda task_id: SimpleNamespace(id=task_id, name="Task One"),
            ),
        )
        monkeypatch.setattr(
            task_routes.SessionIndexStore,
            "reindex_from_manager",
            lambda self, manager: (_ for _ in ()).throw(
                AssertionError("reindex should not be called")
            ),
        )
        client = _make_client(
            task_router, deps=_make_deps(workspace_manager=workspace_manager)
        )

        response = client.get("/workspaces/alpha/tasks/task-1/sessions")

        assert response.status_code == 200
        assert response.json() == [
            {
                "session_id": "task:beta",
                "status": "active",
                "trigger": "connector",
                "created_at": ANY,
                "checkpoints": [],
            },
        ]


class TestMemoryRoutes:
    def test_read_and_write_workspace_memory(self, tmp_path: Path) -> None:
        workspace_root = tmp_path / ".aide"
        workspace_manager = MagicMock()
        workspace_manager.get_workspace.return_value = WorkspaceInfo(name="alpha")
        workspace_manager.resolve_config_root.return_value = workspace_root
        client = _make_client(
            memory_router, deps=_make_deps(workspace_manager=workspace_manager)
        )

        get_response = client.get("/workspaces/alpha/memory")
        put_response = client.put(
            "/workspaces/alpha/memory",
            json={"content": "# Memory\n\n- **owner**: Alice\n"},
        )
        read_back_response = client.get("/workspaces/alpha/memory")

        assert get_response.status_code == 200
        assert get_response.json() == {"content": ""}
        assert put_response.status_code == 200
        assert put_response.json() == {"updated": True}
        assert read_back_response.status_code == 200
        assert "- **owner**: Alice" in read_back_response.json()["content"]
        assert not (workspace_root / "memory").exists()

    def test_memory_entry_crud_uses_workspace_memory_md(self, tmp_path: Path) -> None:
        workspace_root = tmp_path / ".aide"
        workspace_manager = MagicMock()
        workspace_manager.get_workspace.return_value = WorkspaceInfo(name="alpha")
        workspace_manager.resolve_config_root.return_value = workspace_root
        client = _make_client(
            memory_router, deps=_make_deps(workspace_manager=workspace_manager)
        )

        add_response = client.post(
            "/workspaces/alpha/memory/entries",
            json={"key": "owner", "content": "Alice"},
        )
        list_response = client.get("/workspaces/alpha/memory/entries")
        update_response = client.put(
            "/workspaces/alpha/memory/entries/owner",
            json={"key": "owner", "content": "Bob"},
        )
        delete_response = client.delete("/workspaces/alpha/memory/entries/owner")
        final_list_response = client.get("/workspaces/alpha/memory/entries")

        assert add_response.status_code == 201
        assert add_response.json() == {"added": True, "key": "owner"}
        assert list_response.status_code == 200
        assert list_response.json() == {
            "entries": [{"key": "owner", "content": "Alice"}]
        }
        assert update_response.status_code == 200
        assert update_response.json() == {"updated": True, "key": "owner"}
        assert delete_response.status_code == 200
        assert delete_response.json() == {"deleted": True, "key": "owner"}
        assert final_list_response.status_code == 200
        assert final_list_response.json() == {"entries": []}

        memory_index = workspace_root / "memory.md"
        assert memory_index.exists()
        assert "- **owner**: Bob" not in memory_index.read_text(encoding="utf-8")

    def test_memory_routes_map_missing_workspace_and_entry(
        self, tmp_path: Path
    ) -> None:
        workspace_root = tmp_path / ".aide"
        workspace_manager = MagicMock()
        workspace_manager.get_workspace.return_value = None
        workspace_manager.resolve_config_root.return_value = workspace_root
        client = _make_client(
            memory_router, deps=_make_deps(workspace_manager=workspace_manager)
        )

        missing_workspace = client.get("/workspaces/missing/memory")
        missing_entry = client.put(
            "/workspaces/missing/memory/entries/owner",
            json={"key": "owner", "content": "Alice"},
        )

        assert missing_workspace.status_code == 404
        assert missing_entry.status_code == 404

        workspace_manager = MagicMock()
        workspace_manager.get_workspace.return_value = WorkspaceInfo(name="alpha")
        workspace_manager.resolve_config_root.return_value = workspace_root
        client = _make_client(
            memory_router, deps=_make_deps(workspace_manager=workspace_manager)
        )

        update_missing_entry = client.put(
            "/workspaces/alpha/memory/entries/owner",
            json={"key": "owner", "content": "Alice"},
        )
        delete_missing_entry = client.delete("/workspaces/alpha/memory/entries/owner")

        assert update_missing_entry.status_code == 404
        assert delete_missing_entry.status_code == 404


class TestSkillRoutes:
    def test_global_skill_routes_cover_crud(self) -> None:
        workspace_manager = MagicMock()
        workspace_manager.list_global_skills.return_value = [
            SimpleNamespace(name="review", description="Review code"),
        ]
        workspace_manager.get_global_skill.return_value = {
            "name": "review",
            "description": "Review code",
            "content": "Review carefully.",
        }
        workspace_manager.delete_global_skill.return_value = True
        client = _make_client(
            skill_router, deps=_make_deps(workspace_manager=workspace_manager)
        )

        list_response = client.get("/resources/skills")
        get_response = client.get("/resources/skills/review")
        put_response = client.put(
            "/resources/skills/review",
            json={
                "content": "Review carefully.",
                "description": "Review code",
                "always": True,
                "requirements": ["git"],
            },
        )
        delete_response = client.delete("/resources/skills/review")

        assert list_response.status_code == 200
        assert list_response.json() == [
            {"name": "review", "description": "Review code", "tags": []}
        ]
        assert get_response.status_code == 200
        assert get_response.json()["name"] == "review"
        assert put_response.status_code == 200
        workspace_manager.put_global_skill.assert_called_once_with(
            "review",
            "Review carefully.",
            description="Review code",
            always=True,
            requirements=["git"],
        )
        assert delete_response.status_code == 200
        assert delete_response.json() == {"ok": True, "id": "review", "detail": ""}

    def test_global_skill_routes_map_not_found(self) -> None:
        workspace_manager = MagicMock()
        workspace_manager.get_global_skill.return_value = None
        workspace_manager.delete_global_skill.return_value = False
        client = _make_client(
            skill_router, deps=_make_deps(workspace_manager=workspace_manager)
        )

        assert client.get("/resources/skills/missing").status_code == 404
        assert client.delete("/resources/skills/missing").status_code == 404

    def test_list_workspace_skills_reads_discovered_files(self, tmp_path: Path) -> None:
        skill_dir = tmp_path / "skills" / "research"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text(
            "---\nname: research\ndescription: Find facts\nalways: true\n---\nUse search.",
            encoding="utf-8",
        )
        workspace_manager = MagicMock()
        workspace_manager.get_workspace.return_value = WorkspaceInfo(name="alpha")
        workspace_manager.resolve_config_root.return_value = tmp_path
        client = _make_client(
            skill_router, deps=_make_deps(workspace_manager=workspace_manager)
        )

        response = client.get("/workspaces/alpha/skills")

        assert response.status_code == 200
        assert {
            "name": "research",
            "description": "Find facts",
            "always": True,
        } in response.json()

    def test_put_workspace_skill_writes_frontmatter_and_refreshes_running_loop(
        self, tmp_path: Path
    ) -> None:
        instance = MagicMock()
        instance.agent_loop.skills.discover = MagicMock()
        workspace_manager = MagicMock()
        workspace_manager.get_workspace.return_value = WorkspaceInfo(name="alpha")
        workspace_manager.resolve_config_root.return_value = tmp_path
        workspace_manager.get_instance.return_value = instance
        client = _make_client(
            skill_router, deps=_make_deps(workspace_manager=workspace_manager)
        )

        response = client.put(
            "/workspaces/alpha/skills/reviewer",
            json={
                "content": "Look for regressions.",
                "description": "Review skill",
                "always": True,
                "requirements": ["pytest"],
            },
        )

        assert response.status_code == 200
        assert response.json() == {"ok": True, "id": "reviewer", "detail": ""}

        skill_file = tmp_path / "skills" / "reviewer" / "SKILL.md"
        content = skill_file.read_text(encoding="utf-8")
        assert "name: reviewer" in content
        assert "description: Review skill" in content
        assert "always: true" in content
        assert "- pytest" in content
        assert "Look for regressions." in content
        instance.agent_loop.skills.discover.assert_called_once_with()

    def test_delete_workspace_skill_removes_directory_and_refreshes_running_loop(
        self, tmp_path: Path
    ) -> None:
        skill_file = tmp_path / "skills" / "reviewer" / "SKILL.md"
        skill_file.parent.mkdir(parents=True)
        skill_file.write_text("body", encoding="utf-8")
        instance = MagicMock()
        instance.agent_loop.skills.discover = MagicMock()
        workspace_manager = MagicMock()
        workspace_manager.get_workspace.return_value = WorkspaceInfo(name="alpha")
        workspace_manager.resolve_config_root.return_value = tmp_path
        workspace_manager.get_instance.return_value = instance
        client = _make_client(
            skill_router, deps=_make_deps(workspace_manager=workspace_manager)
        )

        response = client.delete("/workspaces/alpha/skills/reviewer")

        assert response.status_code == 200
        assert response.json() == {"ok": True, "id": "reviewer", "detail": ""}
        assert not skill_file.parent.exists()
        instance.agent_loop.skills.discover.assert_called_once_with()

    def test_workspace_skill_routes_map_not_found(self, tmp_path: Path) -> None:
        workspace_manager = MagicMock()
        workspace_manager.get_workspace.return_value = None
        workspace_manager.resolve_config_root.return_value = tmp_path
        workspace_manager.get_instance.return_value = None
        client = _make_client(
            skill_router, deps=_make_deps(workspace_manager=workspace_manager)
        )

        assert client.get("/workspaces/missing/skills").status_code == 404
        assert (
            client.put(
                "/workspaces/missing/skills/reviewer", json={"content": "x"}
            ).status_code
            == 404
        )
        assert client.delete("/workspaces/missing/skills/reviewer").status_code == 404

        workspace_manager.get_workspace.return_value = WorkspaceInfo(name="alpha")
        client = _make_client(
            skill_router, deps=_make_deps(workspace_manager=workspace_manager)
        )

        response = client.delete("/workspaces/alpha/skills/reviewer")

        assert response.status_code == 404
        assert response.json()["detail"] == "Skill 'reviewer' not found"


class TestPatternRoutes:
    def test_global_pattern_routes_cover_crud(self) -> None:
        workspace_manager = MagicMock()
        workspace_manager.list_global_patterns.return_value = [
            SimpleNamespace(name="report", description="Generate report"),
        ]
        workspace_manager.get_global_pattern.return_value = {
            "name": "report",
            "description": "Generate report",
            "content": "name: report",
        }
        workspace_manager.delete_global_pattern.return_value = True
        client = _make_client(
            pattern_router, deps=_make_deps(workspace_manager=workspace_manager)
        )

        list_response = client.get("/resources/patterns")
        get_response = client.get("/resources/patterns/report")
        put_response = client.put(
            "/resources/patterns/report",
            json={"content": "name: report", "description": "Generate report"},
        )
        delete_response = client.delete("/resources/patterns/report")

        assert list_response.status_code == 200
        assert list_response.json() == [
            {"name": "report", "description": "Generate report", "tags": []}
        ]
        assert get_response.status_code == 200
        assert put_response.status_code == 200
        workspace_manager.put_global_pattern.assert_called_once_with(
            "report",
            "name: report",
            description="Generate report",
        )
        assert delete_response.status_code == 200
        assert delete_response.json() == {"ok": True, "id": "report", "detail": ""}

    def test_global_pattern_routes_map_not_found(self) -> None:
        workspace_manager = MagicMock()
        workspace_manager.get_global_pattern.return_value = None
        workspace_manager.delete_global_pattern.return_value = False
        client = _make_client(
            pattern_router, deps=_make_deps(workspace_manager=workspace_manager)
        )

        assert client.get("/resources/patterns/missing").status_code == 404
        assert client.delete("/resources/patterns/missing").status_code == 404

    def test_list_workspace_patterns_reads_discovered_files(
        self, tmp_path: Path
    ) -> None:
        patterns_dir = tmp_path / "patterns"
        patterns_dir.mkdir(parents=True)
        (patterns_dir / "report.yaml").write_text(
            "name: report\ndescription: Build report\nnodes: []\n",
            encoding="utf-8",
        )
        workspace_manager = MagicMock()
        workspace_manager.get_workspace.return_value = WorkspaceInfo(name="alpha")
        workspace_manager.resolve_config_root.return_value = tmp_path
        client = _make_client(
            pattern_router, deps=_make_deps(workspace_manager=workspace_manager)
        )

        response = client.get("/workspaces/alpha/patterns")

        assert response.status_code == 200
        assert {
            "name": "report",
            "description": "Build report",
            "tags": [],
        } in response.json()

    def test_put_workspace_pattern_writes_file_and_refreshes_running_loop(
        self, tmp_path: Path
    ) -> None:
        instance = MagicMock()
        instance.agent_loop.patterns.discover = MagicMock()
        workspace_manager = MagicMock()
        workspace_manager.get_workspace.return_value = WorkspaceInfo(name="alpha")
        workspace_manager.resolve_config_root.return_value = tmp_path
        workspace_manager.get_instance.return_value = instance
        client = _make_client(
            pattern_router, deps=_make_deps(workspace_manager=workspace_manager)
        )

        response = client.put(
            "/workspaces/alpha/patterns/report",
            json={"content": "name: report\ndescription: Generated\nnodes: []\n"},
        )

        assert response.status_code == 200
        assert response.json() == {"ok": True, "id": "report", "detail": ""}
        assert (
            (tmp_path / "patterns" / "report.yaml")
            .read_text(encoding="utf-8")
            .startswith("name: report")
        )
        instance.agent_loop.patterns.discover.assert_called_once_with()

    def test_delete_workspace_pattern_supports_yaml_and_yml(
        self, tmp_path: Path
    ) -> None:
        pattern_file = tmp_path / "patterns" / "report.yml"
        pattern_file.parent.mkdir(parents=True)
        pattern_file.write_text("name: report\n", encoding="utf-8")
        instance = MagicMock()
        instance.agent_loop.patterns.discover = MagicMock()
        workspace_manager = MagicMock()
        workspace_manager.get_workspace.return_value = WorkspaceInfo(name="alpha")
        workspace_manager.resolve_config_root.return_value = tmp_path
        workspace_manager.get_instance.return_value = instance
        client = _make_client(
            pattern_router, deps=_make_deps(workspace_manager=workspace_manager)
        )

        response = client.delete("/workspaces/alpha/patterns/report")

        assert response.status_code == 200
        assert response.json() == {"ok": True, "id": "report", "detail": ""}
        assert not pattern_file.exists()
        instance.agent_loop.patterns.discover.assert_called_once_with()

    def test_workspace_pattern_routes_map_not_found(self, tmp_path: Path) -> None:
        workspace_manager = MagicMock()
        workspace_manager.get_workspace.return_value = None
        workspace_manager.resolve_config_root.return_value = tmp_path
        workspace_manager.get_instance.return_value = None
        client = _make_client(
            pattern_router, deps=_make_deps(workspace_manager=workspace_manager)
        )

        assert client.get("/workspaces/missing/patterns").status_code == 404
        assert (
            client.put(
                "/workspaces/missing/patterns/report", json={"content": "name: report"}
            ).status_code
            == 404
        )
        assert client.delete("/workspaces/missing/patterns/report").status_code == 404

        workspace_manager.get_workspace.return_value = WorkspaceInfo(name="alpha")
        client = _make_client(
            pattern_router, deps=_make_deps(workspace_manager=workspace_manager)
        )

        response = client.delete("/workspaces/alpha/patterns/report")

        assert response.status_code == 404
        assert response.json()["detail"] == "Pattern 'report' not found"


class TestCronRoutes:
    def test_list_cron_and_workspace_cron_routes(self) -> None:
        cron_scheduler = MagicMock()
        cron_scheduler.list_jobs.side_effect = [
            [CronJobInfo(id="global-1", name="global", next_run="soon")],
            [CronJobInfo(id="job-1", name="ws:alpha", next_run="later")],
        ]
        workspace_manager = MagicMock()
        workspace_manager.get_workspace.return_value = WorkspaceInfo(name="alpha")
        client = _make_client(
            cron_router,
            deps=_make_deps(
                workspace_manager=workspace_manager, cron_scheduler=cron_scheduler
            ),
        )

        global_response = client.get("/cron")
        workspace_response = client.get("/workspaces/alpha/cron")

        assert global_response.status_code == 200
        assert global_response.json()["jobs"] == [
            {
                "id": "global-1",
                "name": "global",
                "next_run": "soon",
                "trigger_type": "prompt",
            },
        ]
        assert workspace_response.status_code == 200
        assert workspace_response.json()["jobs"][0]["id"] == "job-1"
        assert cron_scheduler.list_jobs.call_args_list[1].kwargs == {
            "workspace": "alpha"
        }

    def test_delete_workspace_cron_route(self) -> None:
        cron_scheduler = MagicMock()
        cron_scheduler.remove_job.return_value = False
        workspace_manager = MagicMock()
        workspace_manager.get_workspace.return_value = WorkspaceInfo(name="alpha")
        client = _make_client(
            cron_router,
            deps=_make_deps(
                workspace_manager=workspace_manager, cron_scheduler=cron_scheduler
            ),
        )

        delete_response = client.delete("/workspaces/alpha/cron/job-1")

        assert delete_response.status_code == 200
        assert delete_response.json() == {"removed": False}
        cron_scheduler.remove_job.assert_called_once_with("job-1")

    def test_workspace_cron_routes_require_existing_workspace(self) -> None:
        workspace_manager = MagicMock()
        workspace_manager.get_workspace.return_value = None
        client = _make_client(
            cron_router, deps=_make_deps(workspace_manager=workspace_manager)
        )

        assert client.get("/workspaces/missing/cron").status_code == 404
        assert client.delete("/workspaces/missing/cron/job-1").status_code == 404


class TestResourceRoutes:
    def test_global_connector_routes_cover_crud(self) -> None:
        workspace_manager = MagicMock()
        workspace_manager.list_global_connectors.return_value = [
            SimpleNamespace(name="github", description="GitHub connector"),
        ]
        workspace_manager.get_global_connector.return_value = {
            "name": "github",
            "description": "GitHub connector",
            "content": "# connector",
        }
        workspace_manager.delete_global_connector.return_value = True
        client = _make_client(
            resource_router, deps=_make_deps(workspace_manager=workspace_manager)
        )

        list_response = client.get("/resources/connectors")
        get_response = client.get("/resources/connectors/github")
        put_response = client.put(
            "/resources/connectors/github",
            json={"content": "# connector", "description": "GitHub connector"},
        )
        delete_response = client.delete("/resources/connectors/github")

        assert list_response.status_code == 200
        assert list_response.json() == [
            {"name": "github", "description": "GitHub connector", "tags": []},
        ]
        assert get_response.status_code == 200
        assert get_response.json()["content"] == "# connector"
        assert put_response.status_code == 200
        workspace_manager.put_global_connector.assert_called_once_with(
            "github",
            "# connector",
            description="GitHub connector",
        )
        assert delete_response.status_code == 200
        assert delete_response.json() == {"ok": True, "id": "github", "detail": ""}

    def test_global_connector_routes_map_not_found(self) -> None:
        workspace_manager = MagicMock()
        workspace_manager.get_global_connector.return_value = None
        workspace_manager.delete_global_connector.return_value = False
        client = _make_client(
            resource_router, deps=_make_deps(workspace_manager=workspace_manager)
        )

        assert client.get("/resources/connectors/missing").status_code == 404
        assert client.delete("/resources/connectors/missing").status_code == 404

    def test_global_memory_routes_cover_crud(self) -> None:
        workspace_manager = MagicMock()
        workspace_manager.list_global_memories.return_value = [
            SimpleNamespace(name="project_fact", description="Project fact"),
        ]
        workspace_manager.get_global_memory.return_value = {
            "name": "project_fact",
            "description": "Project fact",
            "content": "# Project Fact",
        }
        workspace_manager.delete_global_memory.return_value = True
        client = _make_client(
            resource_router, deps=_make_deps(workspace_manager=workspace_manager)
        )

        list_response = client.get("/resources/memories")
        get_response = client.get("/resources/memories/project_fact")
        put_response = client.put(
            "/resources/memories/project_fact",
            json={"content": "# Project Fact", "description": "Project fact"},
        )
        delete_response = client.delete("/resources/memories/project_fact")

        assert list_response.status_code == 200
        assert list_response.json() == [
            {"name": "project_fact", "description": "Project fact", "tags": []},
        ]
        assert get_response.status_code == 200
        assert get_response.json()["content"] == "# Project Fact"
        assert put_response.status_code == 200
        workspace_manager.put_global_memory.assert_called_once_with(
            "project_fact",
            "# Project Fact",
            description="Project fact",
        )
        assert delete_response.status_code == 200
        assert delete_response.json() == {
            "ok": True,
            "id": "project_fact",
            "detail": "",
        }

    def test_global_memory_routes_map_not_found(self) -> None:
        workspace_manager = MagicMock()
        workspace_manager.get_global_memory.return_value = None
        workspace_manager.delete_global_memory.return_value = False
        client = _make_client(
            resource_router, deps=_make_deps(workspace_manager=workspace_manager)
        )

        assert client.get("/resources/memories/missing").status_code == 404
        assert client.delete("/resources/memories/missing").status_code == 404

    def test_tool_routes_use_real_infra_file(self) -> None:
        workspace_manager = MagicMock()
        client = _make_client(
            resource_router, deps=_make_deps(workspace_manager=workspace_manager)
        )

        tools_payload = client.get("/resources/tools").json()
        assert isinstance(tools_payload["active_tools"], list)
        assert isinstance(tools_payload["available_tools"], list)
        assert "tools" not in tools_payload


class TestRegistryRoutes:
    def test_search_and_get_registry_skill_info(self) -> None:
        search_result = RegistrySkillInfo(
            slug="reviewer",
            name="Reviewer",
            description="Review pull requests",
            score=0.9,
            registry="hub",
        )
        fallback_registry = MagicMock()
        fallback_registry.get = AsyncMock(return_value=None)
        winning_registry = MagicMock()
        winning_registry.get = AsyncMock(return_value=search_result)
        registry = MagicMock()
        registry.search = AsyncMock(return_value=[search_result])
        registry.install = AsyncMock(return_value="unused")
        registry._registries = [fallback_registry, winning_registry]
        workspace_manager = MagicMock()
        workspace_manager.skill_registry = registry
        client = _make_client(
            registry_router, deps=_make_deps(workspace_manager=workspace_manager)
        )

        search_response = client.get(
            "/registry/search", params={"q": "rev", "limit": 5}
        )
        get_response = client.get("/registry/skills/reviewer")

        assert search_response.status_code == 200
        assert search_response.json()["skills"] == [
            {
                "slug": "reviewer",
                "name": "Reviewer",
                "description": "Review pull requests",
                "version": "",
                "author": "",
                "tags": [],
                "score": 0.9,
                "registry": "hub",
            },
        ]
        registry.search.assert_awaited_once_with("rev", 5)
        assert get_response.status_code == 200
        assert get_response.json()["slug"] == "reviewer"
        fallback_registry.get.assert_awaited_once_with("reviewer")
        winning_registry.get.assert_awaited_once_with("reviewer")

    def test_registry_install_uses_workspace_config_root(self, tmp_path: Path) -> None:
        registry = MagicMock()
        registry.search = AsyncMock()
        registry.install = AsyncMock(return_value="Installed reviewer")
        registry._registries = []
        workspace_manager = MagicMock()
        workspace_manager.skill_registry = registry
        workspace_manager.resolve_config_root.return_value = tmp_path / "alpha"
        client = _make_client(
            registry_router, deps=_make_deps(workspace_manager=workspace_manager)
        )

        response = client.post(
            "/registry/install/reviewer", params={"workspace": "alpha"}
        )

        assert response.status_code == 200
        assert response.json() == {"result": "Installed reviewer"}
        workspace_manager.resolve_config_root.assert_called_once_with("alpha")
        registry.install.assert_awaited_once_with("reviewer", tmp_path / "alpha")

    def test_registry_routes_map_missing_registry_and_missing_skill(self) -> None:
        workspace_manager = MagicMock()
        workspace_manager.skill_registry = None
        client = _make_client(
            registry_router, deps=_make_deps(workspace_manager=workspace_manager)
        )

        assert client.get("/registry/search", params={"q": "test"}).status_code == 501
        assert client.get("/registry/skills/test").status_code == 501
        assert (
            client.post(
                "/registry/install/test", params={"workspace": "alpha"}
            ).status_code
            == 501
        )

        registry = MagicMock()
        registry.search = AsyncMock(return_value=[])
        registry.install = AsyncMock(return_value="unused")
        registry._registries = [MagicMock(get=AsyncMock(return_value=None))]
        workspace_manager.skill_registry = registry
        client = _make_client(
            registry_router, deps=_make_deps(workspace_manager=workspace_manager)
        )

        response = client.get("/registry/skills/missing")

        assert response.status_code == 404
        assert response.json()["detail"] == "Skill 'missing' not found"
