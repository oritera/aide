"""Tests for connector job lifecycle hooks (BEFORE/AFTER_CONNECTOR_JOB).

Payloads include the common envelope (hook_event_name injected by dispatcher)
plus event-specific fields. See intent_core.models.hooks HOOK_ENVELOPE_KEYS / HOOK_EVENT_KEYS.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path
import tempfile
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from intent_claw.models.connector import (
    ConnectorConfig,
    ConnectorEvent,
    ConnectorJob,
    EventResult,
    JobStatus,
)
from intent_claw.models.hooks import (
    MODIFYING_EVENTS,
    HookAction,
    HookEntry,
    HookEvent,
    HookResult,
)
from intent_claw.hooks.dispatcher import HookDispatcher
from intent_claw.connector.loader import ConnectorLoader
from intent_claw.connector.manager import ConnectorManager
from intent_claw.connector.store import ConnectorStore


# ── Helpers ──────────────────────────────────────────────────────────


class FakeConnector:
    """Minimal connector stub for testing."""

    def __init__(self, events=None, *, on_complete_error=None):
        self.config = ConnectorConfig(name="test-connector", description="test")
        self._events = events or [
            ConnectorEvent(content="issue #1", key="issue-1", updated_at="2025-01-01T00:00:00Z"),
        ]
        self._on_complete_called = False
        self._on_complete_error = on_complete_error

    async def fetch(self):
        return self._events

    async def on_complete(self, job):
        self._on_complete_called = True
        if self._on_complete_error:
            raise self._on_complete_error


def _make_manager(*, hooks=None, tmp_path=None):
    """Create a ConnectorManager with real runtime types and mocked side effects."""
    resource_root = tmp_path or Path(tempfile.mkdtemp(prefix="connector-hooks-"))
    resource_root.mkdir(parents=True, exist_ok=True)
    event_bus = MagicMock()
    gateway = MagicMock()
    cron_scheduler = MagicMock()
    mgr = ConnectorManager(
        resource_root=resource_root,
        event_bus=event_bus,
        gateway=gateway,
        cron_scheduler=cron_scheduler,
        hooks=hooks,
    )
    mock_store = mgr._store
    mock_store.filter_new_events = MagicMock(side_effect=lambda name, events: events)
    mock_store.save_job = MagicMock()
    mock_store.save_results = MagicMock()
    mock_store.upsert_cursor = MagicMock()
    mock_executor = MagicMock()
    mock_executor.run = AsyncMock(return_value=None)
    mgr._executor = mock_executor
    return mgr, mock_store, mock_executor


def _make_job(connector_name="test-connector"):
    return ConnectorJob(
        id="job-001",
        connector_name=connector_name,
        trigger="manual",
        created_at=datetime.now(timezone.utc).isoformat(),
    )


async def _run_job(mgr: ConnectorManager, job: ConnectorJob, connector, *, workspace: str = ""):
    return await mgr._run_job(
        job,
        connector,
        runtime=mgr._default_runtime(),
        workspace=workspace,
    )


# ── Test: HookEvent enum additions ──────────────────────────────────


class TestHookEventEnumExtension:
    def test_before_connector_job_exists(self):
        assert HookEvent.BEFORE_CONNECTOR_JOB == "before_connector_job"

    def test_after_connector_job_exists(self):
        assert HookEvent.AFTER_CONNECTOR_JOB == "after_connector_job"

    def test_before_connector_job_is_modifying(self):
        assert HookEvent.BEFORE_CONNECTOR_JOB in MODIFYING_EVENTS

    def test_after_connector_job_is_not_modifying(self):
        assert HookEvent.AFTER_CONNECTOR_JOB not in MODIFYING_EVENTS


# ── Test: BEFORE hook BLOCK cancels job ──────────────────────────────


class TestBeforeConnectorJobBlock:
    @pytest.mark.asyncio
    async def test_block_cancels_job(self):
        """BEFORE_CONNECTOR_JOB returning BLOCK → job cancelled, executor not called."""
        hooks = HookDispatcher()

        @hooks.on(HookEvent.BEFORE_CONNECTOR_JOB)
        def blocker(event, payload):
            return HookResult(action=HookAction.BLOCK, reason="maintenance window")

        mgr, mock_store, mock_executor = _make_manager(hooks=hooks)
        connector = FakeConnector()
        job = _make_job()

        await _run_job(mgr, job, connector)

        assert job.status == JobStatus.CANCELLED
        assert "Blocked by hook" in job.error
        assert "maintenance window" in job.error
        mock_executor.run.assert_not_called()
        mock_store.save_job.assert_called_once_with(job)

    @pytest.mark.asyncio
    async def test_block_does_not_call_on_complete(self):
        """When BLOCKED, connector.on_complete() must not be called."""
        hooks = HookDispatcher()

        @hooks.on(HookEvent.BEFORE_CONNECTOR_JOB)
        def blocker(event, payload):
            return HookResult(action=HookAction.BLOCK, reason="denied")

        mgr, _, _ = _make_manager(hooks=hooks)
        connector = FakeConnector()
        job = _make_job()

        await _run_job(mgr, job, connector)

        assert not connector._on_complete_called


# ── Test: BEFORE hook MODIFY overrides workspace ─────────────────────


class TestBeforeConnectorJobModify:
    @pytest.mark.asyncio
    async def test_modify_workspace(self):
        """BEFORE_CONNECTOR_JOB returning MODIFY with workspace → workspace overridden."""
        hooks = HookDispatcher()

        @hooks.on(HookEvent.BEFORE_CONNECTOR_JOB)
        def modify_ws(event, payload):
            return {"workspace": "/custom/workspace"}

        mgr, mock_store, mock_executor = _make_manager(hooks=hooks)
        connector = FakeConnector()
        job = _make_job()

        # Executor.run needs to return a job
        mock_executor.run = AsyncMock(return_value=job)

        await _run_job(mgr, job, connector, workspace="original")

        # Verify executor was called with the overridden workspace
        mock_executor.run.assert_called_once()
        call_kwargs = mock_executor.run.call_args
        assert call_kwargs.kwargs.get("workspace") == "/custom/workspace"

    @pytest.mark.asyncio
    async def test_modify_preserves_original_when_no_workspace_key(self):
        """MODIFY data without 'workspace' key keeps original workspace."""
        hooks = HookDispatcher()

        @hooks.on(HookEvent.BEFORE_CONNECTOR_JOB)
        def modify_other(event, payload):
            return {"some_other_key": "value"}

        mgr, _, mock_executor = _make_manager(hooks=hooks)
        connector = FakeConnector()
        job = _make_job()
        mock_executor.run = AsyncMock(return_value=job)

        await _run_job(mgr, job, connector, workspace="original")

        call_kwargs = mock_executor.run.call_args
        assert call_kwargs.kwargs.get("workspace") == "original"

    @pytest.mark.asyncio
    async def test_modify_workspace_rebinds_runtime_persistence(self, tmp_path):
        """Workspace rewrite must also switch store/export ownership, not just execution."""
        hooks = HookDispatcher()

        @hooks.on(HookEvent.BEFORE_CONNECTOR_JOB)
        def modify_ws(event, payload):
            return {"workspace": "rerouted"}

        mgr, original_store, mock_executor = _make_manager(hooks=hooks, tmp_path=tmp_path)
        connector = FakeConnector()
        job = _make_job()
        mock_executor.run = AsyncMock(return_value=job)

        rerouted_store = MagicMock()
        rerouted_store.filter_new_events.side_effect = lambda name, events: events
        rerouted_store.save_job = MagicMock()
        rerouted_store.save_results = MagicMock()
        rerouted_store.upsert_cursor = MagicMock()
        rerouted_runtime = type(mgr._default_runtime()).model_construct(
            config_root=tmp_path / "rerouted",
            data_root=tmp_path / "rerouted",
            loader=ConnectorLoader(tmp_path / "rerouted"),
            store=rerouted_store,
            hooks=hooks,
        )

        with patch.object(
            mgr,
            "_runtime_for",
            side_effect=lambda workspace="": rerouted_runtime if workspace == "rerouted" else mgr._default_runtime(),
        ), patch.object(mgr, "_write_session_markdown") as write_markdown:
            await _run_job(mgr, job, connector, workspace="original")

        original_store.save_results.assert_not_called()
        rerouted_store.save_job.assert_called_once_with(job)
        rerouted_store.save_results.assert_called_once_with(job)
        write_markdown.assert_called_once_with(job, rerouted_runtime.data_root)
        assert mgr._active_job_workspaces[job.id] == str(rerouted_runtime.data_root)


# ── Test: BEFORE hook payload contains expected fields ───────────────


class TestBeforeConnectorJobPayload:
    @pytest.mark.asyncio
    async def test_payload_contents(self):
        """BEFORE_CONNECTOR_JOB receives connector name, workspace, job_id, events."""
        captured = []
        hooks = HookDispatcher()

        @hooks.on(HookEvent.BEFORE_CONNECTOR_JOB)
        def spy(event, payload):
            captured.append(payload)
            return None

        mgr, _, mock_executor = _make_manager(hooks=hooks)
        connector = FakeConnector()
        job = _make_job()
        mock_executor.run = AsyncMock(return_value=job)

        await _run_job(mgr, job, connector, workspace="my-ws")

        assert len(captured) == 1
        p = captured[0]
        assert p["hook_event_name"] == "before_connector_job"
        assert p["connector"] == "test-connector"
        assert p["workspace"] == "my-ws"
        assert p["job_id"] == "job-001"
        assert len(p["events"]) == 1
        assert p["events"][0]["key"] == "issue-1"

    @pytest.mark.asyncio
    async def test_payload_flattens_event_metadata(self):
        """BEFORE payload includes first event's metadata at top level."""
        captured = []
        hooks = HookDispatcher()

        @hooks.on(HookEvent.BEFORE_CONNECTOR_JOB)
        def spy(event, payload):
            captured.append(payload)
            return None

        mgr, _, mock_executor = _make_manager(hooks=hooks)
        events = [
            ConnectorEvent(
                content="fix bug",
                key="issue-42",
                updated_at="2025-01-01T00:00:00Z",
                metadata={"issue_number": "42", "repository": "owner/repo"},
            ),
        ]
        connector = FakeConnector(events=events)
        job = _make_job()
        mock_executor.run = AsyncMock(return_value=job)

        await _run_job(mgr, job, connector, workspace="ws")

        assert len(captured) == 1
        p = captured[0]
        assert p["hook_event_name"] == "before_connector_job"
        assert p["issue_number"] == "42"
        assert p["repository"] == "owner/repo"
        # Core fields are NOT overwritten by metadata
        assert p["connector"] == "test-connector"
        assert p["workspace"] == "ws"

    @pytest.mark.asyncio
    async def test_payload_metadata_does_not_overwrite_core_fields(self):
        """Metadata keys that collide with core payload fields are skipped."""
        captured = []
        hooks = HookDispatcher()

        @hooks.on(HookEvent.BEFORE_CONNECTOR_JOB)
        def spy(event, payload):
            captured.append(payload)
            return None

        mgr, _, mock_executor = _make_manager(hooks=hooks)
        events = [
            ConnectorEvent(
                content="test",
                key="issue-1",
                updated_at="2025-01-01T00:00:00Z",
                metadata={"connector": "should-not-override", "issue_number": "7"},
            ),
        ]
        connector = FakeConnector(events=events)
        job = _make_job()
        mock_executor.run = AsyncMock(return_value=job)

        await _run_job(mgr, job, connector)

        p = captured[0]
        assert p["hook_event_name"] == "before_connector_job"
        # Core field preserved
        assert p["connector"] == "test-connector"
        # Non-colliding metadata field present
        assert p["issue_number"] == "7"


