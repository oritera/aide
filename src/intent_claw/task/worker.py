"""Workspace-scoped in-memory task pool."""

from __future__ import annotations

import asyncio
import heapq
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING
from uuid import uuid4

from intent_claw.models.task import PoolLifecycleState
from intent_claw.models.session import SessionStatus

if TYPE_CHECKING:
    from intent_claw.ingress.gateway import ExecutionGateway
    from intent_claw.models.task import TaskRecord
    from intent_claw.workspace.manager import WorkspaceManager

log = logging.getLogger(__name__)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class WorkItem:
    """A single task submission tracked by the worker pool."""

    id: str
    task_id: str
    task_name: str
    workspace: str
    source_data: str = ""
    trigger: str = "manual"
    priority: int = 0
    status: SessionStatus = SessionStatus.PENDING
    session_id: str | None = None
    error: str | None = None
    submitted_at: str = ""
    started_at: str | None = None
    completed_at: str | None = None
    submit_seq: int = 0


@dataclass
class PoolStats:
    """Snapshot of worker pool state."""

    state: PoolLifecycleState
    max_concurrent: int
    active: int
    pending: int
    suspended: int
    completed: int
    failed: int
    cancelled: int

    @property
    def available(self) -> int:
        return self.max_concurrent - self.active

    @property
    def total_submitted(self) -> int:
        return (
            self.active
            + self.pending
            + self.suspended
            + self.completed
            + self.failed
            + self.cancelled
        )


