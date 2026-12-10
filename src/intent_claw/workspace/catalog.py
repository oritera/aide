"""CatalogBuilder — aggregates read-only catalog of globally available resources.

Simplified: only scans builtin + global resources, no workspace scanning.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Protocol, TypeVar

from pydantic import BaseModel

from intent_claw.models.workspace import (
    Catalog,
    CatalogItem,
    CatalogSkill,
    CatalogTool,
    ResourceType,
)

_CT = TypeVar("_CT", bound=BaseModel)
_NamedT = TypeVar("_NamedT", bound="NamedCatalogModel")

if TYPE_CHECKING:
    from intent_claw.workspace.store import ResourceStore


class NamedCatalogModel(Protocol):
    name: str


def _dedupe_catalog_items(items: list[_NamedT]) -> list[_NamedT]:
    deduped: list[_NamedT] = []
    seen: set[str] = set()
    for item in items:
        if item.name in seen:
            continue
        seen.add(item.name)
        deduped.append(item)
    return deduped


def _collect_builtin_items(
    loader_cls: type,
    catalog_cls: type[_CT],
    *,
    include_always: bool = False,
) -> list[_CT]:
    """Collect builtin resources from the aide package."""
    result: list[_CT] = []
    bl = loader_cls(Path("/nonexistent"))
    bl.discover()
    for item in bl.items().values():
        source = item
        fields: dict[str, str | bool] = {
            "name": source.name,
            "description": source.description,
        }
        if include_always:
            fields["always"] = bool(getattr(source, "always", False))
        result.append(catalog_cls(**fields))
    return result


def collect_catalog_tools() -> list[CatalogTool]:
    """Collect all registered MTP tools."""
    result: list[CatalogTool] = []
    try:
        from mtp.infra import registry
    except ImportError:
        return result

    for ns_name in registry.list_namespaces():
        ns = registry.get_namespace(ns_name)
        if ns is None:
            continue
        for ts_name, ts in ns.toolsets.items():
            for tool_name, tool in ts.tools.items():
                desc = tool.docmodel.description or ""
                result.append(CatalogTool(
                    namespace=ns_name, toolset=ts_name,
                    name=tool_name, description=desc,
                ))
    return result


def build_catalog(resource_store: ResourceStore) -> Catalog:
    """Build a complete read-only catalog of builtin + global resources.

    No longer scans workspaces — only builtin resources and global ResourceStore.
    """
    from intent_claw.patterns.loader import PatternLoader
    from intent_claw.skills.loader import SkillsLoader

    # Builtin resources
    patterns = _collect_builtin_items(PatternLoader, CatalogItem)
    skills = _collect_builtin_items(SkillsLoader, CatalogSkill, include_always=True)

    # Global resources from ResourceStore (registered by mapping/plugins)
    for r in reversed(resource_store.list_by_type(ResourceType.SKILL.value)):
        skills.insert(0, CatalogSkill(name=r.name, description=r.description))
    for r in reversed(resource_store.list_by_type(ResourceType.PATTERN.value)):
        patterns.insert(0, CatalogItem(name=r.name, description=r.description))

    connectors = _catalog_items_for_type(resource_store, ResourceType.CONNECTOR)
    tasks = _catalog_items_for_type(resource_store, ResourceType.TASK)
    prompts = _catalog_items_for_type(resource_store, ResourceType.PROMPT)
    memories = _catalog_items_for_type(resource_store, ResourceType.MEMORY)
    tools = collect_catalog_tools()

    skills = _dedupe_catalog_items(skills)
    patterns = _dedupe_catalog_items(patterns)
    connectors = _dedupe_catalog_items(connectors)
    tasks = _dedupe_catalog_items(tasks)
    prompts = _dedupe_catalog_items(prompts)
    memories = _dedupe_catalog_items(memories)

    return Catalog(
        patterns=patterns,
        skills=skills,
        tools=tools,
        connectors=connectors,
        tasks=tasks,
        prompts=prompts,
        memories=memories,
    )


def _catalog_items_for_type(resource_store: ResourceStore, resource_type: ResourceType) -> list[CatalogItem]:
    return [
        CatalogItem(name=r.name, description=r.description)
        for r in resource_store.list_by_type(resource_type.value)
    ]
