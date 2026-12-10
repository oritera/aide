"""E2E tests for cron unified scheduling + connector unified gateway.

Tests real user scenarios:
1. Connector with scheduler cron → fires → data flows through ExecutionGateway to workspace
2. User dynamically creates connector cron via agent tool → persisted → fires correctly
3. Gateway restart → all persisted jobs recovered and functional
4. Multi-workspace isolation: jobs scoped to their workspace, no cross-contamination

Run with: pytest tests/test_cron_connector_e2e.py -v
"""

import asyncio
import subprocess
import textwrap
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from intent_core.config.manager import AideConfig
from intent_core.models.agent import AgentResponse
from intent_core.runtime.event import EventBus
from intent_claw.ingress.channel_manager import ChannelManager
from intent_claw.connector.base import BaseConnector
from intent_claw.models.connector import ConnectorConfig, ConnectorEvent
from intent_claw.cron.scheduler import CronScheduler
from intent_claw.cron.store import CronStore
from intent_claw.gateway.app import create_app
from intent_claw.connector.manager import ConnectorManager
from intent_claw.ingress.gateway import ExecutionGateway
from intent_claw.workspace.manager import WorkspaceManager


# ── Shared test infrastructure ───────────────────────────────────────


def _mock_executor():
    ex = MagicMock()
    ex.run = AsyncMock(return_value=AgentResponse(message="mock reply", raw_response="mock reply", usage={}))
    ex.disconnect = AsyncMock()
    ex.event_bus = None
    ex._registry = None
    return ex


def _init_workspace_dir(root: Path, name: str) -> Path:
    ws = root / name
    ws.mkdir(parents=True, exist_ok=True)
    for d in ("memory", "sessions", "skills", "patterns", "connectors"):
        (ws / d).mkdir(exist_ok=True)
    (ws / ".aide" / "sessions").mkdir(parents=True, exist_ok=True)
    return ws


def _init_git(path: Path) -> None:
    """Initialize a git repo with an initial commit at *path*."""
    subprocess.run(["git", "init"], cwd=str(path), capture_output=True, check=True)
    subprocess.run(["git", "commit", "--allow-empty", "-m", "initial"],
                   cwd=str(path), capture_output=True, check=True)


SAMPLE_CONNECTOR_PY = textwrap.dedent("""\
    from intent_claw.connector.base import BaseConnector
    from intent_claw.models.connector import ConnectorConfig, ConnectorEvent

    class NewsConnector(BaseConnector):
        config = ConnectorConfig(
            name="news_agg",
            description="Aggregates news from test source",
            enabled=True,
        )

        async def fetch(self):
            return [
                ConnectorEvent(content="Breaking: test news item 1", key="news-1"),
                ConnectorEvent(content="Update: test news item 2", key="news-2"),
            ]
""")


@pytest.fixture(autouse=True)
def _init_db(tmp_path):
    from intent_claw.store import init_global_db, set_global_root, reset_engines
    set_global_root(tmp_path)
    init_global_db()
    yield
    reset_engines()


def _build_full_system(tmp_path: Path):
    """Wire up the full gateway system: CronScheduler + ExecutionGateway + ConnectorManager + WorkspaceManager.

    Returns all components for testing. Only the Executor is mocked (no real LLM).
    """
    ws_root = tmp_path / "workspaces"
    ws_root.mkdir(exist_ok=True)
    resource_root = tmp_path / "resources"
    resource_root.mkdir(exist_ok=True)
    for d in ("skills", "patterns", "connectors", "tools"):
        (resource_root / d).mkdir(exist_ok=True)

    eb = EventBus()
    ex = _mock_executor()
    config = AideConfig(claw={"workspace": str(tmp_path)})

    cron = CronScheduler()

    wm = WorkspaceManager(
        config=config, executor=ex, event_bus=eb,
        cron_scheduler=cron, resource_root=resource_root,
    )
    gateway = ExecutionGateway(wm)

    cm = ConnectorManager(
        resource_root=resource_root,
        event_bus=eb, gateway=gateway, cron_scheduler=cron,
        wm=wm,
    )

    # Late-bind CronScheduler: task jobs go through gateway,
    # connector jobs trigger via ConnectorManager.
    cron.bind(gateway)
    cron.set_connector_manager(cm)

    # Wire workspace manager to gateway and connector manager
    wm.set_gateway(gateway)
    wm.set_connector_manager(cm)

    channel_manager = ChannelManager(eb, gateway)

    app = create_app(
        workspace_manager=wm, event_bus=eb,
        cron_scheduler=cron, channel_manager=channel_manager,
        gateway=gateway, connector_manager=cm,
        enable_worker_registry=False,
    )

    return {
        "app": app,
        "cron": cron,
        "wm": wm,
        "gateway": gateway,
        "cm": cm,
        "eb": eb,
        "ex": ex,
        "resource_root": resource_root,
        "ws_root": ws_root,
    }