class WorkerPool:
    """Workspace-bound worker pool with strict priority/FIFO dispatch."""

    def __init__(
        self,
        workspace: str,
        gateway: ExecutionGateway,
        *,
        workspace_manager: WorkspaceManager | None = None,
        max_concurrent: int = 5,
        poll_interval: float = 1.0,
        session_wait_timeout: float | None = 1800.0,
    ) -> None:
        self._workspace = workspace
        self._gateway = gateway
        self._workspace_manager = (
            workspace_manager
            if workspace_manager is not None
            else gateway.workspace_manager
        )
        self._max_concurrent = max(1, int(max_concurrent))
        self._poll_interval = poll_interval
        self._session_wait_timeout = session_wait_timeout

        self._state = PoolLifecycleState.RUNNING
        self._wake_event = asyncio.Event()
        self._stopped_event = asyncio.Event()
        self._pending_heap: list[tuple[int, int, str]] = []
        self._items: dict[str, WorkItem] = {}
        self._active_tasks: dict[str, asyncio.Task] = {}
        self._submit_seq = 0
        self._runner_started = False

        self._completed_count = 0
        self._failed_count = 0
        self._cancelled_count = 0

    @property
    def state(self) -> PoolLifecycleState:
        return self._state

    @staticmethod
    def _normalize_source_data(source_data: str) -> str:
        return source_data.strip()

    def resolve_target_session_id(
        self,
        task: TaskRecord,
        *,
        ingress_session_id: str = "",
    ) -> str:
        from intent_claw.session.identity import resolve_task_session_id

        return resolve_task_session_id(task, ingress_session_id=ingress_session_id)

    def find_reusable_item(
        self,
        task_id: str,
        *,
        source_data: str = "",
    ) -> WorkItem | None:
        """Return an active/pending item for the same task and normalized input."""
        normalized = self._normalize_source_data(source_data)
        for item in self._items.values():
            if item.task_id != task_id:
                continue
            if item.status not in {
                SessionStatus.PENDING,
                SessionStatus.ACTIVE,
                SessionStatus.SUSPENDED,
            }:
                continue
            if self._normalize_source_data(item.source_data) != normalized:
                continue
            return item
        return None

    def _find_session_conflict(self, session_id: str) -> WorkItem | None:
        target = session_id.strip()
        if not target:
            return None
        for item in self._items.values():
            if item.status not in {
                SessionStatus.PENDING,
                SessionStatus.ACTIVE,
                SessionStatus.SUSPENDED,
            }:
                continue
            if (item.session_id or "").strip() == target:
                return item
        return None

    def submit(
        self,
        task_id: str,
        task_name: str = "",
        *,
        source_data: str = "",
        trigger: str = "manual",
        priority: int = 0,
        resolved_session_id: str = "",
    ) -> str:
        """Submit a task for execution and return the work item ID."""
        if self._state != PoolLifecycleState.RUNNING:
            raise RuntimeError(
                f"Worker pool for workspace '{self._workspace}' is {self._state}"
            )

        existing = self.find_reusable_item(task_id, source_data=source_data)
        if existing is not None:
            log.info(
                "Reusing %s for duplicate submission: task=%s status=%s",
                existing.id,
                existing.task_name,
                existing.status,
            )
            return existing.id

        conflict = self._find_session_conflict(resolved_session_id)
        if conflict is not None:
            raise RuntimeError(
                "Session conflict: "
                f"session '{resolved_session_id}' is already owned by "
                f"item {conflict.id} ({conflict.task_name})"
            )

        item_id = uuid4().hex[:12]
        self._submit_seq += 1
        item = WorkItem(
            id=item_id,
            task_id=task_id,
            task_name=task_name or task_id,
            workspace=self._workspace,
            source_data=source_data,
            trigger=trigger,
            priority=priority,
            session_id=resolved_session_id or None,
            submitted_at=_utc_now(),
            submit_seq=self._submit_seq,
        )
        self._items[item_id] = item
        heapq.heappush(self._pending_heap, (-priority, item.submit_seq, item_id))
        self._wake_event.set()
        log.info(
            "Submitted %s: task=%s priority=%d session=%s",
            item_id,
            item.task_name,
            priority,
            item.session_id or "",
        )
        return item_id

    def get_stats(self) -> PoolStats:
        self._reconcile_items_from_sessions()
        active = sum(
            1 for item in self._items.values() if item.status == SessionStatus.ACTIVE
        )
        pending = sum(
            1 for item in self._items.values() if item.status == SessionStatus.PENDING
        )
        suspended = sum(
            1 for item in self._items.values() if item.status == SessionStatus.SUSPENDED
        )
        return PoolStats(
            state=self._state,
            max_concurrent=self._max_concurrent,
            active=active,
            pending=pending,
            suspended=suspended,
            completed=self._completed_count,
            failed=self._failed_count,
            cancelled=self._cancelled_count,
        )

    def list_items(
        self,
        status: SessionStatus | str | None = None,
        limit: int = 50,
    ) -> list[WorkItem]:
        """Return work items, optionally filtered by status."""
        self._reconcile_items_from_sessions()
        resolved_status: SessionStatus | None = None
        if isinstance(status, SessionStatus):
            resolved_status = status
        elif isinstance(status, str) and status.strip():
            try:
                resolved_status = SessionStatus(status.strip().lower())
            except ValueError:
                return []

        items = list(self._items.values())
        if resolved_status is not None:
            items = [item for item in items if item.status == resolved_status]

        order = {
            SessionStatus.ACTIVE: 0,
            SessionStatus.PENDING: 1,
            SessionStatus.SUSPENDED: 2,
            SessionStatus.COMPLETED: 3,
            SessionStatus.FAILED: 4,
            SessionStatus.CANCELLED: 5,
        }

        def _sort_key(item: WorkItem) -> tuple[object, ...]:
            if item.status == SessionStatus.PENDING:
                return (order[item.status], -item.priority, item.submit_seq)
            if item.status == SessionStatus.ACTIVE:
                return (order[item.status], item.started_at or "", item.submit_seq)
            return (order.get(item.status, 9), item.completed_at or "", item.submit_seq)

        items.sort(key=_sort_key)
        return items[:limit]

    def get_item(self, item_id: str) -> WorkItem | None:
        """Get a work item by exact or unique prefix match."""
        self._reconcile_items_from_sessions()
        if item_id in self._items:
            return self._items[item_id]
        matches = [item for key, item in self._items.items() if key.startswith(item_id)]
        if len(matches) == 1:
            return matches[0]
        return None

    def cancel(self, item_id: str) -> bool:
        """Cancel a pending or running work item."""
        item = self.get_item(item_id)
        if item is None:
            return False
        if item.status == SessionStatus.PENDING:
            self._finalize_cancelled_item(item)
            self._wake_event.set()
            log.info("Cancelled pending %s: task=%s", item.id, item.task_name)
            self._maybe_finish_shutdown()
            return True
        if item.status == SessionStatus.ACTIVE:
            task = self._active_tasks.get(item.id)
            if task is not None:
                item.status = SessionStatus.CANCELLED
                task.cancel()
                log.info("Cancelled running %s: task=%s", item.id, item.task_name)
                return True
        return False

    async def start(self) -> None:
        """Run the dispatch loop until the pool reaches a terminal state."""
        if self._runner_started:
            raise RuntimeError("WorkerPool.start() can only be called once")
        self._runner_started = True
        self._wake_event.set()
        log.info(
            "WorkerPool started: workspace=%s max_concurrent=%d",
            self._workspace,
            self._max_concurrent,
        )
        try:
            while True:
                self._maybe_finish_shutdown()
                if self._state == PoolLifecycleState.STOPPED:
                    return

                dispatched = self._dispatch_available_items()
                self._maybe_finish_shutdown()
                if self._state == PoolLifecycleState.STOPPED:
                    return
                if dispatched:
                    continue

                await self._wake_event.wait()
                self._wake_event.clear()
        finally:
            if self._state != PoolLifecycleState.STOPPED:
                self._transition_state(PoolLifecycleState.STOPPED)
            log.info("WorkerPool stopped: workspace=%s", self._workspace)

    async def drain_and_stop(self, timeout: float | None = 30.0) -> None:
        """Stop accepting new work and drain pending/running items."""
        if self._state == PoolLifecycleState.STOPPED:
            return
        if self._state == PoolLifecycleState.RUNNING:
            self._transition_state(PoolLifecycleState.DRAINING)
        self._maybe_finish_shutdown()
        await self._wait_for_stop(timeout)

    async def abort_and_stop(self, timeout: float | None = 30.0) -> None:
        """Cancel queued/running work and stop the pool."""
        if self._state == PoolLifecycleState.STOPPED:
            return
        self._transition_state(PoolLifecycleState.ABORTING)

        for item in self._items.values():
            if item.status == SessionStatus.PENDING:
                self._finalize_cancelled_item(item)

        for task in list(self._active_tasks.values()):
            task.cancel()

        self._maybe_finish_shutdown()
        await self._wait_for_stop(timeout)

    async def stop(self, timeout: float = 30.0) -> None:
        """Convenience wrapper that performs a graceful drain."""
        await self.drain_and_stop(timeout=timeout)

    async def _wait_for_stop(self, timeout: float | None) -> None:
        if timeout is None:
            await self._stopped_event.wait()
            return
        await asyncio.wait_for(self._stopped_event.wait(), timeout=timeout)

    def _transition_state(self, state: PoolLifecycleState) -> None:
        if self._state == state:
            return
        log.info(
            "WorkerPool state change: workspace=%s %s -> %s",
            self._workspace,
            self._state,
            state,
        )
        self._state = state
        self._wake_event.set()
        if state == PoolLifecycleState.STOPPED:
            self._stopped_event.set()

    def _has_pending_items(self) -> bool:
        return any(
            item.status == SessionStatus.PENDING
            for item in self._items.values()
        )

    def _pop_next_pending(self) -> WorkItem | None:
        while self._pending_heap:
            _, _, item_id = heapq.heappop(self._pending_heap)
            item = self._items.get(item_id)
            if item is None:
                continue
            if item.status != SessionStatus.PENDING:
                continue
            return item
        return None

    def _dispatch_available_items(self) -> bool:
        if self._state not in {
            PoolLifecycleState.RUNNING,
            PoolLifecycleState.DRAINING,
        }:
            return False

        dispatched = False
        while len(self._active_tasks) < self._max_concurrent:
            item = self._pop_next_pending()
            if item is None:
                break
            task = asyncio.create_task(
                self._execute_item(item),
                name=f"worker:{item.id}",
            )
            self._active_tasks[item.id] = task
            task.add_done_callback(
                lambda done, item_id=item.id: self._on_task_done(item_id, done)
            )
            dispatched = True
        return dispatched

    def _maybe_finish_shutdown(self) -> None:
        if self._state == PoolLifecycleState.DRAINING:
            if not self._has_pending_items() and not self._active_tasks:
                self._transition_state(PoolLifecycleState.STOPPED)
        elif self._state == PoolLifecycleState.ABORTING:
            if not self._active_tasks:
                self._transition_state(PoolLifecycleState.STOPPED)

    def _terminal_session_state(
        self,
        session_id: str,
    ) -> tuple[SessionStatus | None, str | None]:
        session = self._workspace_manager.load_session(self._workspace, session_id)
        if session is not None and session.completed:
            return session.status, None

        row = self._workspace_manager.get_indexed_session(self._workspace, session_id)
        if row is None:
            return None, None

        status = (row.status or "").strip().lower()
        if status == SessionStatus.FAILED:
            return SessionStatus.FAILED, row.error or None
        if status == SessionStatus.SUSPENDED:
            return SessionStatus.SUSPENDED, None
        if status == SessionStatus.CANCELLED:
            return SessionStatus.CANCELLED, None
        return None, None

    def _reconcile_items_from_sessions(self) -> None:
        """Reflect externally resumed session outcomes back into pool items."""
        for item in self._items.values():
            if item.status != SessionStatus.SUSPENDED or not item.session_id:
                continue
            status, error = self._terminal_session_state(item.session_id)
            if status == SessionStatus.COMPLETED:
                self._complete_item(item)
            elif status == SessionStatus.FAILED:
                self._fail_item(item, error)
            elif status == SessionStatus.CANCELLED:
                self._finalize_cancelled_item(item)

    async def _wait_for_terminal_session(
        self,
        session_id: str,
        *,
        timeout: float | None,
    ) -> tuple[SessionStatus, str | None]:
        loop = asyncio.get_running_loop()
        deadline = None if timeout is None else loop.time() + timeout
        while True:
            status, error = self._terminal_session_state(session_id)
            if status is not None:
                return status, error
            if deadline is not None and loop.time() >= deadline:
                raise TimeoutError(
                    f"Timed out waiting for terminal session {session_id} "
                    f"after {timeout:.1f}s"
                )
            await asyncio.sleep(self._poll_interval)

    def _complete_item(self, item: WorkItem) -> None:
        item.status = SessionStatus.COMPLETED
        item.error = None
        item.completed_at = _utc_now()
        self._completed_count += 1
        log.info("Completed %s: task=%s", item.id, item.task_name)

    def _fail_item(
        self,
        item: WorkItem,
        error: str | None,
        *,
        exc_info: bool = False,
    ) -> None:
        item.status = SessionStatus.FAILED
        item.error = (error or "Task session failed")[:500]
        item.completed_at = _utc_now()
        self._failed_count += 1
        log.error(
            "Failed %s: task=%s error=%s",
            item.id,
            item.task_name,
            item.error,
            exc_info=exc_info,
        )

    def _suspend_item(self, item: WorkItem) -> None:
        item.status = SessionStatus.SUSPENDED
        item.error = None
        item.completed_at = None
        log.info("Suspended %s: task=%s", item.id, item.task_name)

    def _finalize_cancelled_item(self, item: WorkItem) -> None:
        item.status = SessionStatus.CANCELLED
        if not item.completed_at:
            item.completed_at = _utc_now()
            self._cancelled_count += 1

    async def _execute_item(self, item: WorkItem) -> None:
        """Execute a single work item via TaskManager."""
        from intent_claw.task.manager import TaskManager

        item.status = SessionStatus.ACTIVE
        item.started_at = _utc_now()
        log.info("Executing %s: task=%s", item.id, item.task_name)

        try:
            manager = TaskManager(
                gateway=self._gateway,
                workspace_name=self._workspace,
            )
            result = await manager.run(
                item.task_id,
                source_data=item.source_data,
                trigger=item.trigger,
                wait=True,
                resolved_session_id=item.session_id or "",
            )
            item.session_id = result.get("session_id") or item.session_id
            if not item.session_id:
                raise RuntimeError("TaskManager.run() did not return a session_id")

            terminal_status, terminal_error = await self._wait_for_terminal_session(
                item.session_id,
                timeout=self._session_wait_timeout,
            )
            if terminal_status == SessionStatus.COMPLETED:
                self._complete_item(item)
            elif terminal_status == SessionStatus.SUSPENDED:
                self._suspend_item(item)
            elif terminal_status == SessionStatus.CANCELLED:
                self._finalize_cancelled_item(item)
            else:
                self._fail_item(item, terminal_error)
        except asyncio.CancelledError:
            self._finalize_cancelled_item(item)
            log.info("Cancelled %s: task=%s", item.id, item.task_name)
            raise
        except Exception as exc:
            self._fail_item(item, str(exc), exc_info=True)

    def _on_task_done(self, item_id: str, task: asyncio.Task) -> None:
        self._active_tasks.pop(item_id, None)
        try:
            task.result()
        except asyncio.CancelledError:
            pass
        except Exception:
            log.error("Worker task crashed: workspace=%s item=%s", self._workspace, item_id, exc_info=True)
        self._wake_event.set()
        self._maybe_finish_shutdown()
