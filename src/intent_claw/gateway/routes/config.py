"""Config management endpoints backed by the shared intent_config layer."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException
from pydantic import RootModel, ValidationError

from intent_config import config_manager
from intent_claw.gateway.deps import get_workspace_manager

config_router = APIRouter(prefix="/config", tags=["config"])
log = logging.getLogger(__name__)


class ConfigUpdateRequest(RootModel[dict[str, object]]):
    """Arbitrary partial update payload for a single config section."""


@config_router.get("/executors")
async def list_executors():
    """Return available executor names for task configuration."""
    cfg = config_manager.config
    names = ["default"]
    if isinstance(cfg.executors, dict):
        names.extend(sorted(cfg.executors.keys()))
    return {"executors": names}


@config_router.get("")
async def get_all_config():
    """Return all config groups (sensitive fields masked)."""
    return {
        group: data
        for group in config_manager.list_sections()
        if (data := config_manager.read_group(group, mask_secrets=True)) is not None
    }


@config_router.get("/schema")
async def get_config_schema():
    """Return editable config group schemas exported from the shared config specs."""
    schemas: dict[str, dict[str, object]] = {}
    for group in config_manager.list_sections():
        spec = config_manager.get_section_spec(group)
        if spec is None:
            continue
        schemas[group] = {
            "path": spec.path,
            "schema": spec.patch_model.model_json_schema(),
            "sensitive_keys": sorted(spec.sensitive_keys),
            "owner": spec.owner.model_dump(mode="json") if spec.owner else None,
        }
    return schemas


@config_router.get("/{group}")
async def get_group_config(group: str):
    """Return a single config group (sensitive fields masked)."""
    data = config_manager.read_group(group, mask_secrets=True)
    if data is None:
        raise HTTPException(status_code=404, detail=f"Unknown config group: {group}")
    return data


@config_router.put("/{group}")
async def update_group_config(
    group: str,
    req: ConfigUpdateRequest,
    mgr=Depends(get_workspace_manager),
):
    """Update fields in a config group, persist aide.yaml when present, and hot-reload."""
    updates = dict(req.root)
    if not updates:
        return {"ok": True}

    try:
        new_config = config_manager.patch_group(
            group,
            updates,
            persist=True,
            allow_missing_file=True,
        )
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        log.warning("Failed to update config group %s", group, exc_info=True)
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    await mgr.update_config_async(new_config)
    return {"ok": True}
