"""Workspace management models — Catalog, CRUD request/response bodies, PatternEntry."""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, Field, field_validator

from intent_claw.models.execution import PatternDefaultEvaluateConfig
from intent_claw.models.ingress import ChannelBinding
from intent_claw.models.types import JsonObject


# ── Resource binding (unified storage) ──────────────────────────────

class ResourceType(StrEnum):
    SKILL = "skill"
    PATTERN = "pattern"
    CONNECTOR = "connector"
    TASK = "task"
    PROMPT = "prompt"
    MEMORY = "memory"

    @property
    def field_name(self) -> str:
        match self:
            case ResourceType.SKILL:
                return "skills"
            case ResourceType.PATTERN:
                return "patterns"
            case ResourceType.CONNECTOR:
                return "connectors"
            case ResourceType.TASK:
                return "tasks"
            case ResourceType.PROMPT:
                return "prompts"
            case ResourceType.MEMORY:
                return "memories"
        raise AssertionError(f"Unhandled resource type: {self!r}")

    @classmethod
    def from_field_name(cls, field_name: str) -> ResourceType | None:
        for resource_type in cls:
            if resource_type.field_name == field_name:
                return resource_type
        return None

    @classmethod
    def field_names(cls) -> tuple[str, ...]:
        return tuple(resource_type.field_name for resource_type in cls)

    @classmethod
    def legacy_selection_field_names(cls) -> tuple[str, ...]:
        return (
            cls.TASK.field_name,
            cls.PROMPT.field_name,
        )


class ResourceBinding(BaseModel):
    """One resource attached to a workspace."""

    resource_type: ResourceType
    name: str


class ResourceBindingSet(BaseModel):
    """Complete set of resource bindings for a workspace.

    Replaces both the per-kind DB columns (patterns/skills/tools/connectors)
    and the .resource-selection.json file (tasks/prompts).
    """

    bindings: list[ResourceBinding] = Field(default_factory=list)

    def names_by_type(self, resource_type: ResourceType) -> list[str]:
        """Return deduplicated names for a given resource type."""
        seen: set[str] = set()
        result: list[str] = []
        for b in self.bindings:
            if b.resource_type == resource_type and b.name not in seen:
                seen.add(b.name)
                result.append(b.name)
        return result

    def as_dict(self) -> dict[str, list[str]]:
        """Return {skills: [...], patterns: [...], ...} with plural keys."""
        return {
            resource_type.field_name: self.names_by_type(resource_type)
            for resource_type in ResourceType
        }

    def set_type(self, resource_type: ResourceType, names: list[str]) -> None:
        """Replace all bindings of a given type with new names."""
        self.bindings = [b for b in self.bindings if b.resource_type != resource_type]
        seen: set[str] = set()
        for name in names:
            n = name.strip()
            if n and n not in seen:
                seen.add(n)
                self.bindings.append(ResourceBinding(resource_type=resource_type, name=n))

    @classmethod
    def from_dict(cls, d: dict[str, list[str]]) -> ResourceBindingSet:
        """Build from a plain `{skills: [...], patterns: [...]}` mapping."""
        bindings: list[ResourceBinding] = []
        for plural_key, names in d.items():
            resource_type = ResourceType.from_field_name(plural_key)
            if resource_type is None or not isinstance(names, list):
                continue
            seen: set[str] = set()
            for name in names:
                if isinstance(name, str):
                    n = name.strip()
                    if n and n not in seen:
                        seen.add(n)
                        bindings.append(ResourceBinding(resource_type=resource_type, name=n))
        return cls(bindings=bindings)


# ── Catalog models ──────────────────────────────────────────────────


class CatalogItem(BaseModel):
    """Generic catalog entry for patterns, connectors, prompts, etc."""

    name: str
    description: str = ""
    tags: list[str] = Field(default_factory=list)


class CatalogSkill(BaseModel):
    name: str
    description: str = ""
    always: bool = False


class CatalogTool(BaseModel):
    namespace: str
    toolset: str
    name: str
    description: str = ""


class Catalog(BaseModel):
    patterns: list[CatalogItem] = Field(default_factory=list)
    skills: list[CatalogSkill] = Field(default_factory=list)
    tools: list[CatalogTool] = Field(default_factory=list)
    connectors: list[CatalogItem] = Field(default_factory=list)
    tasks: list[CatalogItem] = Field(default_factory=list)
    prompts: list[CatalogItem] = Field(default_factory=list)
    memories: list[CatalogItem] = Field(default_factory=list)