# ── Test: AFTER hook fires in finally block ──────────────────────────


class TestAfterConnectorJobHook:
    @pytest.mark.asyncio
    async def test_after_fires_on_success(self):
        """AFTER_CONNECTOR_JOB fires after successful job completion."""
        captured = []
        hooks = HookDispatcher()

        @hooks.on(HookEvent.AFTER_CONNECTOR_JOB)
        def spy(event, payload):
            captured.append(payload)

        mgr, _, mock_executor = _make_manager(hooks=hooks)
        connector = FakeConnector()
        job = _make_job()
        job.status = JobStatus.COMPLETED
        mock_executor.run = AsyncMock(return_value=job)

        await _run_job(mgr, job, connector, workspace="ws")

        assert len(captured) == 1
        assert captured[0]["hook_event_name"] == "after_connector_job"
        assert captured[0]["status"] == "completed"
        assert captured[0]["connector"] == "test-connector"

    @pytest.mark.asyncio
    async def test_after_payload_flattens_event_metadata(self):
        """AFTER payload also includes first event's metadata at top level."""
        captured = []
        hooks = HookDispatcher()

        @hooks.on(HookEvent.AFTER_CONNECTOR_JOB)
        def spy(event, payload):
            captured.append(payload)

        mgr, _, mock_executor = _make_manager(hooks=hooks)
        events = [
            ConnectorEvent(
                content="fix bug",
                key="issue-42",
                updated_at="2025-01-01T00:00:00Z",
                metadata={"issue_number": "42", "repository": "owner/repo"},
            ),
        ]
        connector = FakeConnector(events=events)
        job = _make_job()
        job.status = JobStatus.COMPLETED
        mock_executor.run = AsyncMock(return_value=job)

        await _run_job(mgr, job, connector)

        assert len(captured) == 1
        p = captured[0]
        assert p["hook_event_name"] == "after_connector_job"
        assert p["issue_number"] == "42"
        assert p["repository"] == "owner/repo"
        assert p["connector"] == "test-connector"

    @pytest.mark.asyncio
    async def test_after_payload_uses_rerouted_workspace(self):
        """AFTER hook should observe the final workspace after BEFORE rewrites it."""
        captured = []
        hooks = HookDispatcher()

        @hooks.on(HookEvent.BEFORE_CONNECTOR_JOB)
        def reroute(event, payload):
            return {"workspace": "rerouted"}

        @hooks.on(HookEvent.AFTER_CONNECTOR_JOB)
        def spy(event, payload):
            captured.append(payload)

        mgr, _, mock_executor = _make_manager(hooks=hooks)
        connector = FakeConnector()
        job = _make_job()
        job.status = JobStatus.COMPLETED
        mock_executor.run = AsyncMock(return_value=job)

        await _run_job(mgr, job, connector, workspace="original")

        assert len(captured) == 1
        assert captured[0]["workspace"] == "rerouted"

    @pytest.mark.asyncio
    async def test_after_fires_on_failure(self):
        """AFTER_CONNECTOR_JOB fires even when job fails (teardown semantics)."""
        captured = []
        hooks = HookDispatcher()

        @hooks.on(HookEvent.AFTER_CONNECTOR_JOB)
        def spy(event, payload):
            captured.append(payload)

        mgr, _, mock_executor = _make_manager(hooks=hooks)
        connector = FakeConnector()
        job = _make_job()
        mock_executor.run = AsyncMock(side_effect=RuntimeError("LLM crashed"))

        await _run_job(mgr, job, connector, workspace="ws")

        assert len(captured) == 1
        assert captured[0]["hook_event_name"] == "after_connector_job"
        assert captured[0]["status"] == "failed"
        assert "LLM crashed" in captured[0]["error"]

    @pytest.mark.asyncio
    async def test_after_fires_on_block(self):
        """AFTER_CONNECTOR_JOB fires even when BEFORE hook blocks the job."""
        after_captured = []
        hooks = HookDispatcher()

        @hooks.on(HookEvent.BEFORE_CONNECTOR_JOB)
        def blocker(event, payload):
            return HookResult(action=HookAction.BLOCK, reason="nope")

        @hooks.on(HookEvent.AFTER_CONNECTOR_JOB)
        def spy(event, payload):
            after_captured.append(payload)

        mgr, _, _ = _make_manager(hooks=hooks)
        connector = FakeConnector()
        job = _make_job()

        await _run_job(mgr, job, connector)

        assert len(after_captured) == 1
        assert after_captured[0]["hook_event_name"] == "after_connector_job"
        assert after_captured[0]["status"] == "cancelled"

    @pytest.mark.asyncio
    async def test_after_hook_error_does_not_propagate(self):
        """Errors in AFTER_CONNECTOR_JOB hooks are logged, not propagated."""
        hooks = HookDispatcher()

        @hooks.on(HookEvent.AFTER_CONNECTOR_JOB)
        def broken(event, payload):
            raise RuntimeError("hook exploded")

        mgr, _, mock_executor = _make_manager(hooks=hooks)
        connector = FakeConnector()
        job = _make_job()
        mock_executor.run = AsyncMock(return_value=job)

        # Should not raise
        await _run_job(mgr, job, connector)


