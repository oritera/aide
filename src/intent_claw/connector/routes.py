"""FastAPI routes for connector management."""

from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Depends, HTTPException

from intent_core.runtime.event import EventBus
from intent_claw.connector.manager import ConnectorManager
from intent_claw.gateway.deps import (
    get_connector_manager,
    get_event_bus,
    get_workspace_manager,
)
from intent_claw.lib.streaming import DisconnectSafeStreamingResponse
from intent_claw.models.connector import (
    ConnectorInfo,
    ConnectorJobCompleteEvent,
    ConnectorJobProgressEvent,
    JobInfo,
)
from intent_claw.models.api import (
    JobResultsResponse,
    MutationResult,
)
from intent_claw.workspace.manager import WorkspaceManager

connector_router = APIRouter(prefix="/workspaces/{workspace}/connectors", tags=["connectors"])

def _ensure_workspace(workspace: str, mgr: WorkspaceManager) -> None:
    if mgr.get_workspace(workspace) is None:
        raise HTTPException(status_code=404, detail=f"Workspace '{workspace}' not found")


@connector_router.get("")
async def list_connectors(
    workspace: str,
    mgr: ConnectorManager = Depends(get_connector_manager),
    workspace_mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> dict:
    _ensure_workspace(workspace, workspace_mgr)
    return {"connectors": [c.model_dump() for c in mgr.list_connectors(workspace=workspace)]}


@connector_router.post("/reload", response_model=MutationResult)
async def reload_connectors(
    workspace: str,
    mgr: ConnectorManager = Depends(get_connector_manager),
    workspace_mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> MutationResult:
    _ensure_workspace(workspace, workspace_mgr)
    mgr.reload(workspace=workspace)
    return MutationResult(ok=True, detail="reloaded")


@connector_router.get("/jobs")
async def list_jobs(
    workspace: str,
    connector: str | None = None,
    status: str | None = None,
    limit: int = 50,
    mgr: ConnectorManager = Depends(get_connector_manager),
    workspace_mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> dict:
    _ensure_workspace(workspace, workspace_mgr)
    jobs = mgr.list_jobs(
        connector_name=connector,
        status=status,
        limit=limit,
        workspace=workspace,
    )
    return {"jobs": [j.model_dump() for j in jobs]}


@connector_router.get("/jobs/{job_id}", response_model=JobInfo)
async def get_job(
    workspace: str,
    job_id: str,
    mgr: ConnectorManager = Depends(get_connector_manager),
    workspace_mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> JobInfo:
    _ensure_workspace(workspace, workspace_mgr)
    job = mgr.get_job(job_id, workspace=workspace)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


@connector_router.get("/jobs/{job_id}/results", response_model=JobResultsResponse)
async def get_job_results(
    workspace: str,
    job_id: str, offset: int = 0, limit: int = 50,
    mgr: ConnectorManager = Depends(get_connector_manager),
    workspace_mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> JobResultsResponse:
    _ensure_workspace(workspace, workspace_mgr)
    results = mgr.get_job_results(job_id, offset=offset, limit=limit, workspace=workspace)
    return JobResultsResponse(results=results, offset=offset, limit=limit)


@connector_router.post("/jobs/{job_id}/cancel")
async def cancel_job(
    workspace: str,
    job_id: str,
    mgr: ConnectorManager = Depends(get_connector_manager),
    workspace_mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> dict:
    _ensure_workspace(workspace, workspace_mgr)
    cancelled = await mgr.cancel_job(job_id, workspace=workspace)
    return {"cancelled": cancelled}


@connector_router.get("/jobs/{job_id}/stream")
async def stream_job(
    workspace: str,
    job_id: str,
    event_bus: EventBus = Depends(get_event_bus),
    mgr: ConnectorManager = Depends(get_connector_manager),
    workspace_mgr: WorkspaceManager = Depends(get_workspace_manager),
):
    """SSE stream for real-time job progress."""
    _ensure_workspace(workspace, workspace_mgr)
    if mgr.get_job(job_id, workspace=workspace) is None:
        raise HTTPException(status_code=404, detail="Job not found")

    async def sse_generator():
        stream = event_bus.stream(
            filter=lambda e: (
                isinstance(e, (ConnectorJobProgressEvent, ConnectorJobCompleteEvent))
                and e.job_id == job_id
            ),
        )
        try:
            async for event in stream:
                data = event.model_dump()
                data["event_type"] = type(event).__name__
                yield f"data: {json.dumps(data)}\n\n"
                if isinstance(event, ConnectorJobCompleteEvent):
                    break
        except asyncio.CancelledError:
            pass
        finally:
            stream.stop()

    return DisconnectSafeStreamingResponse(sse_generator(), media_type="text/event-stream")


@connector_router.get("/{name}", response_model=ConnectorInfo)
async def get_connector(
    workspace: str,
    name: str,
    mgr: ConnectorManager = Depends(get_connector_manager),
    workspace_mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> ConnectorInfo:
    _ensure_workspace(workspace, workspace_mgr)
    connector = mgr.get_connector(name, workspace=workspace)
    if connector is None:
        raise HTTPException(status_code=404, detail="Connector not found")
    return ConnectorInfo.from_config(connector.config)


@connector_router.post("/{name}/trigger", response_model=MutationResult)
async def trigger_connector(
    workspace: str,
    name: str,
    mgr: ConnectorManager = Depends(get_connector_manager),
    workspace_mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> MutationResult:
    _ensure_workspace(workspace, workspace_mgr)
    try:
        job = await mgr.trigger(name, workspace=workspace)
        return MutationResult(ok=True, id=job.id, detail=job.status.value)
    except ValueError as exc:
        raise HTTPException(status_code=500, detail=str(exc))
