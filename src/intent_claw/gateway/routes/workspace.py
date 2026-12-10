"""Workspace entity operations — catalog, CRUD, lifecycle, trigger, sessions."""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException

from intent_claw.gateway.deps import get_event_bus, get_gateway, get_workspace_manager
from intent_claw.gateway.skill_selection import resolve_workspace_skill_names
from intent_claw.gateway.models import TriggerRequest
from intent_claw.gateway.services.session_service import (
    load_session_history as _load_session_history,
)
from intent_claw.gateway.services.sse_service import sse_generator as _sse_generator
from intent_claw.gateway.services.workspace_helpers import (
    session_manager as _session_manager,
    session_index as _session_index,
    resolve_session as _resolve_session,
    resolve_resume_session as _resolve_resume_session,
)
from intent_claw.models.execution import ExecutionRequest, PatternExecutionSpec
from intent_claw.models.execution import strip_execution_metadata
from intent_claw.models.workspace import WorkspaceCreate, WorkspaceUpdate
from intent_claw.workspace.manager import WorkspaceManager

workspace_router = APIRouter(tags=["workspaces"])
log = logging.getLogger(__name__)


def _session_summary_payload(row) -> dict[str, object]:
    checkpoints = [cp.model_dump(mode="json") for cp in row.get_checkpoints()]
    return {
        "session_id": row.session_id,
        "channel": row.channel or "",
        "task_id": row.task_id or "",
        "trigger": row.source or "",
        "status": row.status or "",
        "created_at": row.created_at or "",
        "updated_at": row.updated_at or "",
        "checkpoints": checkpoints,
    }


# ── Catalog (platform-level) ───────────────────────────────────────


@workspace_router.get("/workspaces/catalog")
async def get_catalog(mgr: WorkspaceManager = Depends(get_workspace_manager)):
    return mgr.get_catalog().model_dump()


# ── Workspace CRUD ──────────────────────────────────────────────────


@workspace_router.get("/workspaces")
async def list_workspaces(mgr: WorkspaceManager = Depends(get_workspace_manager)):
    workspaces = mgr.list_workspaces()
    return {"workspaces": [w.model_dump() for w in workspaces]}


