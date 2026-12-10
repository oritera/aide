"""E2E functional tests for multi-workspace isolation.

Tests the full user-perspective workflow:
- Two workspaces running simultaneously via gateway
- Heap/namespace isolation verified through python_exec
- Registry filtering verified per workspace

Run with: pytest tests/test_workspace_isolation_e2e.py -v
"""

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient

from intent_core.config.manager import AideConfig
from intent_core.executor.base import Executor
from intent_core.models.agent import AgentResponse
from intent_core.models.event import (
    ConversationTurnCompleteEvent,
    ConversationTurnStartEvent,
    TextPartEvent,
)
from intent_core.runtime.event import EventBus
from intent_claw.agent.loop import AgentLoop
from intent_claw.ingress.channel_manager import ChannelManager
from intent_claw.cron.scheduler import CronScheduler
from intent_claw.gateway.app import create_app
from intent_claw.workspace.manager import WorkspaceManager


# ── Helpers ──────────────────────────────────────────────────────────


def _init_workspace(root: Path, name: str) -> Path:
    """Create a workspace directory structure."""
    ws = root / name
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "memory").mkdir(exist_ok=True)
    (ws / ".aide" / "sessions").mkdir(parents=True, exist_ok=True)
    (ws / "skills").mkdir(exist_ok=True)
    (ws / "patterns").mkdir(exist_ok=True)
    return ws


class _MockExecutor(Executor):
    """Predictable executor that preserves the current clone contract."""

    async def run(self, prompt: str, **kwargs) -> AgentResponse:  # type: ignore[override]
        return AgentResponse(message="ok", raw_response="ok", usage={})


def _make_mock_executor() -> _MockExecutor:
    return _MockExecutor()


# ── Test: Two AgentLoops with isolated heap/namespace ────────────────


class TestAgentLoopIsolation:
    """Verify that two AgentLoop instances (simulating two workspaces)
    have completely isolated MTP Instances."""

    @pytest.fixture
    def loops(self, tmp_path):
        ws_a = _init_workspace(tmp_path, "ws-alpha")
        ws_b = _init_workspace(tmp_path, "ws-beta")

        ex_a = _make_mock_executor()
        ex_b = _make_mock_executor()

        config = AideConfig(claw={"workspace": str(tmp_path)})
        loop_a = AgentLoop(config=config, executor=ex_a, workspace=ws_a)
        loop_b = AgentLoop(config=config, executor=ex_b, workspace=ws_b)
        return loop_a, loop_b

    def test_mtp_instances_are_distinct(self, loops):
        """Each AgentLoop creates its own MTP Instance."""
        loop_a, loop_b = loops
        assert loop_a.tools.instance is not loop_b.tools.instance

    def test_heap_objects_are_distinct(self, loops):
        """Each AgentLoop's MTP Instance has a separate heap dict."""
        loop_a, loop_b = loops
        assert loop_a.tools.instance.heap is not loop_b.tools.instance.heap

    def test_exec_isolation_between_loops(self, loops):
        """Variables set in ws-alpha are not visible in ws-beta."""
        loop_a, loop_b = loops

        # Set a variable in ws-alpha
        loop_a.tools.instance.exec_sync(code="alpha_secret = 'classified'")

        # ws-beta should not see it
        out = loop_b.tools.instance.exec_sync(code="result = 'alpha_secret' in dir()")
        assert out.result is False

        # ws-alpha should still see it
        out = loop_a.tools.instance.exec_sync(code="result = alpha_secret")
        assert out.result == "classified"

    def test_heap_isolation_between_loops(self, loops):
        """heap['key'] in ws-alpha does not affect ws-beta."""
        loop_a, loop_b = loops

        loop_a.tools.instance.exec_sync(code="heap['data'] = [1, 2, 3]")
        loop_b.tools.instance.exec_sync(code="heap['data'] = 'hello'")

        assert loop_a.tools.instance.heap["data"] == [1, 2, 3]
        assert loop_b.tools.instance.heap["data"] == "hello"

    def test_builtins_isolation_between_loops(self, loops):
        """memory_write etc. in ws-alpha does not leak to ws-beta
        (both have them, but they are separate copies)."""
        loop_a, loop_b = loops

        # Both should have memory_write as a builtin
        out_a = loop_a.tools.instance.exec_sync(code="result = callable(memory_write)")
        assert out_a.result is True

        out_b = loop_b.tools.instance.exec_sync(code="result = callable(memory_write)")
        assert out_b.result is True

    def test_heap_function_routing_per_loop(self, loops):
        """Module-level heap_set/heap_get route to the correct Instance."""
        from mtp.runtime import set_instance, reset_instance, heap_set, heap_get

        loop_a, loop_b = loops

        # Set heap in context of loop_a
        token_a = set_instance(loop_a.tools.instance)
        heap_set("ws_name", "alpha")
        reset_instance(token_a)

        # Set heap in context of loop_b
        token_b = set_instance(loop_b.tools.instance)
        heap_set("ws_name", "beta")
        reset_instance(token_b)

        assert loop_a.tools.instance.heap["ws_name"] == "alpha"
        assert loop_b.tools.instance.heap["ws_name"] == "beta"

    def test_continuity_within_same_instance(self, loops):
        """Variables persist across multiple exec() calls within the same Instance."""
        loop_a, _ = loops

        loop_a.tools.instance.exec_sync(code="counter = 0")
        loop_a.tools.instance.exec_sync(code="counter += 1")
        loop_a.tools.instance.exec_sync(code="counter += 1")
        out = loop_a.tools.instance.exec_sync(code="result = counter")
        assert out.result == 2