# ═══════════════════════════════════════════════════════════════════════
# Scenario 1: Connector cron → fire → data flows through system
# ═══════════════════════════════════════════════════════════════════════


class TestConnectorCronFire:
    """Simulate: Developer writes a connector Python file.
    ConnectorManager discovers it at startup, and a scheduler-created connector
    cron triggers it, fetches events, and dispatches.
    """

    async def test_connector_discovered_and_cron_registered(self, tmp_path):
        """ConnectorManager.start() discovers the connector;
        CronScheduler.add_job registers its cron."""
        sys = _build_full_system(tmp_path)

        # Write connector file to resource_root/connectors/
        connector_file = sys["resource_root"] / "connectors" / "news_agg.py"
        connector_file.write_text(SAMPLE_CONNECTOR_PY, encoding="utf-8")

        await sys["cron"].start()
        await sys["cm"].start()

        # Verify connector was discovered
        connectors = sys["cm"].list_connectors()
        assert any(c.name == "news_agg" for c in connectors)

        # Create a workspace that uses this connector → cron registered on start
        project_dir = tmp_path / "production"
        project_dir.mkdir(parents=True, exist_ok=True)
        _init_git(project_dir)
        sys["wm"].create_workspace(
            "production", project_root=str(project_dir),
            connectors=["news_agg"],
        )
        await sys["wm"].start_workspace("production")

        sys["cron"].add_job(
            "0 9 * * *",
            "news_agg",
            name="connector:news_agg",
            trigger_type="connector",
            workspace="production",
        )

        # Verify cron job was registered in APScheduler
        aps_jobs = sys["cron"]._scheduler.get_jobs()
        assert any("news_agg" in j.name for j in aps_jobs)

        # Connector cron is now persisted; verify it shows in list_jobs.
        db_jobs = sys["cron"].list_jobs()
        assert any(j.name == "connector:news_agg" for j in db_jobs)

        await sys["wm"].stop_workspace("production")
        await sys["cm"].stop()
        await sys["cron"].stop()

    async def test_connector_cron_trigger_executes_full_pipeline(self, tmp_path):
        """When cron fires for a workspace's connector, it fetches events and dispatches directly."""
        sys = _build_full_system(tmp_path)

        connector_file = sys["resource_root"] / "connectors" / "news_agg.py"
        connector_file.write_text(SAMPLE_CONNECTOR_PY, encoding="utf-8")

        # Create the target workspace that declares the connector
        project_dir = tmp_path / "production"
        project_dir.mkdir(parents=True, exist_ok=True)
        _init_git(project_dir)
        sys["wm"].create_workspace(
            "production", project_root=str(project_dir),
            connectors=["news_agg"],
        )

        await sys["cron"].start()
        await sys["cm"].start()

        # Simulate what APScheduler does when cron fires
        job = await sys["cm"].trigger("news_agg", trigger="scheduled", workspace="production")

        # Wait for the job to complete
        for _ in range(50):
            info = sys["cm"].get_job(job.id)
            if info and info.status in ("completed", "failed"):
                break
            await asyncio.sleep(0.1)

        info = sys["cm"].get_job(job.id)
        assert info is not None
        assert info.total_events == 2
        assert info.status in ("completed", "failed")

        await sys["cm"].stop()
        await sys["cron"].stop()


# ═══════════════════════════════════════════════════════════════════════
# Scenario 2: Dynamic connector cron via scheduler API
# ═══════════════════════════════════════════════════════════════════════


