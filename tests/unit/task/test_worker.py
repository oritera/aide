from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from intent_claw.models.task import PoolLifecycleState
from intent_claw.models.session import SessionStatus
from intent_claw.task.worker import WorkerPool


async def _wait_for_status(
    pool: WorkerPool,
    item_id: str,
    expected: str,
    *,
    timeout: float = 1.0,
) -> None:
    async def _poll() -> None:
        while True:
            item = pool.get_item(item_id)
            if item is not None and item.status == expected:
                return
            await asyncio.sleep(0.01)

    await asyncio.wait_for(_poll(), timeout=timeout)


async def _wait_for_calls(
    calls: list[tuple[str, dict[str, object]]],
    count: int,
    *,
    timeout: float = 1.0,
) -> None:
    async def _poll() -> None:
        while len(calls) < count:
            await asyncio.sleep(0.01)

    await asyncio.wait_for(_poll(), timeout=timeout)


class _FakeWorkspaceManager:
    def __init__(self) -> None:
        self._completed: set[str] = set()
        self._rows: dict[str, SimpleNamespace] = {}

    def load_session(self, workspace: str, session_id: str):
        if session_id in self._completed:
            return SimpleNamespace(completed=True, status=SessionStatus.COMPLETED)
        return None

    def get_indexed_session(self, workspace: str, session_id: str):
        return self._rows.get(session_id)

    def mark_completed(self, session_id: str) -> None:
        self._completed.add(session_id)
        self._rows[session_id] = SimpleNamespace(status="completed", error=None)

    def mark_failed(self, session_id: str, error: str = "Task session failed") -> None:
        self._rows[session_id] = SimpleNamespace(status="failed", error=error)

    def mark_suspended(self, session_id: str) -> None:
        self._rows[session_id] = SimpleNamespace(status="suspended", error=None)


def _make_pool(
    workspace_manager: _FakeWorkspaceManager,
    *,
    max_concurrent: int = 1,
) -> WorkerPool:
    gateway = SimpleNamespace(workspace_manager=workspace_manager)
    return WorkerPool(
        workspace="ws",
        gateway=gateway,
        workspace_manager=workspace_manager,
        max_concurrent=max_concurrent,
        poll_interval=0.01,
    )


def _task_manager_class(
    calls: list[tuple[str, dict[str, object]]],
):
    class _FakeTaskManager:
        def __init__(self, *args, **kwargs) -> None:
            return None

        async def run(self, task_id: str, **kwargs) -> dict[str, str]:
            calls.append((task_id, kwargs))
            session_id = str(kwargs.get("resolved_session_id") or f"sess-{task_id}")
            return {
                "task_id": task_id,
                "task_name": task_id,
                "session_id": session_id,
            }

    return _FakeTaskManager


@pytest.mark.asyncio
async def test_worker_pool_waits_for_session_completion(monkeypatch) -> None:
    calls: list[tuple[str, dict[str, object]]] = []
    monkeypatch.setattr("intent_claw.task.manager.TaskManager", _task_manager_class(calls))

    workspace_manager = _FakeWorkspaceManager()
    pool = _make_pool(workspace_manager)
    loop_task = asyncio.create_task(pool.start(), name="worker-pool-test")

    item_id = pool.submit(
        "task-1",
        task_name="demo-task",
        resolved_session_id="sess-1",
    )
    await _wait_for_status(pool, item_id, "active")

    item = pool.get_item(item_id)
    assert item is not None
    assert item.session_id == "sess-1"
    assert calls[0][1]["resolved_session_id"] == "sess-1"

    workspace_manager.mark_completed("sess-1")

    await _wait_for_status(pool, item_id, "completed")
    assert pool.get_item(item_id).completed_at
    assert pool.get_stats().completed == 1

    await pool.drain_and_stop(timeout=1.0)
    await loop_task


