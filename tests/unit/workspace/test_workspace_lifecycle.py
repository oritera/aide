"""Workspace lifecycle tests.

Covers:
- Full instance lifecycle: create → start → dispatch → stop → delete
- ensure_started auto-start and idempotency
- _stop_instance logs warnings instead of swallowing exceptions
- create_workspace atomicity — no partial state on failure
- Temp scheduler concept fully removed
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from intent_config import AideConfig
from intent_claw.store import init_global_db, reset_engines, set_global_root
from intent_claw.scheduler import SessionScheduler
from intent_claw.workspace._lifecycle import WorkspaceLifecycle
from intent_claw.workspace.store import WorkspaceStore


# ── Helpers ──────────────────────────────────────────────────────────


def _setup_db(tmp_path: Path) -> None:
    set_global_root(tmp_path)
    init_global_db()


def _make_executor_mock():
    def _new_executor():
        executor = MagicMock()
        executor.infra_paths = []
        executor.mcp_url = ""
        executor.workspace = None
        executor.workspace_name = ""

        def _bind_runtime(**kwargs):
            for key, value in kwargs.items():
                setattr(executor, key, value)

        executor.bind_runtime.side_effect = _bind_runtime
        executor.clone.side_effect = _new_executor
        executor.connect = AsyncMock()
        executor.disconnect = AsyncMock()
        return executor

    return _new_executor()


def _make_manager(tmp_path: Path, resource_root: Path | None = None):
    from intent_claw.workspace.manager import WorkspaceManager

    _setup_db(tmp_path)

    config = AideConfig()
    config.claw.workspace = str(tmp_path)
    config.claw.data_root = str(tmp_path / "data")
    config.claw.github = False
    executor = _make_executor_mock()
    event_bus = MagicMock()
    event_bus.subscribe_all = MagicMock()
    event_bus.unsubscribe_all = MagicMock()
    cron = MagicMock()

    mgr = WorkspaceManager(
        config=config,
        executor=executor,
        event_bus=event_bus,
        cron_scheduler=cron,
        resource_root=resource_root or (tmp_path / "global_workspace"),
        config_path=tmp_path / "aide.yaml",
    )
    gateway = MagicMock()
    gateway.workspace_manager = mgr
    gateway._registry = None
    mgr.set_gateway(gateway)
    return mgr


def _make_project(tmp_path: Path, name: str = "test-project") -> Path:
    project = tmp_path / name
    project.mkdir()
    subprocess.run(
        ["git", "init"], cwd=str(project),
        capture_output=True, check=True,
    )
    subprocess.run(
        ["git", "commit", "--allow-empty", "-m", "initial"],
        cwd=str(project), capture_output=True, check=True,
    )
    return project


@dataclass(slots=True)
class WorkerDaemonCall:
    workspace: Path | None = None
    workspace_name: str = ""


@pytest.fixture(autouse=True)
def _cleanup_engines():
    yield
    reset_engines()


# ══════════════════════════════════════════════════════════════════════
# Instance Lifecycle
# ══════════════════════════════════════════════════════════════════════


class TestInstanceLifecycle:
    """Full workspace instance lifecycle: create → start → dispatch → stop → delete."""

    @pytest.mark.asyncio
    async def test_full_lifecycle(self, tmp_path):
        """create → ensure_started → stop → delete."""
        project = _make_project(tmp_path)
        mgr = _make_manager(tmp_path)
        mgr._config.claw.workspace = str(project)

        # Create
        info = mgr.create_workspace("lifecycle", project_root=str(project))
        assert info.name == "lifecycle"

        # Start via ensure_started
        scheduler = await mgr.ensure_started("lifecycle")
        assert scheduler is not None
        assert "lifecycle" in mgr._instances
        assert mgr.get_worker_pool("lifecycle") is not None

        # Stop
        status = await mgr.stop_workspace("lifecycle")
        assert "lifecycle" not in mgr._instances
        assert mgr.get_worker_pool("lifecycle") is None
        assert not status.enabled

        # Delete
        deleted = await mgr.delete_workspace("lifecycle")
        assert deleted

    @pytest.mark.asyncio
    async def test_ensure_started_auto_starts(self, tmp_path):
        """ensure_started creates instance if workspace not running."""
        project = _make_project(tmp_path, "auto-start")
        mgr = _make_manager(tmp_path)
        mgr._config.claw.workspace = str(project)

        mgr.create_workspace("auto-start", project_root=str(project))

        assert "auto-start" not in mgr._instances
        scheduler = await mgr.ensure_started("auto-start")
        assert "auto-start" in mgr._instances
        assert scheduler is not None
        assert mgr.get_worker_pool("auto-start") is not None

    @pytest.mark.asyncio
    async def test_ensure_started_returns_existing(self, tmp_path):
        """ensure_started returns same scheduler if already started."""
        project = _make_project(tmp_path, "existing")
        mgr = _make_manager(tmp_path)
        mgr._config.claw.workspace = str(project)

        mgr.create_workspace("existing", project_root=str(project))

        sched1 = await mgr.ensure_started("existing")
        sched2 = await mgr.ensure_started("existing")
        assert sched1 is sched2

    @pytest.mark.asyncio
    async def test_ensure_started_bootstraps_template_tasks_without_default_chat_session(self, tmp_path):
        """Workspace start should register template tasks without auto-seeding a default session."""
        from intent_claw.session.identity import DEFAULT_TASK_NAME
        from intent_claw.session.manager import SessionManager
        from intent_claw.task.store import TaskStore
        from intent_claw.workspace.store import ResourceRecord

        project = _make_project(tmp_path, "bootstrap-tasks")
        mgr = _make_manager(tmp_path)
        mgr._config.claw.workspace = str(project)

        task_dir = mgr._resource_root / "tasks" / "daily-monitor"
        task_dir.mkdir(parents=True, exist_ok=True)
        (task_dir / "TASK.md").write_text(
            "---\n"
            "name: daily-monitor\n"
            "description: Daily monitor\n"
            "session_mode: persistent\n"
            "---\n\n"
            "Watch drift.\n",
            encoding="utf-8",
        )
        mgr._resource_store.save(ResourceRecord(
            id="task:daily-monitor",
            type="task",
            name="daily-monitor",
            description="Daily monitor",
            metadata_json=json.dumps({"template": "mapping"}),
        ))
        mgr.put_global_template(
            "mapping",
            {"description": "Mapping template", "resources": {"tasks": ["daily-monitor"]}},
        )

        mgr.create_workspace("bootstrap-tasks", template="mapping", project_root=str(project))
        await mgr.ensure_started("bootstrap-tasks")

        tasks = {
            task.name: task
            for task in TaskStore().list_by_workspace("bootstrap-tasks")
        }
        assert "daily-monitor" in tasks
        assert DEFAULT_TASK_NAME in tasks

        sessions = SessionManager(mgr.resolve_data_root("bootstrap-tasks"))
        assert sessions.list_sessions() == []

    @pytest.mark.asyncio
    async def test_start_workspace_ensures_default_handoff_channel_after_ioa_bootstrap(self, tmp_path):
        project = _make_project(tmp_path, "ioa-handoff")
        mgr = _make_manager(tmp_path)
        mgr._gateway = None
        mgr._config.claw.workspace = str(project)
        mgr.create_workspace("ioa-handoff", project_root=str(project))

        bootstrap = AsyncMock(return_value=True)
        start_channels = AsyncMock()
        with (
            patch.object(mgr._lifecycle, "_ensure_workspace_ioa_bootstrap", bootstrap),
            patch.object(mgr._channels, "start_all_for_workspace", start_channels),
        ):
            await mgr.start_workspace("ioa-handoff")
            await mgr.start_workspace("ioa-handoff")

        configs = mgr.list_workspace_channel_configs("ioa-handoff")
        handoff_configs = [
            config for config in configs
            if config.get("name") == "handoff" and config.get("type") == "handoff"
        ]
        assert len(handoff_configs) == 1
        assert handoff_configs[0]["enabled"] is True

        assert bootstrap.await_count == 2
        assert start_channels.await_count == 2
        first_start_record = start_channels.await_args_list[0].args[1]
        assert any(
            item.get("name") == "handoff" and item.get("type") == "handoff"
            for item in json.loads(first_start_record.channels)
        )

    @pytest.mark.asyncio
    async def test_ensure_started_not_found_raises(self, tmp_path):
        """ensure_started raises ValueError for unknown workspace."""
        mgr = _make_manager(tmp_path)

        with pytest.raises(ValueError, match="not found"):
            await mgr.ensure_started("nonexistent")


# ══════════════════════════════════════════════════════════════════════
# _stop_instance Logging
# ══════════════════════════════════════════════════════════════════════


class TestStopInstanceLogging:
    """Verify _stop_instance logs warnings instead of swallowing."""

    @pytest.mark.asyncio
    async def test_recorder_stop_failure_logged(self, tmp_path, caplog):
        """Recorder stop failure is logged as warning."""
        project = _make_project(tmp_path, "rec-fail")
        mgr = _make_manager(tmp_path)
        mgr._config.claw.workspace = str(project)

        mgr.create_workspace("rec-fail", project_root=str(project))
        await mgr.ensure_started("rec-fail")

        # Inject a mock recorder that fails on stop
        mock_recorder = MagicMock()
        mock_recorder.stop.side_effect = RuntimeError("recorder error")
        mgr._instances["rec-fail"].recorder = mock_recorder

        with caplog.at_level(logging.WARNING, logger="intent_claw.workspace._lifecycle"):
            await mgr._lifecycle._stop_instance("rec-fail")

        assert any("Failed to stop recorder" in r.message for r in caplog.records)

    @pytest.mark.asyncio
    async def test_agent_loop_cleanup_failure_logged(self, tmp_path, caplog):
        """AgentLoop cleanup failure is logged as warning."""
        project = _make_project(tmp_path, "loop-fail")
        mgr = _make_manager(tmp_path)
        mgr._config.claw.workspace = str(project)

        mgr.create_workspace("loop-fail", project_root=str(project))
        await mgr.ensure_started("loop-fail")

        # Make agent_loop.cleanup raise
        mgr._instances["loop-fail"].agent_loop.cleanup = AsyncMock(
            side_effect=RuntimeError("cleanup error"),
        )

        with caplog.at_level(logging.WARNING, logger="intent_claw.workspace._lifecycle"):
            await mgr._lifecycle._stop_instance("loop-fail")

        assert any("Failed to cleanup agent loop" in r.message for r in caplog.records)


# ══════════════════════════════════════════════════════════════════════
# create_workspace Atomicity
# ══════════════════════════════════════════════════════════════════════


class TestCreateWorkspaceAtomicity:
    """Verify create_workspace is atomic — no partial state on failure."""

    def test_workspace_root_failure_raises(self, tmp_path):
        """create_workspace should surface setup failures."""
        project = _make_project(tmp_path, "root-fail")

        mgr = _make_manager(tmp_path)
        with patch.object(mgr, "_ensure_workspace_roots", side_effect=ValueError("workspace root setup failed")):
            with pytest.raises(ValueError, match="workspace root setup failed"):
                mgr.create_workspace("root-fail", project_root=str(project))

    def test_no_record_saved_on_failure(self, tmp_path):
        """No SQLite record remains if creation fails."""
        project = _make_project(tmp_path, "no-record")

        mgr = _make_manager(tmp_path)
        with patch.object(mgr, "_ensure_workspace_identity", side_effect=ValueError("identity failed")):
            with pytest.raises(ValueError, match="identity failed"):
                mgr.create_workspace("no-record", project_root=str(project))

        store = WorkspaceStore()
        assert store.get("no-record") is None


class TestWorkspaceSandboxRuntime:
    def test_template_sandbox_is_persisted_per_workspace(self, tmp_path):
        project = _make_project(tmp_path, "sandbox-template")
        mgr = _make_manager(tmp_path)
        mgr._config.claw.workspace = str(project)

        mgr.put_global_template(
            "ctf",
            {
                "description": "CTF template",
                "resources": {},
                "sandbox": {"enabled": True, "image": "kalilinux/kali-rolling"},
            },
        )

        info = mgr.create_workspace("sandbox-template", template="ctf", project_root=str(project))
        record = WorkspaceStore().get("sandbox-template")

        assert info.sandbox.enabled is True
        assert info.sandbox.image == "kalilinux/kali-rolling"
        assert record is not None
        assert record.sandbox_enabled is True
        assert record.sandbox_image == "kalilinux/kali-rolling"

    @pytest.mark.asyncio
    @pytest.mark.skip(reason="Sandbox worker spawning via --gateway WS not yet implemented")
    async def test_start_sandbox_workspace_spawns_worker_with_gateway(self, tmp_path, monkeypatch):
        pass


class TestCliToolPathBootstrap:
    def test_candidate_cli_dirs_finds_repo_venv(self, tmp_path):
        repo_root = tmp_path / "myproject"
        project_root = repo_root / "projects" / "project-demo"
        cli_path = repo_root / ".venv" / "Scripts" / "mytool.exe"
        cli_path.parent.mkdir(parents=True, exist_ok=True)
        cli_path.write_text("", encoding="utf-8")
        project_root.mkdir(parents=True, exist_ok=True)

        candidates = WorkspaceLifecycle._candidate_cli_dirs(project_root, "mytool")

        assert candidates == [cli_path.parent.resolve()]

    def test_ensure_cli_tools_on_path_prepends_once(self, tmp_path, monkeypatch):
        repo_root = tmp_path / "myproject"
        project_root = repo_root / "projects" / "project-demo"
        cli_dir = repo_root / ".venv" / "Scripts"
        cli_path = cli_dir / "mytool.exe"
        cli_dir.mkdir(parents=True, exist_ok=True)
        cli_path.write_text("", encoding="utf-8")
        project_root.mkdir(parents=True, exist_ok=True)

        original_path = f"{tmp_path}{os.pathsep}{tmp_path / 'bin'}"
        monkeypatch.setenv("PATH", original_path)
        monkeypatch.setattr("intent_claw.workspace._lifecycle.shutil.which", lambda name: None)

        mgr = _make_manager(tmp_path)
        mgr._config.claw.cli_tools = ["mytool"]

        mgr._lifecycle._ensure_cli_tools_on_path(project_root)
        first_path = os.environ["PATH"]
        mgr._lifecycle._ensure_cli_tools_on_path(project_root)

        assert first_path == os.environ["PATH"]  # idempotent
        assert os.environ["PATH"].split(os.pathsep).count(str(cli_dir.resolve())) == 1
        assert os.environ["PATH"].endswith(original_path)


class TestWorkspaceMcpServer:
    @pytest.mark.asyncio
    async def test_workspace_mcp_server_exposes_runtime_instance_tools(self, tmp_path):
        """Workspace MCP should expose explicit instance lifecycle tools and keep inner traces inside python_exec."""
        pytest.importorskip("mcp")

        from mtp.core.mcp_client import ManagedMcpSession
        from mtp.infra.models import McpInfra

        project = _make_project(tmp_path, "mcp-server")
        mgr = _make_manager(tmp_path)
        mgr._config.claw.workspace = str(project)
        mgr.create_workspace("mcp-server", project_root=str(project))

        try:
            await mgr.ensure_started("mcp-server")
            instance = mgr._instances["mcp-server"]
            mcp_url = instance.agent_loop.executor.mcp_url
            assert isinstance(mcp_url, str) and mcp_url

            entry = McpInfra(
                type="mcp",
                name="workspace",
                transport="streamable-http",
                url=mcp_url,
            )
            session = ManagedMcpSession(entry)
            try:
                tools = await session.list_tools()
                assert sorted(tool.name for tool in tools) == [
                    "close_instance",
                    "list_instances",
                    "new_instance",
                    "python_exec",
                ]

                created = await session.call_tool("new_instance", {})
                created_text = created.content[0]["text"].strip()
                instance_id = json.loads(created_text) if created_text.startswith('"') else created_text

                result = await session.call_tool(
                    "python_exec",
                    {
                        "instance_id": instance_id,
                        "code": (
                            "text = read('.aide/AGENTS.md')\n"
                            "text.splitlines()[0]"
                        ),
                    },
                )
                closed = await session.call_tool("close_instance", {"instance_id": instance_id})
            finally:
                await session.close()

            payload = json.loads(result.content[0]["text"])
            closed_text = closed.content[0]["text"].strip()
            assert json.loads(closed_text) if closed_text.startswith(("t", "f")) else closed_text == "True"
            assert payload["result"] == "# mcp-server"
            assert payload["tool_calls"][0]["qualified_name"] in {"fs.fs.read", "aide.fs.read", "mtp.fs.read"}
            assert payload["tool_calls"][0]["args"] == [".aide/AGENTS.md"]
        finally:
            await mgr.stop_workspace("mcp-server")


class TestMcpUrlAfterClone:
    """Verify mcp_url is set by workspace layer, not carried through clone."""

    def test_refresh_instance_config_preserves_mcp_url(self, tmp_path):
        """_refresh_instance_config copies mcp_url from previous executor to refreshed one."""
        from intent_claw.workspace._lifecycle import WorkspaceInstance

        mgr = _make_manager(tmp_path)

        # Build a minimal mock instance
        previous_executor = MagicMock()
        previous_executor.mcp_url = "http://127.0.0.1:12345/mcp"
        previous_executor.event_bus = MagicMock()

        agent_loop = MagicMock()
        agent_loop.executor = previous_executor
        agent_loop.config = mgr._config
        agent_loop.context_builder = MagicMock()
        agent_loop.memory_loader = MagicMock()
        agent_loop.tools = MagicMock()

        instance = MagicMock(spec=WorkspaceInstance)
        instance.workspace_path = tmp_path
        instance.agent_loop = agent_loop
        instance.name = "test-ws"
        instance.mcp_url = "http://127.0.0.1:12345/mcp"

        # Stub executor refresh to return a fresh mock.
        cloned = MagicMock()
        cloned.mcp_url = None
        cloned.bind_runtime.side_effect = lambda **kwargs: [
            setattr(cloned, key, value) for key, value in kwargs.items()
        ]
        mgr._lifecycle._resolve_executor_template = MagicMock(return_value=cloned)

        mgr._lifecycle._refresh_instance_config(instance)

        assert cloned.mcp_url == "http://127.0.0.1:12345/mcp"
        assert agent_loop.executor is cloned


class TestExecutorClone:
    def test_clone_simple_executor_uses_base_contract(self, tmp_path):
        from intent_core.executor.base import Executor

        class _SimpleExecutor(Executor):
            async def run(self, prompt: str, **kwargs):
                raise AssertionError("run() should not be called in clone test")

        template = _SimpleExecutor(model="demo")
        template.event_bus = MagicMock()
        template.bind_runtime(
            infra_paths=[tmp_path / "infra.yaml"],
            workspace=tmp_path,
            workspace_name="alpha",
            mcp_url="http://127.0.0.1:3333/mcp",
        )

        cloned = template.clone()

        assert cloned is not template
        assert cloned.model == "demo"
        assert cloned.event_bus is template.event_bus
        assert cloned.workspace == tmp_path
        assert cloned.workspace_name == "alpha"
        assert cloned.mcp_url == "http://127.0.0.1:3333/mcp"
        assert cloned.infra_paths == [tmp_path / "infra.yaml"]
        assert cloned._registry is None

    def test_clone_codex_executor_preserves_reasoning_effort(self, tmp_path):
        from intent_core.executor.codex import CodexExecutor

        mgr = _make_manager(tmp_path)
        template = CodexExecutor(
            model="o3",
            reasoning_effort="high",
            sandbox="read-only",
            cwd=str(tmp_path),
            ephemeral=False,
            extra_args=["--skip-git-repo-check"],
        )

        mgr._executor = None
        cloned = mgr._lifecycle._resolve_executor_template(template, rebuild_from_config=False)

        assert isinstance(cloned, CodexExecutor)
        assert cloned.model_name == "o3"
        assert cloned.reasoning_effort == "high"
        assert cloned.sandbox == "read-only"
        assert cloned.cwd == str(tmp_path)
        assert cloned.ephemeral is False
        assert cloned.extra_args == ["--skip-git-repo-check"]