class WorkspaceTemplateResources(BaseModel):
    skills: list[str] = Field(default_factory=list)
    patterns: list[str] = Field(default_factory=list)
    connectors: list[str] = Field(default_factory=list)
    tasks: list[str] = Field(default_factory=list)
    prompts: list[str] = Field(default_factory=list)
    memories: list[str] = Field(default_factory=list)

    @field_validator(
        "skills",
        "patterns",
        "connectors",
        "tasks",
        "prompts",
        "memories",
        mode="before",
    )
    @classmethod
    def _normalize_resource_names(cls, value: object) -> list[str]:
        if value is None:
            return []
        if not isinstance(value, list):
            raise TypeError("template resources must be lists")

        normalized: list[str] = []
        for item in value:
            if not isinstance(item, str):
                raise TypeError("template resource names must be strings")
            name = item.strip()
            if name and name not in normalized:
                normalized.append(name)
        return normalized

    def to_binding_set(self) -> ResourceBindingSet:
        """Convert to a ResourceBindingSet."""
        return ResourceBindingSet.from_dict(self.resource_dict())

    def resource_dict(self) -> dict[str, list[str]]:
        return {
            field_name: list(getattr(self, field_name))
            for field_name in ResourceType.field_names()
        }


class WorkspaceSandboxSpec(BaseModel):
    """Template-level sandbox preference for workspace runtime startup."""

    enabled: bool = False
    image: str = ""


class WorkspaceTemplateBody(BaseModel):
    description: str = ""
    toolsets: list[str] = Field(default_factory=list)
    resources: WorkspaceTemplateResources = Field(default_factory=WorkspaceTemplateResources)
    sandbox: WorkspaceSandboxSpec = Field(default_factory=WorkspaceSandboxSpec)
    source: str = ""


class WorkspaceTemplateDefinition(WorkspaceTemplateBody):
    name: str


# ── Workspace config (API body) ────────────────────────────────────


class WorkspaceConfig(BaseModel):
    """Shared workspace configuration fields. Used by Create and Info."""

    name: str
    description: str = ""
    project_root: str = ""
    template: str = ""
    executor: str = ""  # named executor from config.executors; empty = use default
    patterns: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    connectors: list[str] = Field(default_factory=list)
    tasks: list[str] = Field(default_factory=list)
    prompts: list[str] = Field(default_factory=list)
    memories: list[str] = Field(default_factory=list)
    channels: list[JsonObject] = Field(default_factory=list)
    bindings: list[ChannelBinding] = Field(default_factory=list)

    def resource_dict(self) -> dict[str, list[str]]:
        return {
            field_name: list(getattr(self, field_name))
            for field_name in ResourceType.field_names()
        }


class WorkspaceCreate(WorkspaceConfig):
    sandbox: WorkspaceSandboxSpec | None = None


class WorkspaceUpdate(BaseModel):
    description: str | None = None
    project_root: str | None = None
    template: str | None = None
    executor: str | None = None  # named executor from config.executors
    patterns: list[str] | None = None
    skills: list[str] | None = None
    connectors: list[str] | None = None
    tasks: list[str] | None = None
    prompts: list[str] | None = None
    memories: list[str] | None = None
    channels: list[JsonObject] | None = None
    bindings: list[ChannelBinding] | None = None
    sandbox: WorkspaceSandboxSpec | None = None
    enabled: bool | None = None


class WorkspaceInfo(WorkspaceConfig):
    sandbox: WorkspaceSandboxSpec = Field(default_factory=WorkspaceSandboxSpec)
    enabled: bool = False
    created_at: str = ""
    updated_at: str = ""


# ── Status ──────────────────────────────────────────────────────────


class WorkspaceStatus(BaseModel):
    name: str
    enabled: bool = False
    loop_running: bool = False
    cron_job_ids: list[str] = Field(default_factory=list)
    event_subscriptions_active: bool = False
    mcp_healthy: bool | None = None
    mcp_error: str | None = None
    runtime: "WorkspaceRuntimeState | None" = None


class WorkspaceRuntimeMode(StrEnum):
    GATEWAY = "gateway"
    IOA = "ioa"
    WORKSPACE_RUNTIME = "workspace-runtime"
    WORKER = "worker"


class WorkspaceRuntimeState(BaseModel):
    mode: WorkspaceRuntimeMode
    host: str = ""
    port: int | None = None
    pid: int
    started_at: str


# ── Pattern entry ───────────────────────────────────────────────────


class PatternEntry(BaseModel):
    name: str
    description: str
    path: Path
    default_evaluate: PatternDefaultEvaluateConfig = Field(
        default_factory=PatternDefaultEvaluateConfig,
    )
