"""Deterministic registry signatures for executor MCP routing."""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from mtp.infra.registry import Registry


def registry_selection(registry: "Registry | None") -> tuple[list[str], list[str]]:
    """Return sorted namespace/tool names for a registry."""
    if registry is None:
        return [], []

    namespaces: list[str] = []
    tools: list[str] = []
    for ns_name in sorted(registry.list_namespaces()):
        namespace = registry.get_namespace(ns_name)
        if namespace is None:
            continue
        namespaces.append(ns_name)
        for tool_name in sorted(namespace.tools.keys()):
            tools.append(f"{ns_name}.{tool_name}")
        for toolset_name in sorted(namespace.toolsets.keys()):
            toolset = namespace.toolsets[toolset_name]
            for tool_name in sorted(toolset.tools.keys()):
                tools.append(f"{ns_name}.{toolset_name}.{tool_name}")
    return namespaces, tools


def registry_signature(registry: "Registry | None") -> str:
    """Return a stable hash for a registry's exposed MCP surface."""
    namespaces, tools = registry_selection(registry)
    payload = json.dumps(
        {"namespaces": namespaces, "tools": tools},
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