# ── Test: No hooks (default behavior) ───────────────────────────────


class TestNoHooksDefault:
    @pytest.mark.asyncio
    async def test_no_hooks_runs_normally(self):
        """When hooks=None, job runs as before with no hook dispatch."""
        mgr, _, mock_executor = _make_manager(hooks=None)
        connector = FakeConnector()
        job = _make_job()
        mock_executor.run = AsyncMock(return_value=job)

        await _run_job(mgr, job, connector, workspace="ws")

        mock_executor.run.assert_called_once()

    @pytest.mark.asyncio
    async def test_no_hooks_no_events_skips(self):
        """When hooks=None and no new events, job completes without error."""
        mgr, mock_store, mock_executor = _make_manager(hooks=None)
        mock_store.filter_new_events.side_effect = lambda name, events: []

        connector = FakeConnector()
        job = _make_job()

        await _run_job(mgr, job, connector)

        assert job.status == JobStatus.COMPLETED
        mock_executor.run.assert_not_called()


# ── Test: AFTER_CONNECTOR_JOB is read-only (parallel dispatch) ───────


class TestAfterIsReadOnly:
    @pytest.mark.asyncio
    async def test_after_block_ignored(self):
        """AFTER_CONNECTOR_JOB is read-only: BLOCK from hook is ignored."""
        hooks = HookDispatcher()

        @hooks.on(HookEvent.AFTER_CONNECTOR_JOB)
        def attempted_blocker(event, payload):
            return HookResult(action=HookAction.BLOCK, reason="too late")

        mgr, _, mock_executor = _make_manager(hooks=hooks)
        connector = FakeConnector()
        job = _make_job()
        mock_executor.run = AsyncMock(return_value=job)

        # Should complete normally — block is ignored for read-only events
        await _run_job(mgr, job, connector)