class TestDynamicConnectorCron:
    """Simulate: User says "每天早上9点执行 news_agg connector".
    Runtime creates a connector cron job through CronScheduler.add_job(...).
    CronJob persisted → cron fires → ConnectorManager.trigger() → full pipeline.
    """

    async def test_connector_cron_persists_and_schedules(self, tmp_path):
        """CronScheduler creates a persisted connector CronJob and registers it in APScheduler."""
        sys = _build_full_system(tmp_path)
        ws_path = _init_workspace_dir(sys["ws_root"], "user-ws")

        await sys["cron"].start()

        job_id = sys["cron"].add_job(
            "0 9 * * *",
            "news_agg",
            name="daily news",
            trigger_type="connector",
            workspace=ws_path.name,
        )

        # Verify DB persistence
        store = CronStore()
        jobs = store.load_all()
        assert len(jobs) == 1
        assert jobs[0].id == job_id
        assert jobs[0].trigger_type == "connector"
        assert jobs[0].prompt == "news_agg"
        assert jobs[0].workspace == ws_path.name
        assert jobs[0].cron_expr == "0 9 * * *"

        # Verify APScheduler registration (name="daily news" was passed to add_job)
        aps_jobs = sys["cron"]._scheduler.get_jobs()
        assert any(j.name == "daily news" for j in aps_jobs)

        await sys["cron"].stop()

    async def test_dynamic_cron_triggers_connector(self, tmp_path):
        """When a connector cron fires it triggers the named connector."""
        sys = _build_full_system(tmp_path)

        # Write connector file
        connector_file = sys["resource_root"] / "connectors" / "news_agg.py"
        connector_file.write_text(SAMPLE_CONNECTOR_PY, encoding="utf-8")

        project_dir = tmp_path / "user-ws"
        project_dir.mkdir(parents=True, exist_ok=True)
        _init_git(project_dir)
        sys["wm"].create_workspace("user-ws", project_root=str(project_dir))
        sys["wm"].update_workspace("user-ws", connectors=["news_agg"])

        await sys["cron"].start()
        await sys["cm"].start()

        # Add dynamic connector cron
        job_id = sys["cron"].add_job(
            "0 9 * * *", "news_agg",
            name="connector:news_agg",
            trigger_type="connector",
            workspace="user-ws",
        )

        # Simulate cron fire — this goes through CronScheduler._execute → connector handler
        await sys["cron"]._execute("news_agg", "connector", "user-ws")

        # Verify connector was triggered and created a job. CronScheduler._execute
        # only starts the connector job; completion is handled asynchronously.
        recent_jobs = []
        for _ in range(50):
            active = [
                job.to_info()
                for job in sys["cm"]._active_jobs.values()
                if job.connector_name == "news_agg"
            ]
            stored = sys["cm"].list_jobs(
                connector_name="news_agg",
                limit=1,
                workspace="user-ws",
            )
            recent_jobs = active or stored
            if recent_jobs:
                break
            await asyncio.sleep(0.1)

        assert len(recent_jobs) >= 1
        assert recent_jobs[0].connector_name == "news_agg"
        assert recent_jobs[0].trigger == "scheduled"

        await sys["cm"].stop()
        await sys["cron"].stop()


# ═══════════════════════════════════════════════════════════════════════
# Scenario 3: Gateway restart → persisted jobs recovered
# ═══════════════════════════════════════════════════════════════════════


