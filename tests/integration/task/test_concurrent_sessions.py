"""Test concurrent execution of different sessions."""
import asyncio
import time
from unittest.mock import AsyncMock, Mock, patch

import pytest

from intent_claw.models.execution import ExecutionRequest
from intent_claw.models.task import TaskRecord
from intent_claw.scheduler import SessionScheduler


def _make_task(task_id: str, name: str) -> TaskRecord:
    return TaskRecord(
        id=task_id,
        name=name,
        workspace="test-ws",
        task_md="Test task",
        session_mode="new",
        enabled=True,
        created_at="",
        updated_at="",
    )


@pytest.mark.asyncio
async def test_different_sessions_execute_concurrently():
    """Verify that requests with different session_ids can execute concurrently."""

    # Mock dependencies
    mock_agent_loop = Mock()
    mock_workspace_manager = Mock()

    # Create a slow async handler that takes 0.5 seconds
    async def slow_handler(request):
        await asyncio.sleep(0.5)
        return f"Done: {request.session_id}"

    mock_agent_loop.handle = AsyncMock(side_effect=slow_handler)
    mock_agent_loop.workspace = "test-ws"

    # Create executor
    executor = SessionScheduler(
        name="test-ws",
        agent_loop=mock_agent_loop,
        workspace_manager=mock_workspace_manager,
    )

    # Mock _resolve_tasks to return the request with a dummy task
    dummy_task = _make_task("task1", "test-task")

    def mock_resolve_tasks(request):
        return [(request, dummy_task)]

    executor._resolve_tasks = mock_resolve_tasks

    # Create two requests with different session_ids
    request1 = ExecutionRequest(
        source="test",
        ingress_kind="channel",
        channel="test",
        session_id="session-1",
        content="Request 1",
    )

    request2 = ExecutionRequest(
        source="test",
        ingress_kind="channel",
        channel="test",
        session_id="session-2",
        content="Request 2",
    )

    # Execute both concurrently
    start_time = time.time()

    results = await asyncio.gather(
        executor.submit(request1, wait=True),
        executor.submit(request2, wait=True),
        return_exceptions=True,
    )

    elapsed = time.time() - start_time

    # Verify both completed
    assert len(results) == 2

    # Verify concurrency: should take ~0.5s (concurrent), not ~1.0s (serial)
    assert elapsed < 0.8, f"Expected concurrent execution (~0.5s), but took {elapsed:.2f}s"
    assert elapsed >= 0.5, f"Execution too fast ({elapsed:.2f}s), likely mocked incorrectly"

    print(f"[OK] Concurrent execution verified: {elapsed:.2f}s for 2 sessions")


@pytest.mark.asyncio
async def test_same_session_executes_serially():
    """Verify that requests with the same session_id execute serially."""

    # Mock dependencies
    mock_agent_loop = Mock()
    mock_workspace_manager = Mock()

    # Create a slow async handler
    async def slow_handler(request):
        await asyncio.sleep(0.5)
        return f"Done: {request.content}"

    mock_agent_loop.handle = AsyncMock(side_effect=slow_handler)
    mock_agent_loop.workspace = "test-ws"

    # Create executor
    executor = SessionScheduler(
        name="test-ws",
        agent_loop=mock_agent_loop,
        workspace_manager=mock_workspace_manager,
    )

    # Mock _resolve_tasks
    dummy_task = _make_task("task1", "test-task")

    def mock_resolve_tasks(request):
        return [(request, dummy_task)]

    executor._resolve_tasks = mock_resolve_tasks

    # Create two requests with the SAME session_id
    request1 = ExecutionRequest(
        source="test",
        ingress_kind="channel",
        channel="test",
        session_id="same-session",
        content="Request 1",
    )

    request2 = ExecutionRequest(
        source="test",
        ingress_kind="channel",
        channel="test",
        session_id="same-session",
        content="Request 2",
    )

    # Execute both concurrently (but they should serialize due to lock)
    start_time = time.time()

    results = await asyncio.gather(
        executor.submit(request1, wait=True),
        executor.submit(request2, wait=True),
        return_exceptions=True,
    )

    elapsed = time.time() - start_time

    # Verify both completed
    assert len(results) == 2

    # Verify serialization: should take ~1.0s (serial), not ~0.5s (concurrent)
    assert elapsed >= 0.9, f"Expected serial execution (~1.0s), but took {elapsed:.2f}s"

    print(f"[OK] Serial execution verified: {elapsed:.2f}s for same session")
