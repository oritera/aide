"""Pure utility functions for MTP tool registration and filtering.

Extracted from SupervisorDeps — these are stateless helpers that operate
on Registry / Instance / ToolFilter values.
"""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy

from intent_core.models.node import Node, NodeType
from intent_core.models.types import ToolFilter
from intent_core.runtime.instance_port import RuntimeInstance
from mtp.infra.registry import NamespaceModel, Registry, ToolModel, ToolsetModel


def tool_symbol_names(registry: Registry) -> set[str]:
    """Enumerate all tool names across namespaces/toolsets."""
    names: set[str] = set()
    for ns_name in registry.list_namespaces():
        names.add(ns_name)
        namespace = registry.get_namespace(ns_name)
        if namespace is None:
            continue
        names.update(namespace.tools.keys())
        for toolset in namespace.toolsets.values():
            names.update(toolset.tools.keys())
    return names


def register_mtp_tools(
    instance: RuntimeInstance,
    registry: Registry,
    tool_filter: ToolFilter | None = None,
) -> None:
    """Register MTP tools into Instance builtins.

    Uses Instance.use() for namespaces in the registry, with progressive
    filtering support:

      None            -> register all namespaces/toolsets/tools
      {"ns": True}    -> namespace level, all toolsets
      {"ns": {"ts": True}}  -> toolset level
      {"ns": {"ts": ["t"]}} -> tool level, exact match
    """
    from mtp.infra import reset_context_registry, set_context_registry

    token = set_context_registry(registry)
    try:
        namespaces = sorted(
            registry.list_namespaces(),
            key=lambda name: (name != "mtp", name),
        )
        namespace_set = set(namespaces)
        if tool_filter is None:
            for ns_name in namespaces:
                _drop_builtin_symbols(instance, _selected_tool_names(registry, ns_name, True))
                instance.use(ns_name)
            return

        for ns_name, ns_rule in tool_filter.items():
            if ns_name not in namespace_set:
                continue
            _drop_builtin_symbols(instance, _selected_tool_names(registry, ns_name, ns_rule))
            if ns_rule is True:
                instance.use(ns_name)
            elif isinstance(ns_rule, dict):
                toolsets = set(registry.list_toolsets(ns_name))
                for ts_name, ts_rule in ns_rule.items():
                    if ts_name not in toolsets:
                        continue
                    if ts_rule is True:
                        instance.use(ns_name, toolsets=[ts_name])
                    elif isinstance(ts_rule, list):
                        tools = set(registry.list_tools(ns_name, ts_name))
                        selected_tools = [t for t in ts_rule if t in tools]
                        if selected_tools:
                            instance.use(ns_name, toolsets=[ts_name], tools=selected_tools)
    finally:
        reset_context_registry(token)


def _drop_builtin_symbols(instance: RuntimeInstance, names: set[str]) -> None:
    shell = getattr(instance, "_shell", None)
    user_ns = getattr(shell, "user_ns", None)
    for name in names:
        instance.builtins.pop(name, None)
        if isinstance(user_ns, dict):
            user_ns.pop(name, None)


def _selected_tool_names(registry: Registry, ns_name: str, ns_rule: object) -> set[str]:
    namespace = registry.get_namespace(ns_name)
    if namespace is None:
        return set()
    names: set[str] = set()
    if ns_rule is True:
        names.update(namespace.tools.keys())
        for toolset in namespace.toolsets.values():
            names.update(toolset.tools.keys())
        return names
    if not isinstance(ns_rule, dict):
        return names
    for ts_name, ts_rule in ns_rule.items():
        toolset = namespace.toolsets.get(ts_name)
        if toolset is None:
            continue
        if ts_rule is True:
            names.update(toolset.tools.keys())
        elif isinstance(ts_rule, list):
            names.update(name for name in ts_rule if name in toolset.tools)
    return names


def clone_toolset(
    toolset: ToolsetModel,
    *,
    tools: Mapping[str, ToolModel] | None = None,
) -> ToolsetModel:
    """Deep clone a toolset, optionally replacing its tools dict."""
    cloned = ToolsetModel(
        name=toolset.name,
        obj=toolset.obj,
        docmodel=toolset.docmodel,
    )
    cloned.tools = dict(toolset.tools if tools is None else tools)
    return cloned


def clone_namespace(namespace: NamespaceModel) -> NamespaceModel:
    """Deep clone a namespace with all its toolsets."""
    cloned = NamespaceModel(
        name=namespace.name,
        obj=namespace.obj,
        docmodel=namespace.docmodel,
        infra_type=namespace.infra_type,
        infra_entry=namespace.infra_entry,
    )
    cloned.tools = dict(namespace.tools)
    cloned.toolsets = {
        name: clone_toolset(ts)
        for name, ts in namespace.toolsets.items()
    }
    return cloned