class TestRestartRecovery:
    """Simulate: Gateway running → user creates cron jobs → gateway restarts.
    After restart, all persisted jobs (both task and connector) are restored
    and functional.
    """

    async def test_task_job_survives_restart(self, tmp_path):
        """Task cron job created → gateway restarts → job still fires via TaskManager."""
        # ── Phase 1: create job ──
        sys1 = _build_full_system(tmp_path)
        await sys1["cron"].start()

        project_dir = tmp_path / "production"
        project_dir.mkdir(parents=True, exist_ok=True)
        _init_git(project_dir)
        sys1["wm"].create_workspace("production", project_root=str(project_dir))
        job_id = sys1["cron"].add_job(
            "*/10 * * * *",
            "daily-report",
            name="daily-report",
            trigger_type="task",
            workspace="production",
        )

        await sys1["cron"].stop()

        # ── Phase 2: "restart" — new scheduler, same DB ──
        sys2 = _build_full_system(tmp_path)
        await sys2["cron"].start()

        # Verify job was restored
        all_jobs = sys2["cron"].list_jobs()
        assert len(all_jobs) == 1
        assert all_jobs[0].id == job_id
        assert all_jobs[0].trigger_type == "task"
        assert all_jobs[0].next_run != "N/A"

        # Verify it can execute via CronScheduler → TaskManager.run
        with patch("intent_claw.task.manager.TaskManager.run", new_callable=AsyncMock) as run_mock:
            await sys2["cron"]._execute(
                "daily-report",
                "task",
                "production",
                "daily-report",
            )

        run_mock.assert_awaited_once()
        args, kwargs = run_mock.call_args
        assert args == ("daily-report",)
        assert kwargs["trigger"] == "cron:daily-report"
        assert kwargs["channel"] == "task"
        assert kwargs["wait"] is True

        await sys2["cron"].stop()

    async def test_connector_job_survives_restart(self, tmp_path):
        """Connector cron job created → gateway restarts → connector still triggers."""
        # ── Phase 1: create job ──
        sys1 = _build_full_system(tmp_path)
        await sys1["cron"].start()

        job_id = sys1["cron"].add_job(
            "0 9 * * *", "news_agg",
            name="connector:news_agg",
            trigger_type="connector",
            workspace="production",
        )
        await sys1["cron"].stop()

        # ── Phase 2: restart ──
        sys2 = _build_full_system(tmp_path)

        connector_file = sys2["resource_root"] / "connectors" / "news_agg.py"
        connector_file.write_text(SAMPLE_CONNECTOR_PY, encoding="utf-8")

        project_dir = tmp_path / "production"
        project_dir.mkdir(parents=True, exist_ok=True)
        _init_git(project_dir)
        sys2["wm"].create_workspace("production", project_root=str(project_dir), connectors=["news_agg"])

        await sys2["cron"].start()
        await sys2["cm"].start()

        # Verify job was restored (only the persisted job; cm.start() no longer registers)
        all_jobs = sys2["cron"].list_jobs()
        assert len(all_jobs) == 1
        assert all_jobs[0].id == job_id
        assert all_jobs[0].trigger_type == "connector"

        # Simulate cron fire — triggers connector via CronScheduler → ConnectorManager.trigger()
        await sys2["cron"]._execute("news_agg", "connector", "production")

        recent_jobs = []
        for _ in range(50):
            active = [
                job.to_info()
                for job in sys2["cm"]._active_jobs.values()
                if job.connector_name == "news_agg"
            ]
            stored = sys2["cm"].list_jobs(
                connector_name="news_agg",
                limit=1,
                workspace="production",
            )
            recent_jobs = active or stored
            if recent_jobs:
                break
            await asyncio.sleep(0.1)

        assert len(recent_jobs) >= 1

        await sys2["cm"].stop()
        await sys2["cron"].stop()

    async def test_mixed_jobs_survive_restart(self, tmp_path):
        """Both task and connector jobs survive restart together."""
        sys1 = _build_full_system(tmp_path)
        await sys1["cron"].start()

        sys1["cron"].add_job(
            "*/5 * * * *",
            "health",
            name="health",
            trigger_type="task",
            workspace="ws-alpha",
        )
        sys1["cron"].add_job(
            "0 9 * * *", "news_agg", name="connector:news",
            trigger_type="connector", workspace="ws-alpha",
        )
        sys1["cron"].add_job(
            "0 0 * * 1",
            "weekly",
            name="weekly",
            trigger_type="task",
            workspace="ws-beta",
        )

        await sys1["cron"].stop()

        # Restart
        sys2 = _build_full_system(tmp_path)
        await sys2["cron"].start()

        all_jobs = sys2["cron"].list_jobs()
        assert len(all_jobs) == 3

        alpha_jobs = sys2["cron"].list_jobs(workspace="ws-alpha")
        assert len(alpha_jobs) == 2
        types = {j.trigger_type for j in alpha_jobs}
        assert types == {"task", "connector"}

        beta_jobs = sys2["cron"].list_jobs(workspace="ws-beta")
        assert len(beta_jobs) == 1
        assert beta_jobs[0].trigger_type == "task"
        assert beta_jobs[0].name == "weekly"

        await sys2["cron"].stop()


# ═══════════════════════════════════════════════════════════════════════
# Scenario 4: Multi-workspace isolation
# ═══════════════════════════════════════════════════════════════════════