# ── Test: Registry filtering ─────────────────────────────────────────


class TestRegistryFiltering:
    """Verify that per-workspace registry filtering works correctly."""

    def test_filtered_registry_none_when_no_config(self, tmp_path):
        """A workspace without filters still receives an isolated builtin registry."""
        ws = _init_workspace(tmp_path, "ws-default")
        ex = _make_mock_executor()
        config = AideConfig(claw={"workspace": str(tmp_path)})
        loop = AgentLoop(config=config, executor=ex, workspace=ws)
        from mtp.infra import registry as global_registry

        assert loop.tools.registry is not global_registry
        assert set(loop.tools.registry.list_namespaces()) >= {"aide", "mtp"}


# ── Test: Gateway multi-workspace trigger isolation ──────────────────


def _make_gateway_app(tmp_path: Path):
    """Build gateway app with real ExecutionGateway + ChannelStore for workspace isolation testing."""
    from intent_claw.store import init_global_db, set_global_root
    from intent_claw.ingress.gateway import ExecutionGateway
    from intent_claw.ingress.store import ChannelStore

    (tmp_path / "workspaces").mkdir(exist_ok=True)

    set_global_root(tmp_path)
    init_global_db()

    ex = _make_mock_executor()
    config = AideConfig(claw={"workspace": str(tmp_path)})
    eb = EventBus()
    cron = CronScheduler()

    workspace_manager = WorkspaceManager(
        config=config,
        executor=ex,
        event_bus=eb,
        cron_scheduler=cron,
    )

    gateway = ExecutionGateway(workspace_manager)
    cron.bind(gateway)
    workspace_manager.set_gateway(gateway)
    channel_store = ChannelStore()
    cm = ChannelManager(eb, gateway)
    app = create_app(
        workspace_manager=workspace_manager,
        event_bus=eb,
        cron_scheduler=cron,
        channel_manager=cm,
        gateway=gateway,
        channel_store=channel_store,
        enable_worker_registry=False,
    )
    return app, cron, workspace_manager


