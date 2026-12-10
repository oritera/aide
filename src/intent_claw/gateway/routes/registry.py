"""Skill registry API routes."""

from __future__ import annotations

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from intent_claw.gateway.deps import get_workspace_manager
from intent_claw.workspace.manager import WorkspaceManager

registry_router = APIRouter(tags=["registry"])


@registry_router.get("/registry/search")
async def search_skills(
    q: str,
    limit: int = 10,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
):
    """Search for skills across all configured registries."""
    reg = mgr.skill_registry
    if reg is None:
        raise HTTPException(501, "No skill registry configured")
    results = await reg.search(q, limit)
    return {"skills": [r.model_dump() for r in results]}


@registry_router.get("/registry/skills/{slug}")
async def get_skill_info(
    slug: str,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
):
    """Get detailed info for a specific skill."""
    reg = mgr.skill_registry
    if reg is None:
        raise HTTPException(501, "No skill registry configured")
    # Search across registries
    for r in reg._registries:
        info = await r.get(slug)
        if info is not None:
            return info.model_dump()
    raise HTTPException(404, f"Skill '{slug}' not found")


@registry_router.post("/registry/install/{slug}")
async def install_skill(
    slug: str,
    workspace: str,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
):
    """Install a skill from registry into a workspace."""
    reg = mgr.skill_registry
    if reg is None:
        raise HTTPException(501, "No skill registry configured")
    ws_path = mgr.resolve_config_root(workspace)
    result = await reg.install(slug, ws_path)
    return {"result": result}