@pytest.mark.asyncio
async def test_worker_pool_marks_failed_when_session_fails(monkeypatch) -> None:
    calls: list[tuple[str, dict[str, object]]] = []
    monkeypatch.setattr("intent_claw.task.manager.TaskManager", _task_manager_class(calls))

    workspace_manager = _FakeWorkspaceManager()
    pool = _make_pool(workspace_manager)
    loop_task = asyncio.create_task(pool.start(), name="worker-pool-failed-test")

    item_id = pool.submit(
        "task-2",
        task_name="demo-task",
        resolved_session_id="sess-failed",
    )
    await _wait_for_status(pool, item_id, "active")

    workspace_manager.mark_failed("sess-failed")

    await _wait_for_status(pool, item_id, "failed")
    item = pool.get_item(item_id)
    assert item is not None
    assert item.error == "Task session failed"
    assert pool.get_stats().failed == 1

    await pool.drain_and_stop(timeout=1.0)
    await loop_task


@pytest.mark.asyncio
async def test_worker_pool_marks_suspended_without_failure(monkeypatch) -> None:
    calls: list[tuple[str, dict[str, object]]] = []
    monkeypatch.setattr("intent_claw.task.manager.TaskManager", _task_manager_class(calls))

    workspace_manager = _FakeWorkspaceManager()
    pool = _make_pool(workspace_manager)
    loop_task = asyncio.create_task(pool.start(), name="worker-pool-suspended-test")

    item_id = pool.submit(
        "task-hitl",
        task_name="checkpoint-task",
        resolved_session_id="sess-hitl",
    )
    await _wait_for_status(pool, item_id, "active")

    workspace_manager.mark_suspended("sess-hitl")

    await _wait_for_status(pool, item_id, "suspended")
    item = pool.get_item(item_id)
    assert item is not None
    assert item.error is None
    assert pool.get_stats().suspended == 1
    assert pool.get_stats().failed == 0

    await pool.drain_and_stop(timeout=1.0)
    await loop_task


@pytest.mark.asyncio
async def test_worker_pool_reconciles_suspended_after_external_resume(monkeypatch) -> None:
    calls: list[tuple[str, dict[str, object]]] = []
    monkeypatch.setattr("intent_claw.task.manager.TaskManager", _task_manager_class(calls))

    workspace_manager = _FakeWorkspaceManager()
    pool = _make_pool(workspace_manager)
    loop_task = asyncio.create_task(pool.start(), name="worker-pool-resume-test")

    item_id = pool.submit(
        "task-hitl",
        task_name="checkpoint-task",
        resolved_session_id="sess-resume",
    )
    await _wait_for_status(pool, item_id, "active")

    workspace_manager.mark_suspended("sess-resume")
    await _wait_for_status(pool, item_id, "suspended")

    workspace_manager.mark_completed("sess-resume")

    item = pool.get_item(item_id)
    assert item is not None
    assert item.status == SessionStatus.COMPLETED
    assert item.completed_at
    assert pool.get_stats().completed == 1
    assert pool.get_stats().suspended == 0

    await pool.drain_and_stop(timeout=1.0)
    await loop_task


@pytest.mark.asyncio
async def test_worker_pool_uses_fifo_for_same_priority(monkeypatch) -> None:
    calls: list[tuple[str, dict[str, object]]] = []
    monkeypatch.setattr("intent_claw.task.manager.TaskManager", _task_manager_class(calls))

    workspace_manager = _FakeWorkspaceManager()
    pool = _make_pool(workspace_manager)
    loop_task = asyncio.create_task(pool.start(), name="worker-pool-fifo-test")

    item1 = pool.submit("task-1", resolved_session_id="sess-1")
    item2 = pool.submit("task-2", resolved_session_id="sess-2")
    item3 = pool.submit("task-3", resolved_session_id="sess-3")

    await _wait_for_status(pool, item1, "active")
    workspace_manager.mark_completed("sess-1")
    await _wait_for_status(pool, item1, "completed")

    await _wait_for_calls(calls, 2)
    await _wait_for_status(pool, item2, "active")
    workspace_manager.mark_completed("sess-2")
    await _wait_for_status(pool, item2, "completed")

    await _wait_for_calls(calls, 3)
    await _wait_for_status(pool, item3, "active")
    workspace_manager.mark_completed("sess-3")
    await _wait_for_status(pool, item3, "completed")

    assert [task_id for task_id, _ in calls] == ["task-1", "task-2", "task-3"]

    await pool.drain_and_stop(timeout=1.0)
    await loop_task


