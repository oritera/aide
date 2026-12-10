"""Skill endpoints — global CRUD and workspace-scoped CRUD."""

from __future__ import annotations

import shutil

import yaml
from fastapi import APIRouter, Depends, HTTPException

from intent_claw.gateway.deps import get_workspace_manager
from intent_claw.gateway.models import SkillBody
from intent_claw.models.api import (
    MutationResult,
    ResourceContentResponse,
)
from intent_claw.models.workspace import CatalogItem, CatalogSkill
from intent_claw.workspace.manager import WorkspaceManager

skill_router = APIRouter(tags=["skills"])


# ── Global skills ──────────────────────────────────────────────────


@skill_router.get("/resources/skills", response_model=list[CatalogItem])
async def list_skills(mgr: WorkspaceManager = Depends(get_workspace_manager)) -> list[CatalogItem]:
    records = mgr.list_global_skills()
    return [CatalogItem(name=r.name, description=r.description) for r in records]


@skill_router.get("/resources/skills/{name}", response_model=ResourceContentResponse)
async def get_skill(
    name: str,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> ResourceContentResponse:
    result = mgr.get_global_skill(name)
    if result is None:
        raise HTTPException(404, f"Skill '{name}' not found")
    return result


@skill_router.put("/resources/skills/{name}", response_model=MutationResult)
async def put_skill(
    name: str,
    body: SkillBody,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> MutationResult:
    mgr.put_global_skill(
        name, body.content,
        description=body.description,
        always=body.always,
        requirements=body.requirements,
    )
    return MutationResult(ok=True, id=name)


@skill_router.delete("/resources/skills/{name}", response_model=MutationResult)
async def delete_skill(
    name: str,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> MutationResult:
    deleted = mgr.delete_global_skill(name)
    if not deleted:
        raise HTTPException(404, f"Skill '{name}' not found")
    return MutationResult(ok=True, id=name)


# ── Workspace skills ──────────────────────────────────────────────


@skill_router.get("/workspaces/{name}/skills", response_model=list[CatalogSkill])
async def list_workspace_skills(
    name: str,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> list[CatalogSkill]:
    if mgr.get_workspace(name) is None:
        raise HTTPException(status_code=404, detail=f"Workspace '{name}' not found")

    from intent_claw.skills.loader import SkillsLoader
    config_root = mgr.resolve_config_root(name)
    loader = SkillsLoader(config_root)
    loader.discover()
    return [
        CatalogSkill(name=s.name, description=s.description, always=s.always)
        for s in loader.skills.values()
    ]


@skill_router.put("/workspaces/{name}/skills/{skill}", response_model=MutationResult)
async def put_workspace_skill(
    name: str, skill: str, body: SkillBody,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> MutationResult:
    if mgr.get_workspace(name) is None:
        raise HTTPException(status_code=404, detail=f"Workspace '{name}' not found")

    ws = mgr.resolve_config_root(name)
    skill_dir = ws / "skills" / skill
    skill_dir.mkdir(parents=True, exist_ok=True)
    skill_file = skill_dir / "SKILL.md"

    frontmatter: dict[str, str | bool | list[str]] = {"name": skill}
    if body.description:
        frontmatter["description"] = body.description
    if body.always:
        frontmatter["always"] = True
    if body.requirements:
        frontmatter["requirements"] = body.requirements

    fm_str = yaml.dump(frontmatter, allow_unicode=True, default_flow_style=False).strip()
    text = f"---\n{fm_str}\n---\n{body.content}"
    skill_file.write_text(text, encoding="utf-8")

    # Refresh loader cache if workspace has a running loop
    instance = mgr.get_instance(name)
    if instance is not None:
        instance.agent_loop.skills.discover()

    return MutationResult(ok=True, id=skill)


@skill_router.delete("/workspaces/{name}/skills/{skill}", response_model=MutationResult)
async def delete_workspace_skill(
    name: str, skill: str,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> MutationResult:
    if mgr.get_workspace(name) is None:
        raise HTTPException(status_code=404, detail=f"Workspace '{name}' not found")

    ws = mgr.resolve_config_root(name)
    skill_dir = ws / "skills" / skill
    if not skill_dir.exists():
        raise HTTPException(status_code=404, detail=f"Skill '{skill}' not found")
    shutil.rmtree(skill_dir)

    instance = mgr.get_instance(name)
    if instance is not None:
        instance.agent_loop.skills.discover()

    return MutationResult(ok=True, id=skill)
