"""Task pool tools — submit tasks to the in-memory worker pool.

Provides task_pool_submit, task_pool_status, task_pool_list, task_pool_wait,
and task_pool_cancel for AI sessions to manage concurrent task execution
through the WorkerPool.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from mtp.core.docgen import namespace, tool, toolset
from intent_config.paths import AIDE_WORKSPACE_DIRNAME

from intent_claw.tools.context import (
    _current_workspace,
    _current_workspace_manager,
    _current_workspace_name,
)

if TYPE_CHECKING:
    from pathlib import Path
    from intent_claw.task.worker import WorkerPool
    from intent_claw.workspace.manager import WorkspaceManager

namespace("aide")
toolset("task_pool")


def _get_workspace_name() -> str:
    from pathlib import Path

    # Prefer explicit workspace name from context (always available, even in
    # codex MCP subprocess where WorkspaceManager is absent).
    name: str | None = _current_workspace_name.get()
    if name:
        return name

    ws_path: Path | None = _current_workspace.get()
    if ws_path is None:
        raise RuntimeError("No workspace context")
    wm: WorkspaceManager | None = _current_workspace_manager.get()
    if wm is not None:
        ws_resolved = Path(ws_path).resolve()
        for info in wm.list_workspaces():
            if info.project_root:
                proj_resolved = Path(info.project_root).resolve()
                if ws_resolved == proj_resolved or ws_resolved == proj_resolved / AIDE_WORKSPACE_DIRNAME:
                    return info.name
    return ws_path.name


def _get_pool() -> WorkerPool:
    wm: WorkspaceManager | None = _current_workspace_manager.get()
    if wm is None:
        raise RuntimeError("No workspace manager available")
    ws_name = _get_workspace_name()
    pool = wm.get_worker_pool(ws_name)
    if pool is None:
        raise RuntimeError(
            f"Worker pool is not available for workspace '{ws_name}'. "
            "The workspace runtime is not started."
        )
    return pool


@tool()
def task_pool_submit(
    source_data: str,
    *,
    task_name: str = "",
    priority: int = 0,
) -> str:
    """Submit a task to the worker pool for concurrent execution.

    The task is queued and picked up by the next available worker slot.
    Use task_pool_status() to monitor progress.

    When task_name is omitted, the workspace default task is used — this
    lets you dispatch arbitrary prompts as concurrent work items.

    Args:
        source_data: Input prompt / data for the task.
        task_name: Task name. Empty = use workspace default task.
        priority: Execution priority (higher = sooner). Default 0.
    """
    from intent_claw.session.identity import DEFAULT_TASK_NAME
    from intent_claw.task.store import TaskStore

    ws_name = _get_workspace_name()
    store = TaskStore()

    if task_name:
        task = store.get_by_name(ws_name, task_name)
        if task is None:
            return f"Error: Task '{task_name}' not found in workspace '{ws_name}'"
    else:
        task = store.get_by_name(ws_name, DEFAULT_TASK_NAME)
        if task is None:
            return f"Error: No {DEFAULT_TASK_NAME} task in workspace '{ws_name}'"

    pool = _get_pool()
    existing = pool.find_reusable_item(task.id, source_data=source_data)
    resolved_session_id = pool.resolve_target_session_id(task)
    try:
        item_id = pool.submit(
            task_id=task.id,
            task_name=task.name,
            source_data=source_data,
            trigger="manual",
            priority=priority,
            resolved_session_id=resolved_session_id,
        )
    except RuntimeError as exc:
        return f"Error: {exc}"
    label = source_data[:40] + ("..." if len(source_data) > 40 else "")
    if existing is not None:
        return (
            f"Reused existing: {item_id} "
            f"(task={task.name}, status={existing.status}) [{label}]"
        )
    return f"Submitted: {item_id} (task={task.name}, priority={priority}) [{label}]"


@tool()
def task_pool_status() -> str:
    """Show worker pool statistics and active/recent items summary."""
    pool = _get_pool()
    stats = pool.get_stats()
    lines = [
        "Worker Pool Status:",
        f"  State:          {stats.state}",
        f"  Max Concurrent: {stats.max_concurrent}",
        f"  Active:         {stats.active}",
        f"  Pending:        {stats.pending}",
        f"  Suspended:      {stats.suspended}",
        f"  Completed:      {stats.completed}",
        f"  Failed:         {stats.failed}",
        f"  Available:      {stats.available}",
    ]
    # Append active items for quick visibility
    active = pool.list_items(status="active", limit=10)
    if active:
        lines.append("")
        lines.append("Active:")
        for item in active:
            label = item.source_data[:50] if item.source_data else item.task_name
            lines.append(f"  - {item.id[:8]}: {label}")
    return "\n".join(lines)


@tool()
def task_pool_list(status: str = "", limit: int = 20) -> str:
    """List work items in the pool.

    Args:
        status: Filter by status (pending/active/suspended/completed/failed). Empty = all.
        limit: Max items to return. Default 20.
    """
    pool = _get_pool()
    items = pool.list_items(status=status or None, limit=limit)
    if not items:
        return f"(no {'items' if not status else status + ' items'})"

    lines = []
    for item in items:
        parts = [
            f"- {item.id}: {item.task_name}",
            f"[{item.status}]",
        ]
        if item.priority:
            parts.append(f"pri={item.priority}")
        if item.session_id:
            parts.append(f"session={item.session_id}")
        if item.error:
            parts.append(f"error={item.error[:80]}")
        lines.append(" ".join(parts))
    return "\n".join(lines)


@tool()
def task_pool_wait(
    task_names: str = "",
    timeout_seconds: float = 600.0,
    poll_seconds: float = 2.0,
) -> str:
    """Wait until matching work items have no pending/running/suspended entries.

    Args:
        task_names: Optional comma-separated task names to monitor. Empty = all tasks.
        timeout_seconds: Maximum seconds to wait. Default 600.
        poll_seconds: Poll interval in seconds. Default 2.
    """
    import time
    from intent_claw.models.session import SessionStatus

    pool = _get_pool()
    names = {part.strip() for part in task_names.split(",") if part.strip()}
    timeout = max(0.0, min(float(timeout_seconds), 1800.0))
    poll = max(0.1, min(float(poll_seconds), 30.0))
    deadline = time.monotonic() + timeout

    def _matches(item) -> bool:
        return not names or item.task_name in names

    def _active_items() -> list:
        items = pool.list_items(limit=200)
        return [
            item
            for item in items
            if _matches(item)
            and item.status in {
                SessionStatus.PENDING,
                SessionStatus.ACTIVE,
                SessionStatus.SUSPENDED,
            }
        ]

    active = _active_items()
    while active and time.monotonic() < deadline:
        time.sleep(min(poll, max(0.0, deadline - time.monotonic())))
        active = _active_items()

    scope = ", ".join(sorted(names)) if names else "all tasks"
    if active:
        lines = [f"WAIT_TIMEOUT: still pending/running/suspended for {scope}:"]
        for item in active[:20]:
            label = item.source_data[:50] if item.source_data else item.task_name
            lines.append(f"  - {item.id}: {item.task_name} [{item.status}] {label}")
        return "\n".join(lines)

    recent = [item for item in pool.list_items(limit=20) if _matches(item)]
    lines = [f"WAIT_COMPLETE: no pending/running items for {scope}."]
    if recent:
        lines.append("Recent:")
        for item in recent[:20]:
            parts = [f"  - {item.id}: {item.task_name}", f"[{item.status}]"]
            if item.session_id:
                parts.append(f"session={item.session_id}")
            if item.error:
                parts.append(f"error={item.error[:80]}")
            lines.append(" ".join(parts))
    return "\n".join(lines)


@tool()
def task_pool_cancel(item_id: str) -> str:
    """Cancel a pending or running work item.

    Args:
        item_id: Work item ID (full or prefix).
    """
    pool = _get_pool()
    if pool.cancel(item_id):
        return f"Cancelled: {item_id}"
    item = pool.get_item(item_id)
    if item is None:
        return f"Error: Item {item_id} not found"
    return f"Cannot cancel: item is already {item.status}"