class TestMultiWorkspaceIsolation:
    """Two workspaces each have their own cron jobs.
    cron_list shows only current workspace's jobs.
    Jobs dispatch to the correct workspace, not the other.
    """

    async def test_cron_list_shows_only_current_workspace(self, tmp_path):
        """Agent in ws-alpha only sees ws-alpha's cron jobs."""
        from intent_claw.tools import _current_workspace, _current_cron_scheduler

        sys = _build_full_system(tmp_path)
        ws_alpha = _init_workspace_dir(sys["ws_root"], "ws-alpha")
        ws_beta = _init_workspace_dir(sys["ws_root"], "ws-beta")

        await sys["cron"].start()

        # Create jobs for both workspaces
        sys["cron"].add_job(
            "*/5 * * * *",
            "alpha-task",
            name="alpha-task",
            trigger_type="task",
            workspace=ws_alpha.name,
        )
        sys["cron"].add_job(
            "0 9 * * *", "news_agg", name="alpha-conn",
            trigger_type="connector", workspace=ws_alpha.name,
        )
        sys["cron"].add_job(
            "0 0 * * *",
            "beta-task",
            name="beta-task",
            trigger_type="task",
            workspace=ws_beta.name,
        )

        # Simulate agent in ws-alpha calling cron_list
        tok_ws = _current_workspace.set(ws_alpha)
        tok_cron = _current_cron_scheduler.set(sys["cron"])
        try:
            from resources.tools.cron.cron import cron_list
            result = cron_list()
        finally:
            _current_workspace.reset(tok_ws)
            _current_cron_scheduler.reset(tok_cron)

        assert "alpha-task" in result
        assert "alpha-conn" in result
        assert "[connector]" in result
        assert "beta-task" not in result

        # Simulate agent in ws-beta calling cron_list
        tok_ws = _current_workspace.set(ws_beta)
        tok_cron = _current_cron_scheduler.set(sys["cron"])
        try:
            result = cron_list()
        finally:
            _current_workspace.reset(tok_ws)
            _current_cron_scheduler.reset(tok_cron)

        assert "beta-task" in result
        assert "alpha-task" not in result

        await sys["cron"].stop()

    async def test_task_cron_dispatches_to_correct_workspace(self, tmp_path):
        """Task cron for ws-alpha dispatches to ws-alpha, not ws-beta."""
        sys = _build_full_system(tmp_path)

        project_alpha = tmp_path / "ws-alpha"
        project_alpha.mkdir(parents=True, exist_ok=True)
        _init_git(project_alpha)
        sys["wm"].create_workspace("ws-alpha", project_root=str(project_alpha))
        project_beta = tmp_path / "ws-beta"
        project_beta.mkdir(parents=True, exist_ok=True)
        _init_git(project_beta)
        sys["wm"].create_workspace("ws-beta", project_root=str(project_beta))

        await sys["cron"].start()

        sys["cron"].add_job(
            "*/5 * * * *",
            "alpha-health",
            name="alpha-health",
            trigger_type="task",
            workspace="ws-alpha",
        )

        # Track which workspace the cron job resolves before TaskManager.run.
        dispatched_workspaces = []
        original_resolve = sys["wm"].resolve_data_root

        def tracking_resolve(name):
            dispatched_workspaces.append(name)
            return original_resolve(name)

        sys["wm"].resolve_data_root = tracking_resolve

        with patch("intent_claw.task.manager.TaskManager.run", new_callable=AsyncMock):
            await sys["cron"]._execute("alpha-health", "task", "ws-alpha")

        assert len(dispatched_workspaces) == 1
        assert dispatched_workspaces[0] == "ws-alpha"

        await sys["cron"].stop()


# ═══════════════════════════════════════════════════════════════════════
# Scenario 5: Gateway API reflects trigger_type
# ═══════════════════════════════════════════════════════════════════════


class TestGatewayAPITriggerType:
    """The /cron HTTP endpoint returns trigger_type in its response,
    so external clients can distinguish task vs connector jobs.
    """

    async def test_cron_api_returns_both_types(self, tmp_path):
        sys = _build_full_system(tmp_path)
        await sys["cron"].start()

        sys["cron"].add_job(
            "*/5 * * * *",
            "health",
            name="health-check",
            trigger_type="task",
            workspace="ws1",
        )
        sys["cron"].add_job(
            "0 9 * * *", "my_conn", name="connector-job",
            trigger_type="connector", workspace="ws1",
        )

        transport = ASGITransport(app=sys["app"])
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            r = await c.get("/cron")

        assert r.status_code == 200
        jobs = r.json()["jobs"]
        assert len(jobs) == 2

        by_name = {j["name"]: j for j in jobs}
        assert by_name["health-check"]["trigger_type"] == "task"
        assert by_name["connector-job"]["trigger_type"] == "connector"

        await sys["cron"].stop()


