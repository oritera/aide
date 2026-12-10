"""Workspace-scoped channel CRUD routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request

from intent_claw.gateway.deps import get_channel_manager, get_workspace_manager
from intent_claw.ingress.channel_manager import ChannelManager
from intent_claw.models.api import ChannelConfigResponse
from intent_claw.models.types import JsonObject
from intent_claw.workspace.manager import WorkspaceManager

workspace_channel_router = APIRouter(
    prefix="/workspaces/{workspace}/channels",
    tags=["workspace-channels"],
)


def _json_object(value: object) -> JsonObject:
    if not isinstance(value, dict):
        return {}
    return {str(key): item for key, item in value.items()}


def _ensure_workspace(workspace: str, mgr: WorkspaceManager) -> None:
    if mgr.get_workspace(workspace) is None:
        raise HTTPException(status_code=404, detail=f"Workspace '{workspace}' not found")


@workspace_channel_router.get("")
async def list_workspace_channels(
    workspace: str,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
    cm: ChannelManager = Depends(get_channel_manager),
) -> JsonObject:
    _ensure_workspace(workspace, mgr)
    result: list[ChannelConfigResponse] = []
    for config in mgr.list_workspace_channel_configs(workspace):
        logical_name = mgr._workspace_channel_logical_name(config)
        runtime_name = mgr._workspace_channel_runtime_name(workspace, logical_name)
        result.append(ChannelConfigResponse(
            name=logical_name,
            type=str(config.get("type", "")),
            enabled=bool(config.get("enabled", True)),
            running=cm.is_running(runtime_name),
            config=config,
        ))
    return {"channels": [item.model_dump() for item in result]}


@workspace_channel_router.get("/{name}", response_model=ChannelConfigResponse)
async def get_workspace_channel(
    workspace: str,
    name: str,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
    cm: ChannelManager = Depends(get_channel_manager),
) -> ChannelConfigResponse:
    _ensure_workspace(workspace, mgr)
    config = mgr.get_workspace_channel_config(workspace, name)
    if config is None:
        raise HTTPException(
            status_code=404,
            detail=f"Workspace channel '{name}' not found in workspace '{workspace}'",
        )
    runtime_name = mgr._workspace_channel_runtime_name(workspace, name)
    return ChannelConfigResponse(
        name=name,
        type=str(config.get("type", "")),
        enabled=bool(config.get("enabled", True)),
        running=cm.is_running(runtime_name),
        config=config,
    )


@workspace_channel_router.put("/{name}")
async def put_workspace_channel(
    workspace: str,
    name: str,
    request: Request,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> JsonObject:
    _ensure_workspace(workspace, mgr)
    raw_body = await request.json()
    if not isinstance(raw_body, dict):
        raise HTTPException(status_code=400, detail="Channel config must be a JSON object")
    body = _json_object(raw_body)
    body["name"] = name

    mgr.put_workspace_channel_config(workspace, name, body)
    if not body.get("enabled", True):
        await mgr.stop_workspace_channel_runtime(workspace, name)
        return {"saved": True, "started": False, "name": name}

    try:
        started = await mgr.apply_workspace_channel(workspace, name)
        return {"saved": True, "started": started, "name": name}
    except Exception as exc:
        return {"saved": True, "started": False, "error": str(exc)}


@workspace_channel_router.delete("/{name}")
async def delete_workspace_channel(
    workspace: str,
    name: str,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> JsonObject:
    _ensure_workspace(workspace, mgr)
    running = mgr.is_workspace_channel_running(workspace, name)
    deleted = mgr.delete_workspace_channel_config(workspace, name)
    if not deleted and not running:
        raise HTTPException(
            status_code=404,
            detail=f"Workspace channel '{name}' not found in workspace '{workspace}'",
        )
    await mgr.stop_workspace_channel_runtime(workspace, name)
    return {"deleted": True, "name": name}


@workspace_channel_router.post("/{name}/restart")
async def restart_workspace_channel(
    workspace: str,
    name: str,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> JsonObject:
    _ensure_workspace(workspace, mgr)
    restarted = await mgr.restart_workspace_channel(workspace, name)
    if not restarted:
        raise HTTPException(
            status_code=404,
            detail=f"Workspace channel '{name}' is not running",
        )
    return {"restarted": True, "name": name}