def filtered_registry(
    registry: Registry | None,
    tool_filter: ToolFilter | None,
) -> Registry | None:
    """Create a filtered copy of a Registry based on a ToolFilter.

    Returns the original registry unchanged when tool_filter is None.
    Returns an empty Registry when tool_filter is empty ({}).
    """
    if registry is None or tool_filter is None:
        return registry
    if not tool_filter:
        return Registry()

    filtered = Registry()
    for ns_name, ns_rule in tool_filter.items():
        namespace = registry.get_namespace(ns_name)
        if namespace is None:
            continue
        if ns_rule is True:
            filtered._namespaces[ns_name] = clone_namespace(namespace)
            continue
        if not isinstance(ns_rule, dict):
            continue

        cloned = NamespaceModel(
            name=namespace.name,
            obj=namespace.obj,
            docmodel=namespace.docmodel,
            infra_type=namespace.infra_type,
            infra_entry=namespace.infra_entry,
        )
        for ts_name, ts_rule in ns_rule.items():
            toolset = namespace.toolsets.get(ts_name)
            if toolset is None:
                continue
            if ts_rule is True:
                cloned.toolsets[ts_name] = clone_toolset(toolset)
                continue
            if not isinstance(ts_rule, list):
                continue
            selected = {
                tool_name: tool
                for tool_name, tool in toolset.tools.items()
                if tool_name in ts_rule
            }
            if selected:
                cloned.toolsets[ts_name] = clone_toolset(toolset, tools=selected)
        if cloned.toolsets or cloned.tools or cloned.infra_entry is not None:
            filtered._namespaces[ns_name] = cloned
    return filtered


def registry_without_tools(
    registry: Registry | None,
    hidden_tools: ToolFilter | None,
) -> Registry | None:
    """Clone a registry and remove selected tools/toolsets/namespaces."""
    if registry is None or hidden_tools is None:
        return registry

    filtered = Registry()
    for ns_name in registry.list_namespaces():
        namespace = registry.get_namespace(ns_name)
        if namespace is None:
            continue

        ns_rule = hidden_tools.get(ns_name)
        if ns_rule is True:
            continue

        cloned = clone_namespace(namespace)
        if isinstance(ns_rule, dict):
            for ts_name, ts_rule in ns_rule.items():
                if ts_rule is True:
                    cloned.toolsets.pop(ts_name, None)
                    continue
                if not isinstance(ts_rule, list):
                    continue
                toolset = cloned.toolsets.get(ts_name)
                if toolset is None:
                    continue
                for tool_name in ts_rule:
                    toolset.tools.pop(tool_name, None)
                if not toolset.tools:
                    cloned.toolsets.pop(ts_name, None)

        if cloned.toolsets or cloned.tools or cloned.infra_entry is not None:
            filtered._namespaces[ns_name] = cloned
    return filtered


_READ_ONLY_TOOL_FILTER: ToolFilter = {
    "mtp": {
        "fs": ["read", "glob", "ripgrep"],
    },
    "aide": {
        "memory": ["memory_search", "memory_get"],
        "team": ["team_read", "team_members", "team_discover"],
        "trace": ["trace_summary", "trace_evidence", "trace_events"],
    },
}

_EVALUATION_TOOL_FILTER: ToolFilter = {
    "mtp": {
        "fs": ["read", "glob", "ripgrep"],
    },
    "aide": {
        "eval": ["evaluation"],
        "trace": ["trace_summary", "trace_evidence", "trace_events"],
    },
}


def _copy_tool_filter(value: ToolFilter) -> ToolFilter:
    return deepcopy(value)


def default_tool_filter_for_node(node: Node) -> ToolFilter | None:
    """Return the default tool filter for a given node type.

    Intention/result nodes get a read-only inspection surface. Evaluation
    nodes additionally get the evaluator feedback tool. Action nodes keep the
    full tool surface.
    """
    if node.type == NodeType.EVALUATION:
        return _copy_tool_filter(_EVALUATION_TOOL_FILTER)
    if node.type in {NodeType.INTENTION, NodeType.RESULT}:
        return _copy_tool_filter(_READ_ONLY_TOOL_FILTER)
    return None


_MUTATING_BUILTIN_TOOLS = {
    "write",
    "delete",
    "edit",
    "shell",
    "job_start",
    "job_get",
    "job_wait",
    "job_cancel",
    "job_list",
    "job_emit",
    "web_fetch",
    "web_search",
    "tool_register",
    "tool_unregister",
    "tool_search",
}

_COMMUNICATION_BUILTIN_TOOLS = {
    "handoff",
    "reply",
    "send_message",
    "team_create",
    "team_send",
}

_CHECKPOINT_BUILTIN_TOOLS = {
    "ask_human",
    "checkpoint",
    "submit_checkpoint",
}


def hidden_builtin_tools_for_node(node: Node, *, evaluate_mode: str = "") -> set[str]:
    """Return the names of builtin tools that should be pruned from the
    active instance for *node*.

    The ``evaluation`` tool is reserved for ``NodeType.EVALUATION`` nodes
    in autoapprove mode. In HITL mode, human feedback replaces AI
    evaluation, so the tool is hidden from all node types.
    """
    if node.type == NodeType.EVALUATION:
        hidden = set(_MUTATING_BUILTIN_TOOLS)
        hidden.update(_COMMUNICATION_BUILTIN_TOOLS)
        hidden.update(_CHECKPOINT_BUILTIN_TOOLS)
        if evaluate_mode == "hitl":
            hidden.add("evaluation")
        return hidden
    hidden = {"evaluation"}
    if node.type == NodeType.INTENTION:
        hidden.update(_MUTATING_BUILTIN_TOOLS)
        hidden.update(_COMMUNICATION_BUILTIN_TOOLS)
        hidden.update(_CHECKPOINT_BUILTIN_TOOLS)
    if node.type == NodeType.RESULT:
        hidden.update(_MUTATING_BUILTIN_TOOLS)
        hidden.update(_COMMUNICATION_BUILTIN_TOOLS)
        hidden.update(_CHECKPOINT_BUILTIN_TOOLS)
    return hidden
