"""Typed dependency injection for FastAPI gateway routes."""

from __future__ import annotations

from fastapi import Depends, HTTPException, Request

from intent_claw.models.runtime import AppDependencies


def _get_deps(request: Request) -> AppDependencies:
    return request.app.state.deps


def get_workspace_manager(deps: AppDependencies = Depends(_get_deps)):
    return deps.workspace_manager


def get_event_bus(deps: AppDependencies = Depends(_get_deps)):
    return deps.event_bus


def get_cron_scheduler(deps: AppDependencies = Depends(_get_deps)):
    return deps.cron_scheduler


def get_channel_manager(deps: AppDependencies = Depends(_get_deps)):
    return deps.channel_manager


def get_gateway(deps: AppDependencies = Depends(_get_deps)):
    if deps.gateway is None:
        raise HTTPException(status_code=501, detail="Execution gateway is not configured")
    return deps.gateway


def get_channel_store(deps: AppDependencies = Depends(_get_deps)):
    if deps.channel_store is None:
        raise HTTPException(status_code=501, detail="Channel store is not configured")
    return deps.channel_store


get_ingress_store = get_channel_store


def get_connector_manager(deps: AppDependencies = Depends(_get_deps)):
    if deps.connector_manager is None:
        raise HTTPException(status_code=501, detail="Connector manager is not configured")
    return deps.connector_manager


def get_worker_registry(request: Request):
    try:
        return request.app.state.worker_registry
    except AttributeError:
        raise HTTPException(status_code=501, detail="Worker registry is not available")


def require_workspace(name: str, mgr=Depends(get_workspace_manager)):
    """Validate workspace exists and return its info, or 404."""
    ws = mgr.get_workspace(name)
    if ws is None:
        raise HTTPException(status_code=404, detail=f"Workspace '{name}' not found")
    return ws
