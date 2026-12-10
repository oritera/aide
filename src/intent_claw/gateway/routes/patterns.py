"""Pattern endpoints — global CRUD and workspace-scoped CRUD."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from intent_claw.gateway.deps import get_workspace_manager
from intent_claw.gateway.models import ResourceBody
from intent_claw.models.api import MutationResult, ResourceContentResponse
from intent_claw.models.workspace import CatalogItem
from intent_claw.workspace.manager import WorkspaceManager

pattern_router = APIRouter(tags=["patterns"])


# ── Global patterns ────────────────────────────────────────────────


@pattern_router.get("/resources/patterns", response_model=list[CatalogItem])
async def list_patterns(
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> list[CatalogItem]:
    records = mgr.list_global_patterns()
    return [CatalogItem(name=r.name, description=r.description) for r in records]


@pattern_router.get("/resources/patterns/{name}", response_model=ResourceContentResponse)
async def get_pattern(
    name: str,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> ResourceContentResponse:
    result = mgr.get_global_pattern(name)
    if result is None:
        raise HTTPException(404, f"Pattern '{name}' not found")
    return result


@pattern_router.put("/resources/patterns/{name}", response_model=MutationResult)
async def put_pattern(
    name: str,
    body: ResourceBody,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> MutationResult:
    mgr.put_global_pattern(
        name, body.content, description=body.description,
    )
    return MutationResult(ok=True, id=name)


@pattern_router.delete("/resources/patterns/{name}", response_model=MutationResult)
async def delete_pattern(
    name: str,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> MutationResult:
    deleted = mgr.delete_global_pattern(name)
    if not deleted:
        raise HTTPException(404, f"Pattern '{name}' not found")
    return MutationResult(ok=True, id=name)


# ── Workspace patterns ────────────────────────────────────────────


@pattern_router.get("/workspaces/{name}/patterns", response_model=list[CatalogItem])
async def list_workspace_patterns(
    name: str,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> list[CatalogItem]:
    if mgr.get_workspace(name) is None:
        raise HTTPException(status_code=404, detail=f"Workspace '{name}' not found")

    from intent_claw.patterns.loader import PatternLoader
    config_root = mgr.resolve_config_root(name)
    loader = PatternLoader(config_root)
    loader.discover()
    return [CatalogItem(name=p.name, description=p.description) for p in loader.patterns.values()]


@pattern_router.get("/workspaces/{name}/patterns/{pattern}", response_model=ResourceContentResponse)
async def get_workspace_pattern(
    name: str,
    pattern: str,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> ResourceContentResponse:
    result = mgr.get_workspace_pattern(name, pattern)
    if result is None:
        raise HTTPException(status_code=404, detail=f"Pattern '{pattern}' not found")
    return result


@pattern_router.put("/workspaces/{name}/patterns/{pattern}", response_model=MutationResult)
async def put_workspace_pattern(
    name: str, pattern: str, body: ResourceBody,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> MutationResult:
    if mgr.get_workspace(name) is None:
        raise HTTPException(status_code=404, detail=f"Workspace '{name}' not found")

    ws = mgr.resolve_config_root(name)
    patterns_dir = ws / "patterns"
    patterns_dir.mkdir(parents=True, exist_ok=True)
    pattern_file = patterns_dir / f"{pattern}.yaml"
    pattern_file.write_text(body.content, encoding="utf-8")

    instance = mgr.get_instance(name)
    if instance is not None:
        instance.agent_loop.patterns.discover()

    return MutationResult(ok=True, id=pattern)


@pattern_router.delete("/workspaces/{name}/patterns/{pattern}", response_model=MutationResult)
async def delete_workspace_pattern(
    name: str, pattern: str,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> MutationResult:
    if mgr.get_workspace(name) is None:
        raise HTTPException(status_code=404, detail=f"Workspace '{name}' not found")

    ws = mgr.resolve_config_root(name)
    patterns_dir = ws / "patterns"
    for ext in (".yaml", ".yml"):
        path = patterns_dir / f"{pattern}{ext}"
        if path.exists():
            path.unlink()
            instance = mgr.get_instance(name)
            if instance is not None:
                instance.agent_loop.patterns.discover()
            return MutationResult(ok=True, id=pattern)
    raise HTTPException(status_code=404, detail=f"Pattern '{pattern}' not found")
