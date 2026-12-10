"""Global resource CRUD — connectors and tools (infra.yaml)."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException
from fastapi.encoders import jsonable_encoder

from intent_claw.gateway.deps import get_workspace_manager
from intent_claw.gateway.models import MtpToolRecord, MtpToolsResponse, ResourceBody
from intent_claw.models.api import MutationResult, ResourceContentResponse
from intent_claw.models.workspace import CatalogItem, WorkspaceTemplateBody, WorkspaceTemplateDefinition
from intent_claw.workspace.manager import WorkspaceManager

resource_router = APIRouter(tags=["resources"])
log = logging.getLogger(__name__)


def _safe_heap_value(value: object) -> object:
    try:
        return jsonable_encoder(value)
    except Exception:
        return repr(value)


def _active_tools_for_workspace(mgr: WorkspaceManager, workspace: str | None) -> list[dict[str, str]]:
    if workspace:
        instance = mgr.get_instance(workspace)
        if instance is not None and instance.agent_loop is not None:
            return instance.agent_loop.tools.registry_for_template(None).describe_tools()
        if mgr.get_workspace(workspace) is not None:
            try:
                from intent_claw.tool_manager import WorkspaceToolManager

                tool_manager = WorkspaceToolManager(
                    workspace=mgr.resolve_data_root(workspace),
                    config=mgr.config,
                    workspace_manager=mgr,
                    config_root=mgr.resolve_config_root(workspace),
                    workspace_name=workspace,
                )
                return tool_manager.registry.describe_tools()
            except Exception:
                log.debug("Failed to describe workspace tools for %s", workspace, exc_info=True)

    try:
        from intent_core.runtime.builtin_registry import clone_builtin_registry
    except ImportError:
        return []
    return clone_builtin_registry().describe_tools()


def _available_tools() -> list[dict[str, str]]:
    """Return all builtin resource tools as namespace/toolset/tool records."""
    try:
        from intent_claw.tool_manager import WorkspaceToolManager
    except ImportError:
        return []

    try:
        return WorkspaceToolManager.describe_available_tools()
    except Exception:
        log.warning("Failed to describe available tools", exc_info=True)
        return []


def _toolset_key(row: dict[str, object]) -> str:
    namespace = str(row.get("namespace") or "").strip()
    toolset = str(row.get("toolset") or "").strip()
    return f"{namespace}/{toolset}" if namespace and toolset else ""


def _default_toolset_key_set() -> set[str]:
    try:
        from intent_claw.tool_manager import WorkspaceToolManager

        return {
            WorkspaceToolManager.format_toolset_key(ns, ts)
            for ns, ts in WorkspaceToolManager.default_toolsets()
        }
    except Exception:
        log.debug("Failed to read default toolsets", exc_info=True)
        return set()


def _mtp_tool_records(
    rows: list[dict[str, str]],
    *,
    enabled_toolsets: set[str] | None = None,
    active_toolsets: set[str] | None = None,
    default_toolsets: set[str] | None = None,
    available: bool = True,
) -> list[MtpToolRecord]:
    records: list[MtpToolRecord] = []
    enabled_toolsets = enabled_toolsets or set()
    active_toolsets = active_toolsets or set()
    default_toolsets = default_toolsets or set()
    for row in rows:
        if not row.get("namespace") or not row.get("toolset") or not row.get("name"):
            continue
        key = _toolset_key(row)
        payload = dict(row)
        payload["enabled"] = key in enabled_toolsets
        payload["runtime_active"] = key in active_toolsets
        payload["available"] = available
        payload["builtin"] = key in default_toolsets
        records.append(MtpToolRecord.model_validate(payload))
    return records


def _workspace_toolset_keys(mgr: WorkspaceManager, workspace: str | None) -> list[str]:
    if not workspace or mgr.get_workspace(workspace) is None:
        return []
    try:
        from intent_claw.tool_manager import WorkspaceToolManager

        config_root = mgr.resolve_config_root(workspace)
        toolsets = WorkspaceToolManager.default_toolsets()
        toolsets.update(WorkspaceToolManager._read_workspace_toolsets(config_root))
        return sorted(WorkspaceToolManager.format_toolset_key(ns, ts) for ns, ts in toolsets)
    except Exception:
        log.debug("Failed to read workspace toolsets for %s", workspace, exc_info=True)
        return []


def _catalog_item_from_record(r) -> CatalogItem:
    """Build CatalogItem with tags extracted from metadata_json."""
    import json

    tags: list[str] = []
    if hasattr(r, "metadata_json") and r.metadata_json:
        try:
            meta = json.loads(r.metadata_json) if isinstance(r.metadata_json, str) else r.metadata_json
            raw_tags = meta.get("tags")
            if isinstance(raw_tags, list):
                tags = [str(t) for t in raw_tags if isinstance(t, str)]
        except (json.JSONDecodeError, AttributeError):
            pass
    return CatalogItem(name=r.name, description=r.description, tags=tags)


# ── Templates ─────────────────────────────────────────────────────


@resource_router.get("/resources/templates", response_model=list[WorkspaceTemplateDefinition])
async def list_templates(
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> list[WorkspaceTemplateDefinition]:
    return mgr.list_global_templates()


@resource_router.get("/resources/templates/{name}", response_model=WorkspaceTemplateDefinition)
async def get_template(
    name: str,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> WorkspaceTemplateDefinition:
    result = mgr.get_global_template(name)
    if result is None:
        raise HTTPException(404, f"Template '{name}' not found")
    return result


@resource_router.put("/resources/templates/{name}", response_model=MutationResult)
async def put_template(
    name: str,
    body: WorkspaceTemplateBody,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> MutationResult:
    mgr.put_global_template(name, body)
    return MutationResult(ok=True, id=name)


@resource_router.delete("/resources/templates/{name}", response_model=MutationResult)
async def delete_template(
    name: str,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> MutationResult:
    try:
        deleted = mgr.delete_global_template(name)
    except ValueError as exc:
        raise HTTPException(409, str(exc))
    if not deleted:
        raise HTTPException(404, f"Template '{name}' not found")
    return MutationResult(ok=True, id=name)


# ── Connectors ────────────────────────────────────────────────────


@resource_router.get("/resources/connectors", response_model=list[CatalogItem])
async def list_connectors(
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> list[CatalogItem]:
    records = mgr.list_global_connectors()
    return [CatalogItem(name=r.name, description=r.description) for r in records]


@resource_router.get("/resources/connectors/{name}", response_model=ResourceContentResponse)
async def get_connector(
    name: str,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> ResourceContentResponse:
    result = mgr.get_global_connector(name)
    if result is None:
        raise HTTPException(404, f"Connector '{name}' not found")
    return result


@resource_router.put("/resources/connectors/{name}", response_model=MutationResult)
async def put_connector(
    name: str,
    body: ResourceBody,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> MutationResult:
    mgr.put_global_connector(
        name, body.content, description=body.description,
    )
    return MutationResult(ok=True, id=name)


@resource_router.delete("/resources/connectors/{name}", response_model=MutationResult)
async def delete_connector(
    name: str,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> MutationResult:
    deleted = mgr.delete_global_connector(name)
    if not deleted:
        raise HTTPException(404, f"Connector '{name}' not found")
    return MutationResult(ok=True, id=name)


# ── Tasks ─────────────────────────────────────────────────────────


@resource_router.get("/resources/tasks", response_model=list[CatalogItem])
async def list_tasks(
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> list[CatalogItem]:
    records = mgr.list_global_tasks()
    return [CatalogItem(name=r.name, description=r.description) for r in records]


@resource_router.get("/resources/tasks/{name}", response_model=ResourceContentResponse)
async def get_task(
    name: str,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> ResourceContentResponse:
    result = mgr.get_global_task(name)
    if result is None:
        raise HTTPException(404, f"Task '{name}' not found")
    return result


@resource_router.put("/resources/tasks/{name}", response_model=MutationResult)
async def put_task(
    name: str,
    body: ResourceBody,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> MutationResult:
    mgr.put_global_task(name, body.content, description=body.description)
    return MutationResult(ok=True, id=name)


@resource_router.delete("/resources/tasks/{name}", response_model=MutationResult)
async def delete_task(
    name: str,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> MutationResult:
    deleted = mgr.delete_global_task(name)
    if not deleted:
        raise HTTPException(404, f"Task '{name}' not found")
    return MutationResult(ok=True, id=name)


# ── Prompts ───────────────────────────────────────────────────────


@resource_router.get("/resources/prompts", response_model=list[CatalogItem])
async def list_prompts(
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> list[CatalogItem]:
    records = mgr.list_global_prompts()
    return [_catalog_item_from_record(r) for r in records]


@resource_router.get("/resources/prompts/{name}", response_model=ResourceContentResponse)
async def get_prompt(
    name: str,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> ResourceContentResponse:
    result = mgr.get_global_prompt(name)
    if result is None:
        raise HTTPException(404, f"Prompt '{name}' not found")
    return result


@resource_router.put("/resources/prompts/{name}", response_model=MutationResult)
async def put_prompt(
    name: str,
    body: ResourceBody,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> MutationResult:
    mgr.put_global_prompt(name, body.content, description=body.description)
    return MutationResult(ok=True, id=name)


@resource_router.delete("/resources/prompts/{name}", response_model=MutationResult)
async def delete_prompt(
    name: str,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> MutationResult:
    deleted = mgr.delete_global_prompt(name)
    if not deleted:
        raise HTTPException(404, f"Prompt '{name}' not found")
    return MutationResult(ok=True, id=name)


# ── Memories ──────────────────────────────────────────────────────


@resource_router.get("/resources/memories", response_model=list[CatalogItem])
async def list_memories(
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> list[CatalogItem]:
    records = mgr.list_global_memories()
    return [_catalog_item_from_record(r) for r in records]


@resource_router.get("/resources/memories/{name}", response_model=ResourceContentResponse)
async def get_memory_resource(
    name: str,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> ResourceContentResponse:
    result = mgr.get_global_memory(name)
    if result is None:
        raise HTTPException(404, f"Memory '{name}' not found")
    return result


@resource_router.put("/resources/memories/{name}", response_model=MutationResult)
async def put_memory_resource(
    name: str,
    body: ResourceBody,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> MutationResult:
    mgr.put_global_memory(name, body.content, description=body.description)
    return MutationResult(ok=True, id=name)


@resource_router.delete("/resources/memories/{name}", response_model=MutationResult)
async def delete_memory_resource(
    name: str,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> MutationResult:
    deleted = mgr.delete_global_memory(name)
    if not deleted:
        raise HTTPException(404, f"Memory '{name}' not found")
    return MutationResult(ok=True, id=name)


@resource_router.get("/resources/tools", response_model=MtpToolsResponse)
async def list_tools(
    workspace: str | None = None,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> MtpToolsResponse:
    active_rows = _active_tools_for_workspace(mgr, workspace)
    available_rows = _available_tools()
    active_toolsets = {_toolset_key(row) for row in active_rows if _toolset_key(row)}
    default_toolsets = _default_toolset_key_set()
    enabled_toolsets = set(_workspace_toolset_keys(mgr, workspace)) | active_toolsets
    return MtpToolsResponse(
        active_tools=_mtp_tool_records(
            active_rows,
            enabled_toolsets=enabled_toolsets,
            active_toolsets=active_toolsets,
            default_toolsets=default_toolsets,
            available=True,
        ),
        available_tools=_mtp_tool_records(
            available_rows,
            enabled_toolsets=enabled_toolsets,
            active_toolsets=active_toolsets,
            default_toolsets=default_toolsets,
            available=True,
        ),
        enabled_toolsets=sorted(enabled_toolsets),
    )


@resource_router.get("/resources/heap")
async def list_heap():
    from mtp.runtime import get_global_heap, heap_descriptions

    descriptions = heap_descriptions()
    return {
        "heap": [
            {
                "key": str(key),
                "type": type(value).__name__,
                "description": descriptions.get(key, ""),
                "value": _safe_heap_value(value),
            }
            for key, value in sorted(get_global_heap().items(), key=lambda item: str(item[0]))
        ],
    }
