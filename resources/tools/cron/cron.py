"""Cron tools — low-level scheduler inspection.

Task and connector scheduling is handled by task_add() in the task namespace.
This namespace provides scheduler inspection and manual job removal.
"""

from __future__ import annotations

from mtp.core.docgen import namespace, tool, toolset

from intent_claw.tools.context import (
    _current_cron_scheduler,
    _current_workspace,
    _current_workspace_manager,
)

namespace("aide")
toolset("cron")


def _get_scheduler():
    sched = _current_cron_scheduler.get()
    if sched is None:
        raise RuntimeError("No cron scheduler available")
    return sched


def _get_workspace_name() -> str:
    ws_path = _current_workspace.get()
    if ws_path is None:
        raise RuntimeError("No workspace context")
    wm = _current_workspace_manager.get()
    if wm is not None:
        for info in wm.list_workspaces():
            if info.project_root and ws_path == info.project_root:
                return info.name
    return ws_path.name


@tool()
def cron_remove(job_id: str) -> str:
    """Remove a scheduled cron job.

    Args:
        job_id: The job ID to remove.
    """
    sched = _get_scheduler()
    sched.remove_job(job_id)
    return f"Cron job removed: {job_id}"


@tool()
def cron_list() -> str:
    """List all active cron jobs for the current workspace."""
    sched = _get_scheduler()
    ws_name = _get_workspace_name()
    jobs = sched.list_jobs(workspace=ws_name)
    if not jobs:
        return "(no cron jobs)"
    lines = []
    for j in jobs:
        lines.append(f"- {j.id}: {j.name} [{j.trigger_type}] (next: {j.next_run})")
    return "\n".join(lines)
