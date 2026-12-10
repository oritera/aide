"""Tests for the handle-based subagent tool contract."""

from __future__ import annotations

import importlib.util
import sys
from unittest.mock import AsyncMock, MagicMock

import pytest

from intent_claw.context import _current_request
from intent_claw.models.runtime import RequestContext
from intent_claw.models.subagent import SubagentHandle, SubagentNotify, SubagentSnapshot
from intent_claw.tools import _current_task_scheduler
from tests._paths import REPO_ROOT

# resources/tools/agent/agent.py is loaded dynamically via MTP, not as a regular
# Python package. Import it by file path so the test can exercise the
# functions directly.
_AGENT_TOOL_PATH = REPO_ROOT / "resources" / "tools" / "agent" / "agent.py"
_spec = importlib.util.spec_from_file_location("resources_tools_agent", _AGENT_TOOL_PATH)
_mod = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = _mod
_spec.loader.exec_module(_mod)

subagent = _mod.subagent


@pytest.fixture
def mock_scheduler():
    """Set up a mock scheduler via ContextVar."""
    scheduler = MagicMock()
    scheduler.spawn = AsyncMock()
    scheduler.wait_for_snapshot = AsyncMock()
    token = _current_task_scheduler.set(scheduler)
    yield scheduler
    _current_task_scheduler.reset(token)


_DEFAULT_SESSION_ID = "abc12345def67890abc12345def67890"


class TestSubagentTool:
    @pytest.mark.asyncio
    async def test_subagent_returns_handle(self, mock_scheduler):
        mock_scheduler.spawn.return_value = _DEFAULT_SESSION_ID
        mock_scheduler.snapshot.return_value = SubagentSnapshot(
            session_id=_DEFAULT_SESSION_ID,
            parent_session_id="parent-1",
            status="running",
            description="test task",
        )

        result = await subagent("do something", description="test task")

        assert isinstance(result, SubagentHandle)
        assert result.session_id == _DEFAULT_SESSION_ID
        assert result.parent_session_id == "parent-1"
        assert result.status == "spawned"
        assert result.description == "test task"
        assert result.notify == "completion"

        spec = mock_scheduler.spawn.await_args.kwargs["spec"]
        assert spec.prompt == "do something"
        assert spec.description == "test task"
        assert spec.role == ""
        assert spec.task_id == ""
        assert spec.notify == SubagentNotify.COMPLETION

    @pytest.mark.asyncio
    async def test_subagent_passes_task_selection_timeout_and_notify(self, mock_scheduler):
        mock_scheduler.spawn.return_value = _DEFAULT_SESSION_ID
        mock_scheduler.snapshot.return_value = SubagentSnapshot(
            session_id=_DEFAULT_SESSION_ID,
            status="running",
        )

        result = await subagent(
            "do something",
            role="reviewer",
            task_id="task-123",
            timeout=30.0,
            notify="never",
        )

        assert result.session_id == _DEFAULT_SESSION_ID
        assert result.notify == "never"
        spec = mock_scheduler.spawn.await_args.kwargs["spec"]
        assert spec.role == "reviewer"
        assert spec.task_id == "task-123"
        assert spec.timeout == 30.0
        assert spec.notify == SubagentNotify.NEVER

    @pytest.mark.asyncio
    async def test_subagent_no_scheduler_raises(self):
        token = _current_task_scheduler.set(None)
        try:
            with pytest.raises(RuntimeError, match="No task scheduler available"):
                await subagent("do something")
        finally:
            _current_task_scheduler.reset(token)


class TestSubagentHandle:
    @pytest.mark.asyncio
    async def test_wait_returns_snapshot(self, mock_scheduler):
        mock_scheduler.wait_for_snapshot.return_value = SubagentSnapshot(
            session_id="sess-123",
            status="completed",
            result="done",
        )
        handle = SubagentHandle(session_id="sess-123")

        result = await handle.wait(timeout=5.0)

        assert result.status == "completed"
        assert result.result == "done"
        mock_scheduler.wait_for_snapshot.assert_awaited_once_with("sess-123", timeout=5.0)

    @pytest.mark.asyncio
    async def test_await_handle_delegates_to_wait(self, mock_scheduler):
        mock_scheduler.wait_for_snapshot.return_value = SubagentSnapshot(
            session_id="sess-123",
            status="completed",
            result="done",
        )
        handle = SubagentHandle(session_id="sess-123")

        result = await handle

        assert result.status == "completed"
        assert result.result == "done"

    @pytest.mark.asyncio
    async def test_refresh_returns_snapshot(self, mock_scheduler):
        mock_scheduler.snapshot.return_value = SubagentSnapshot(
            session_id="sess-123",
            status="running",
            description="research",
        )
        handle = SubagentHandle(session_id="sess-123")

        result = await handle.refresh()

        assert result.status == "running"
        assert result.description == "research"
        mock_scheduler.snapshot.assert_called_once_with("sess-123")

    def test_cancel_returns_snapshot(self, mock_scheduler):
        mock_scheduler.snapshot.return_value = SubagentSnapshot(
            session_id="sess-123",
            status="cancelled",
            error="cancelled",
        )
        handle = SubagentHandle(session_id="sess-123")

        result = handle.cancel()

        assert result.status == "cancelled"
        mock_scheduler.cancel.assert_called_once_with("sess-123")
        mock_scheduler.snapshot.assert_called_once_with("sess-123")

    @pytest.mark.asyncio
    async def test_subagent_blocked_on_notification_turn(self, mock_scheduler):
        """subagent() rejects calls when allow_delegation is False (scheduler guard)."""
        mock_scheduler.spawn.side_effect = RuntimeError("Delegation is not allowed")
        token = _current_request.set(RequestContext(
            channel="cli",
            session_id="parent-1",
            metadata={},
            allow_delegation=False,
        ))
        try:
            with pytest.raises(RuntimeError, match="Delegation is not allowed"):
                await subagent("do something")
        finally:
            _current_request.reset(token)