# ═══════════════════════════════════════════════════════════════════════
# Scenario 6: cron_remove cleans up both APScheduler and DB
# ═══════════════════════════════════════════════════════════════════════


class TestCronRemoveCleanup:
    """User removes a dynamically created connector cron job.
    It should disappear from both APScheduler and the CronJob table.
    """

    async def test_remove_connector_cron_cleans_both(self, tmp_path):
        sys = _build_full_system(tmp_path)
        await sys["cron"].start()

        job_id = sys["cron"].add_job(
            "0 9 * * *", "news_agg", name="connector:news",
            trigger_type="connector", workspace="ws1",
        )

        # Verify exists
        store = CronStore()
        assert len(store.load_all()) == 1
        assert sys["cron"]._scheduler.get_job(job_id) is not None

        # Remove
        sys["cron"].remove_job(job_id)

        # Verify gone from both
        assert len(store.load_all()) == 0
        assert sys["cron"]._scheduler.get_job(job_id) is None

        await sys["cron"].stop()

    async def test_remove_via_tool(self, tmp_path):
        """User removes job via cron_remove tool."""
        from intent_claw.tools import _current_workspace, _current_cron_scheduler

        sys = _build_full_system(tmp_path)
        ws_path = _init_workspace_dir(sys["ws_root"], "ws1")

        await sys["cron"].start()

        job_id = sys["cron"].add_job(
            "0 9 * * *",
            "news_agg",
            name="news_agg",
            trigger_type="connector",
            workspace=ws_path.name,
        )

        # Remove via tool
        tok_ws = _current_workspace.set(ws_path)
        tok_cron = _current_cron_scheduler.set(sys["cron"])
        try:
            from resources.tools.cron.cron import cron_remove, cron_list

            # Verify shows in list
            list_result = cron_list()
            assert "news_agg" in list_result

            # Remove
            remove_result = cron_remove(job_id)
            assert "removed" in remove_result

            # Verify gone
            list_result = cron_list()
            assert list_result == "(no cron jobs)"
        finally:
            _current_workspace.reset(tok_ws)
            _current_cron_scheduler.reset(tok_cron)

        await sys["cron"].stop()


# ═══════════════════════════════════════════════════════════════════════
# Scenario 7: All cron job types coexist as persisted jobs
# ═══════════════════════════════════════════════════════════════════════


class TestAllPersistedCoexistence:
    """Connector cron, workspace task cron, and
    scheduler-created cron jobs all coexist as persisted jobs in a unified store.
    """

    async def test_all_cron_types_persisted_and_visible(self, tmp_path):
        sys = _build_full_system(tmp_path)

        # Write connector for discovery
        connector_file = sys["resource_root"] / "connectors" / "news_agg.py"
        connector_file.write_text(SAMPLE_CONNECTOR_PY, encoding="utf-8")

        await sys["cron"].start()
        await sys["cm"].start()

        # Create workspace that declares the connector → cron registered on start
        project_dir = tmp_path / "production"
        project_dir.mkdir(parents=True, exist_ok=True)
        _init_git(project_dir)
        sys["wm"].create_workspace(
            "production", project_root=str(project_dir),
            connectors=["news_agg"],
        )
        await sys["wm"].start_workspace("production")

        # Add connector cron jobs through the scheduler.
        sys["cron"].add_job(
            "0 9 * * *", "news_agg", name="connector:news_agg",
            trigger_type="connector", workspace="production",
        )
        sys["cron"].add_job(
            "0 18 * * *", "news_agg", name="evening-news",
            trigger_type="connector", workspace="production",
        )

        # Add a workspace task cron
        sys["cron"].add_job(
            "*/5 * * * *", "health check", name="health",
            trigger_type="task", workspace="production",
        )

        # All three should be in list_jobs (DB-backed)
        db_jobs = sys["cron"].list_jobs()
        assert len(db_jobs) == 3

        names = {j.name for j in db_jobs}
        assert "connector:news_agg" in names  # connector cron
        assert "evening-news" in names         # dynamic connector cron
        assert "health" in names               # workspace task cron

        # All should also be in APScheduler
        aps_jobs = sys["cron"]._scheduler.get_jobs()
        assert len(aps_jobs) == 3

        await sys["wm"].stop_workspace("production")
        await sys["cm"].stop()
        await sys["cron"].stop()