@workspace_router.post("/workspaces", status_code=201)
async def create_workspace(
    body: WorkspaceCreate, mgr: WorkspaceManager = Depends(get_workspace_manager)
):
    try:
        info = mgr.create_workspace(**body.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    return info.model_dump()


@workspace_router.get("/workspaces/{name}")
async def get_workspace(
    name: str, mgr: WorkspaceManager = Depends(get_workspace_manager)
):
    info = mgr.get_workspace(name)
    if info is None:
        raise HTTPException(status_code=404, detail=f"Workspace '{name}' not found")
    return info.model_dump()


@workspace_router.put("/workspaces/{name}")
async def update_workspace(
    name: str,
    body: WorkspaceUpdate,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
):
    updates = body.model_dump(exclude_none=True)
    try:
        info = mgr.update_workspace(name, **updates)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    if info is None:
        raise HTTPException(status_code=404, detail=f"Workspace '{name}' not found")
    return info.model_dump()


@workspace_router.delete("/workspaces/{name}")
async def delete_workspace(
    name: str, mgr: WorkspaceManager = Depends(get_workspace_manager)
):
    deleted = await mgr.delete_workspace(name)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Workspace '{name}' not found")
    return {"deleted": True, "name": name}


# ── Workspace Lifecycle ─────────────────────────────────────────────


@workspace_router.post("/workspaces/{name}/start")
async def start_workspace(
    name: str, mgr: WorkspaceManager = Depends(get_workspace_manager)
):
    try:
        status = await mgr.start_workspace(name)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return status.model_dump()


@workspace_router.post("/workspaces/{name}/stop")
async def stop_workspace(
    name: str, mgr: WorkspaceManager = Depends(get_workspace_manager)
):
    status = await mgr.stop_workspace(name)
    return status.model_dump()


@workspace_router.post("/workspaces/{name}/toolsets/{namespace}/{toolset}")
async def add_workspace_toolset(
    name: str,
    namespace: str,
    toolset: str,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
):
    try:
        return mgr.add_workspace_toolset(name, namespace, toolset)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@workspace_router.get("/workspaces/{name}/status")
async def get_workspace_status(
    name: str, mgr: WorkspaceManager = Depends(get_workspace_manager)
):
    if mgr.get_workspace(name) is None:
        raise HTTPException(status_code=404, detail=f"Workspace '{name}' not found")
    return mgr.get_status(name).model_dump()


# ── Workspace Trigger ───────────────────────────────────────────────


@workspace_router.post("/workspaces/{name}/trigger")
async def trigger_workspace(
    name: str,
    req: TriggerRequest,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
    gateway=Depends(get_gateway),
):
    if mgr.get_workspace(name) is None:
        raise HTTPException(status_code=404, detail=f"Workspace '{name}' not found")

    metadata = strip_execution_metadata(req.metadata)
    task_id = req.task_id.strip()
    try:
        skills = resolve_workspace_skill_names(mgr, name, req.skills)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    execution = PatternExecutionSpec(skills=skills) if skills else None

    if req.resume_session:
        resume_session = _resolve_resume_session(name, req.resume_session, mgr)
        session_row = _session_index(name, mgr).get_session(resume_session.id)
        resume_channel = session_row.channel if session_row is not None else req.channel
        request = ExecutionRequest(
            source="api",
            ingress_kind="channel",
            interaction_mode=(
                "chat"
                if req.publish_outbound and req.checkpoint_resume is None
                else "task"
            ),
            channel=resume_channel,
            session_id=resume_session.id,
            content=req.prompt,
            publish_outbound=req.publish_outbound,
            task_id=resume_session.task_id,
            execution=execution,
            executor=req.executor,
            checkpoint_resume=req.checkpoint_resume,
            resume_from_session=resume_session.id,
            workspace_name=name,
            metadata=metadata,
        )
        if req.publish_outbound:
            await gateway.submit_input(
                request,
                workspace=name,
                wait=False,
                publish_event=True,
            )
            return {
                "response": "",
                "resumed": True,
                "accepted": True,
                "async": True,
                "session_id": resume_session.id,
            }

        result = await gateway.submit_input(
            request,
            workspace=name,
            wait=True,
            publish_event=False,
        )
        return {"response": result.to_markdown() if result else "", "resumed": True}

    request_channel = req.channel
    request_session_id = req.session_id

    result = await gateway.deliver(
        ExecutionRequest(
            source="api",
            ingress_kind="channel",
            channel=request_channel,
            session_id=request_session_id,
            content=req.prompt,
            publish_outbound=req.publish_outbound,
            task_id=task_id,
            execution=execution,
            executor=req.executor,
            checkpoint_resume=req.checkpoint_resume,
            workspace_name=name,
            metadata=metadata,
        ),
        workspace=name,
    )
    return {"response": result.to_markdown() if result else ""}


# ── Workspace Files (bootstrap markdown) ───────────────────────────

_BOOTSTRAP_FILES = [
    "AGENTS.md",
    "SOUL.md",
    "USER.md",
    "TOOLS.md",
    "IDENTITY.md",
    "memory.md",
    "history.md",
]


@workspace_router.get("/workspaces/{name}/files")
async def list_workspace_files(
    name: str,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
):
    """List bootstrap markdown files in the workspace config root."""
    if mgr.get_workspace(name) is None:
        raise HTTPException(status_code=404, detail=f"Workspace '{name}' not found")
    config_root = mgr.resolve_config_root(name)
    files: list[dict[str, object]] = []
    for fname in _BOOTSTRAP_FILES:
        p = config_root / Path(fname)
        if p.exists():
            files.append({"name": fname, "size": p.stat().st_size})
    # Also pick up any extra *.md at config root not in the default list
    for p in sorted(config_root.glob("*.md")):
        if p.name not in {f["name"] for f in files}:
            files.append({"name": p.name, "size": p.stat().st_size})
    return {"files": files}


@workspace_router.get("/workspaces/{name}/files/{filename}")
async def get_workspace_file(
    name: str,
    filename: str,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
):
    """Read a single markdown file from the workspace config root."""
    if mgr.get_workspace(name) is None:
        raise HTTPException(status_code=404, detail=f"Workspace '{name}' not found")
    requested = Path(filename)
    if requested.is_absolute() or ".." in requested.parts:
        raise HTTPException(status_code=400, detail="Invalid filename")
    config_root = mgr.resolve_config_root(name)
    p = (config_root / requested).resolve()
    try:
        p.relative_to(config_root.resolve())
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid filename") from None
    if not p.exists() or not p.is_file():
        raise HTTPException(status_code=404, detail=f"File '{filename}' not found")
    return {"name": filename, "content": p.read_text(encoding="utf-8")}


# ── Workspace Sessions ──────────────────────────────────────────────


@workspace_router.get("/workspaces/{name}/sessions")
async def list_workspace_sessions(
    name: str, mgr: WorkspaceManager = Depends(get_workspace_manager)
):
    if mgr.get_workspace(name) is None:
        raise HTTPException(status_code=404, detail=f"Workspace '{name}' not found")
    rows = _session_index(name, mgr).list_sessions()
    return {
        "sessions": [row.session_id for row in rows],
        "records": [_session_summary_payload(row) for row in rows],
    }


@workspace_router.post("/workspaces/{name}/sessions/reindex")
async def reindex_workspace_sessions(
    name: str, mgr: WorkspaceManager = Depends(get_workspace_manager)
):
    import asyncio

    if mgr.get_workspace(name) is None:
        raise HTTPException(status_code=404, detail=f"Workspace '{name}' not found")
    manager = _session_manager(name, mgr)
    stats = await asyncio.to_thread(
        _session_index(name, mgr).reindex_from_manager, manager
    )
    return {
        "workspace": name,
        "reindexed": True,
        **stats.to_dict(),
    }


@workspace_router.get("/workspaces/{name}/sessions/{sid}/history")
async def get_session_history(
    name: str,
    sid: str,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
):
    """Get session message history."""
    if mgr.get_workspace(name) is None:
        raise HTTPException(status_code=404, detail=f"Workspace '{name}' not found")

    session = _resolve_session(name, sid, mgr)
    if session is None:
        raise HTTPException(status_code=404, detail=f"Session '{sid}' not found")
    history = _load_session_history(
        name,
        session.id,
        mgr,
        session,
        display_session_id=sid,
    )
    return {
        "id": history.session.id,
        "messages": history.session.messages,
        "created_at": history.session.created_at,
        "task_id": history.session.task_id,
        "trigger": history.session.trigger,
        "checkpoints": [
            cp.model_dump(mode="json") for cp in history.session.checkpoints
        ],
        "mtp_tool_calls": [
            item.model_dump(mode="json") for item in history.mtp_tool_calls
        ],
        "execution_events": [
            item.model_dump(mode="json") for item in history.execution_events
        ],
        "events": [item.model_dump(mode="json") for item in history.events],
    }


@workspace_router.get("/workspaces/{name}/sessions/{sid}/stream")
async def stream_session(
    name: str,
    sid: str,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
    event_bus=Depends(get_event_bus),
):
    """SSE stream for real-time agent events in a session."""
    from intent_claw.lib.streaming import DisconnectSafeStreamingResponse

    if mgr.get_workspace(name) is None:
        raise HTTPException(status_code=404, detail=f"Workspace '{name}' not found")

    instance = mgr.get_instance(name)
    context_bus = None
    if instance is not None and instance.agent_loop is not None:
        context_bus = instance.agent_loop.context_bus

    return DisconnectSafeStreamingResponse(
        _sse_generator(event_bus, sid, context_bus),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