@pytest.mark.asyncio
async def test_worker_pool_prioritizes_higher_priority_without_prefetch(monkeypatch) -> None:
    calls: list[tuple[str, dict[str, object]]] = []
    monkeypatch.setattr("intent_claw.task.manager.TaskManager", _task_manager_class(calls))

    workspace_manager = _FakeWorkspaceManager()
    pool = _make_pool(workspace_manager)
    loop_task = asyncio.create_task(pool.start(), name="worker-pool-priority-test")

    low1 = pool.submit("low-1", priority=0, resolved_session_id="sess-low-1")
    low2 = pool.submit("low-2", priority=0, resolved_session_id="sess-low-2")

    await _wait_for_status(pool, low1, "active")
    high = pool.submit("high-1", priority=10, resolved_session_id="sess-high-1")

    workspace_manager.mark_completed("sess-low-1")
    await _wait_for_status(pool, low1, "completed")

    await _wait_for_calls(calls, 2)
    await _wait_for_status(pool, high, "active")
    workspace_manager.mark_completed("sess-high-1")
    await _wait_for_status(pool, high, "completed")

    await _wait_for_calls(calls, 3)
    await _wait_for_status(pool, low2, "active")
    workspace_manager.mark_completed("sess-low-2")
    await _wait_for_status(pool, low2, "completed")

    assert [task_id for task_id, _ in calls] == ["low-1", "high-1", "low-2"]

    await pool.drain_and_stop(timeout=1.0)
    await loop_task


@pytest.mark.asyncio
async def test_worker_pool_drain_rejects_new_submit_and_finishes_pending(monkeypatch) -> None:
    calls: list[tuple[str, dict[str, object]]] = []
    monkeypatch.setattr("intent_claw.task.manager.TaskManager", _task_manager_class(calls))

    workspace_manager = _FakeWorkspaceManager()
    pool = _make_pool(workspace_manager)
    loop_task = asyncio.create_task(pool.start(), name="worker-pool-drain-test")

    first = pool.submit("task-1", resolved_session_id="sess-1")
    second = pool.submit("task-2", resolved_session_id="sess-2")

    await _wait_for_status(pool, first, "active")

    drain_task = asyncio.create_task(pool.drain_and_stop(timeout=1.0))
    await asyncio.sleep(0.01)
    assert pool.state == PoolLifecycleState.DRAINING

    with pytest.raises(RuntimeError, match="draining"):
        pool.submit("task-3", resolved_session_id="sess-3")

    workspace_manager.mark_completed("sess-1")
    await _wait_for_status(pool, first, "completed")

    await _wait_for_calls(calls, 2)
    await _wait_for_status(pool, second, "active")
    workspace_manager.mark_completed("sess-2")
    await _wait_for_status(pool, second, "completed")

    await drain_task
    await loop_task

    assert pool.state == PoolLifecycleState.STOPPED
    assert [task_id for task_id, _ in calls] == ["task-1", "task-2"]


def test_worker_pool_rejects_session_conflicts() -> None:
    workspace_manager = _FakeWorkspaceManager()
    pool = _make_pool(workspace_manager)

    pool.submit("task-1", resolved_session_id="shared-session")

    with pytest.raises(RuntimeError, match="Session conflict"):
        pool.submit("task-2", resolved_session_id="shared-session")
