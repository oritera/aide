"""Cron endpoints — list and delete (creation now goes through task API)."""

from fastapi import APIRouter, Depends, HTTPException

from intent_claw.cron.scheduler import CronScheduler
from intent_claw.gateway.deps import get_cron_scheduler, get_workspace_manager
from intent_claw.workspace.manager import WorkspaceManager

cron_router = APIRouter(tags=["cron"])


@cron_router.get("/cron")
async def list_cron(cron: CronScheduler = Depends(get_cron_scheduler)):
    return {"jobs": [j.model_dump() for j in cron.list_jobs()]}


@cron_router.get("/workspaces/{name}/cron")
async def list_workspace_cron(
    name: str,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
    cron: CronScheduler = Depends(get_cron_scheduler),
):
    if mgr.get_workspace(name) is None:
        raise HTTPException(status_code=404, detail=f"Workspace '{name}' not found")

    jobs = cron.list_jobs(workspace=name)
    return {"jobs": [j.model_dump() for j in jobs]}


@cron_router.delete("/workspaces/{name}/cron/{job_id}")
async def delete_workspace_cron(
    name: str, job_id: str,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
    cron: CronScheduler = Depends(get_cron_scheduler),
):
    if mgr.get_workspace(name) is None:
        raise HTTPException(status_code=404, detail=f"Workspace '{name}' not found")

    removed = cron.remove_job(job_id)
    return {"removed": removed}
