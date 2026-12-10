"""Centralised lazy exports for intent_claw models.

Uses __getattr__ for lazy loading to avoid circular imports between
models → connector → ingress → models chains.
"""

from __future__ import annotations

from importlib import import_module

# Registry: name → module path (grouped by submodule for readability)
_EXPORTS: dict[str, str] = {
    # ── shared types ──
    "JsonList": "intent_claw.models.types",
    "JsonObject": "intent_claw.models.types",
    "JsonScalar": "intent_claw.models.types",
    "JsonValue": "intent_claw.models.types",
    # ── db models ──
    "db": "intent_claw.models.db",
    "TaskRecord": "intent_claw.models.db",
    "RouteRule": "intent_claw.models.db",
    "ConnectorJobRecord": "intent_claw.models.db",
    "ConnectorCursorRecord": "intent_claw.models.db",
    "CronJob": "intent_claw.models.db",
    "WorkspaceRecord": "intent_claw.models.db",
    "ResourceRecord": "intent_claw.models.db",
    "SessionRecord": "intent_claw.models.db",
    # ── ingress ──
    "SourceConfig": "intent_claw.models.ingress",
    # ── execution ──
    "ExecutionRequest": "intent_claw.models.execution",
    "ExecutorSpec": "intent_claw.models.execution",
    # ── connector ──
    "ConnectorConfig": "intent_claw.models.connector",
    "ConnectorEvent": "intent_claw.models.connector",
    "ConnectorInfo": "intent_claw.models.connector",
    "ConnectorJob": "intent_claw.models.connector",
    "ConnectorJobCompleteEvent": "intent_claw.models.connector",
    "ConnectorJobProgressEvent": "intent_claw.models.connector",
    "ConnectorJobStartEvent": "intent_claw.models.connector",
    "EventResult": "intent_claw.models.connector",
    "JobInfo": "intent_claw.models.connector",
    "JobStatus": "intent_claw.models.connector",
    # ── api ──
    "MutationResult": "intent_claw.models.api",
    "ChannelConfigResponse": "intent_claw.models.api",
    "JobResultsResponse": "intent_claw.models.api",
    "ResourceContentResponse": "intent_claw.models.api",
    # ── workspace ──
    "Catalog": "intent_claw.models.workspace",
    "CatalogItem": "intent_claw.models.workspace",
    "CatalogSkill": "intent_claw.models.workspace",
    "CatalogTool": "intent_claw.models.workspace",
    "PatternEntry": "intent_claw.models.workspace",
    "WorkspaceTemplateBody": "intent_claw.models.workspace",
    "WorkspaceTemplateDefinition": "intent_claw.models.workspace",
    "WorkspaceTemplateResources": "intent_claw.models.workspace",
    "WorkspaceCreate": "intent_claw.models.workspace",
    "WorkspaceInfo": "intent_claw.models.workspace",
    "WorkspaceStatus": "intent_claw.models.workspace",
    "WorkspaceUpdate": "intent_claw.models.workspace",
    # ── hooks ──
    "HookAction": "intent_claw.models.hooks",
    "HookEntry": "intent_claw.models.hooks",
    "HookEvent": "intent_claw.models.hooks",
    "HookResult": "intent_claw.models.hooks",
    "MODIFYING_EVENTS": "intent_claw.models.hooks",
    # ── gateway/runtime ──
    "CronJobInfo": "intent_claw.models.gateway",
    "AppDependencies": "intent_claw.models.runtime",
    "BootstrapWorkspaceContext": "intent_claw.models.runtime",
    "PlatformContext": "intent_claw.models.runtime",
    "RequestContext": "intent_claw.models.runtime",
    # ── session ──
    "MessageDict": "intent_claw.models.session",
    "Session": "intent_claw.models.session",
    "SessionStatus": "intent_claw.models.session",
    # ── memory ──
    "MemoryCategory": "intent_claw.models.memory",
    "MemoryEntry": "intent_claw.models.memory",
    # ── sandbox ──
    "ExecResult": "intent_claw.models.sandbox",
    "SandboxConfig": "intent_claw.models.sandbox",
    "WorkspaceMount": "intent_claw.models.sandbox",
    # ── task ──
    "TaskConfig": "intent_claw.models.task",
    "TaskInfo": "intent_claw.models.task",
    "TaskStatus": "intent_claw.models.task",
}

__all__ = list(_EXPORTS)


def __getattr__(name: str) -> object:
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = import_module(module_name)
    return getattr(module, name)