class TestGatewayWorkspaceIsolation:
    """Test workspace isolation through the gateway HTTP API."""

    @pytest.fixture
    async def env(self, tmp_path):
        app, cron, workspace_manager = _make_gateway_app(tmp_path)
        await cron.start()

        transport = ASGITransport(app=app)
        async with AsyncClient(
            transport=transport, base_url="http://test", timeout=30
        ) as c:
            yield {
                "client": c,
                "cron": cron,
                "ws_manager": workspace_manager,
                "tmp_path": tmp_path,
            }
        await workspace_manager.stop()
        await cron.stop()
        from intent_claw.store import reset_engines

        reset_engines()

    async def test_create_two_workspaces(self, env):
        """Can create two distinct workspaces via API."""
        c = env["client"]
        tmp_path = env["tmp_path"]

        for name in ("ws-alpha", "ws-beta"):
            project = tmp_path / name
            project.mkdir(parents=True, exist_ok=True)
            subprocess.run(
                ["git", "init"], cwd=str(project), capture_output=True, check=True
            )
            subprocess.run(
                ["git", "commit", "--allow-empty", "-m", "initial"],
                cwd=str(project),
                capture_output=True,
                check=True,
            )

        r1 = await c.post(
            "/workspaces",
            json={"name": "ws-alpha", "project_root": str(tmp_path / "ws-alpha")},
        )
        r2 = await c.post(
            "/workspaces",
            json={"name": "ws-beta", "project_root": str(tmp_path / "ws-beta")},
        )

        assert r1.status_code in (200, 201)
        assert r2.status_code in (200, 201)

        # List should show both
        r = await c.get("/workspaces")
        names = [w["name"] for w in r.json()["workspaces"]]
        assert "ws-alpha" in names
        assert "ws-beta" in names

    async def test_workspace_instances_isolated(self, env):
        """Starting two workspaces creates isolated AgentLoop instances."""
        wm = env["ws_manager"]
        c = env["client"]
        tmp_path = env["tmp_path"]

        # Create and start both
        for name in ("ws-alpha", "ws-beta"):
            project = tmp_path / f"{name}-iso"
            project.mkdir(parents=True, exist_ok=True)
            subprocess.run(
                ["git", "init"], cwd=str(project), capture_output=True, check=True
            )
            subprocess.run(
                ["git", "commit", "--allow-empty", "-m", "initial"],
                cwd=str(project),
                capture_output=True,
                check=True,
            )
            await c.post(
                "/workspaces", json={"name": name, "project_root": str(project)}
            )
        await c.post("/workspaces/ws-alpha/start")
        await c.post("/workspaces/ws-beta/start")

        # Verify both are running with separate MTP instances
        alpha_inst = wm._instances.get("ws-alpha")
        beta_inst = wm._instances.get("ws-beta")

        if alpha_inst and beta_inst:
            alpha_loop = alpha_inst.agent_loop
            beta_loop = beta_inst.agent_loop
            assert alpha_loop.tools.instance is not beta_loop.tools.instance
            assert alpha_loop.tools.instance.heap is not beta_loop.tools.instance.heap

        # Stop both
        await c.post("/workspaces/ws-alpha/stop")
        await c.post("/workspaces/ws-beta/stop")

    async def test_executor_and_recorder_stay_bound_to_the_correct_workspace(self, env):
        wm = env["ws_manager"]
        c = env["client"]
        tmp_path = env["tmp_path"]

        for name in ("ws-alpha", "ws-beta"):
            project = tmp_path / f"{name}-bound"
            project.mkdir(parents=True, exist_ok=True)
            subprocess.run(
                ["git", "init"], cwd=str(project), capture_output=True, check=True
            )
            subprocess.run(
                ["git", "commit", "--allow-empty", "-m", "initial"],
                cwd=str(project),
                capture_output=True,
                check=True,
            )
            await c.post(
                "/workspaces", json={"name": name, "project_root": str(project)}
            )

        await c.post("/workspaces/ws-alpha/start")
        await c.post("/workspaces/ws-beta/start")

        alpha_inst = wm.get_instance("ws-alpha")
        beta_inst = wm.get_instance("ws-beta")
        assert alpha_inst is not None
        assert beta_inst is not None
        assert alpha_inst.agent_loop.executor is not beta_inst.agent_loop.executor

        async def _alpha_run(prompt, **kwargs):
            from datetime import datetime, timezone

            ts = datetime.now(timezone.utc).isoformat()
            turn_id = "alpha-turn"
            alpha_inst.agent_loop.executor.event_bus.publish(
                ConversationTurnStartEvent(
                    turn_id=turn_id,
                    agent_name="mock",
                    user_prompt=prompt,
                    timestamp=ts,
                )
            )
            alpha_inst.agent_loop.executor.event_bus.publish(
                TextPartEvent(
                    turn_id=turn_id,
                    agent_name="mock",
                    message_index=0,
                    message_kind="response",
                    part_kind="text",
                    content="alpha workspace output",
                    timestamp=ts,
                )
            )
            alpha_inst.agent_loop.executor.event_bus.publish(
                ConversationTurnCompleteEvent(
                    turn_id=turn_id,
                    agent_name="mock",
                    total_messages=1,
                    total_usage=None,
                    timestamp=ts,
                )
            )
            return AgentResponse(message="done", raw_response="done", usage={})

        alpha_inst.agent_loop.executor.run = AsyncMock(side_effect=_alpha_run)

        response = await c.post(
            "/workspaces/ws-alpha/trigger",
            json={
                "channel": "api",
                "session_id": "bound-check",
                "prompt": "verify alpha binding",
                "publish_outbound": False,
            },
        )
        assert response.status_code == 200

        assert alpha_inst.agent_loop.context_bus is not None
        await alpha_inst.agent_loop.context_bus.flush()

        alpha_records = wm.session_manager("ws-alpha").read_event_records("bound-check")
        beta_records = wm.session_manager("ws-beta").read_event_records("bound-check")

        alpha_turn_events = [
            record.event_type
            for record in alpha_records
            if record.event_type
            in {
                "ConversationTurnStartEvent",
                "TextPartEvent",
                "ConversationTurnCompleteEvent",
            }
        ]
        assert alpha_turn_events.count("ConversationTurnStartEvent") >= 1
        assert alpha_turn_events.count("ConversationTurnCompleteEvent") >= 1
        assert alpha_turn_events.count(
            "ConversationTurnStartEvent"
        ) == alpha_turn_events.count("ConversationTurnCompleteEvent")
        assert beta_records == []
