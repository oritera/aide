"""Unified execution models for intent_claw."""

from __future__ import annotations

import json
from typing import Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator, model_validator

from intent_claw.models.binding import BindingMeta
from intent_claw.models.ioa_context import IOARequestContext
from intent_claw.models.types import JsonObject
from intent_core.models.checkpoint import Checkpoint
from intent_core.models.types import ToolPolicy
from intent_claw.task.resource_refs import (
    DEFAULT_EVALUATE_MODE,
    EvaluateMode,
    normalize_evaluate_mode,
    normalize_task_resource_list,
)


ContextMode = Literal["continuous", "isolated"]
IngressKind = Literal["channel", "connector", "internal"]
InteractionMode = Literal["task", "chat"]
RuntimeLocation = Literal["auto", "local", "sandbox"]
InstanceScope = Literal["session", "request"]
ConcurrencyMode = Literal["serialized", "parallel"]
NotebookMode = Literal["session", "explicit", "off"]
ExecutorMode = Literal["inherit", "default", "named"]


def _normalize_string_list(value: object) -> list[str]:
    return normalize_task_resource_list(value)


class ExecutorSpec(BaseModel):
    """Typed executor selection passed across task/request/runtime boundaries."""

    model_config = ConfigDict(extra="forbid")

    mode: ExecutorMode = "inherit"
    name: str | None = None
    model: str | None = None
    reasoning_effort: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _coerce_executor_input(cls, value: object) -> object:
        if value is None or value == "":
            return {}
        if isinstance(value, dict):
            payload = dict(value)
            if "mode" not in payload:
                name = payload.get("name")
                payload["mode"] = "named" if isinstance(name, str) and name.strip() else "inherit"
            return payload
        if isinstance(value, str):
            return cls._parse_storage_string(value)
        return value

    @staticmethod
    def _parse_storage_string(raw: str) -> dict:
        """Parse a storage/YAML string into dict for model construction."""
        candidate = raw.strip()
        if not candidate:
            return {}
        if candidate.startswith("{"):
            try:
                parsed = json.loads(candidate)
            except json.JSONDecodeError:
                parsed = None
            if isinstance(parsed, dict):
                return parsed
        if candidate == "default":
            return {"mode": "default"}
        return {"mode": "named", "name": candidate}

    @classmethod
    def from_storage(cls, raw: str) -> "ExecutorSpec":
        """Construct from DB storage string (compact name, 'default', or JSON)."""
        return cls.model_validate(cls._parse_storage_string(raw))

    @model_validator(mode="after")
    def _normalize_fields(self) -> "ExecutorSpec":
        _strip = lambda s: s.strip() or None if s else None
        self.name = _strip(self.name) if self.mode == "named" else None
        self.model = _strip(self.model)
        self.reasoning_effort = _strip(self.reasoning_effort)

        if self.mode == "named" and self.name is None:
            raise ValueError("named executor spec requires a non-empty name")
        if self.mode == "inherit" and (self.model or self.reasoning_effort):
            raise ValueError("inherit executor spec cannot set model or reasoning_effort")
        return self

    @classmethod
    def inherit(cls) -> "ExecutorSpec":
        return cls()

    @classmethod
    def default(
        cls,
        *,
        model: str | None = None,
        reasoning_effort: str | None = None,
    ) -> "ExecutorSpec":
        return cls(mode="default", model=model, reasoning_effort=reasoning_effort)

    @classmethod
    def named(
        cls,
        name: str,
        *,
        model: str | None = None,
        reasoning_effort: str | None = None,
    ) -> "ExecutorSpec":
        return cls(
            mode="named",
            name=name,
            model=model,
            reasoning_effort=reasoning_effort,
        )

    def is_inherit(self) -> bool:
        return self.mode == "inherit"

    def is_default(self) -> bool:
        return self.mode == "default"

    def is_named(self) -> bool:
        return self.mode == "named"

    def is_explicit(self) -> bool:
        return not self.is_inherit()

    def compact_value(self) -> str:
        if self.is_named():
            return self.name or ""
        if self.is_default():
            return "default"
        return ""

    def display_value(self) -> str:
        if self.is_named():
            return self.name or "inherit"
        return self.mode

    def storage_value(self) -> str:
        if not self.model and not self.reasoning_effort:
            return self.compact_value()
        return json.dumps(
            self.model_dump(mode="json", exclude_none=True),
            ensure_ascii=False,
            sort_keys=True,
        )

    def frontmatter_value(self) -> object | None:
        if self.is_inherit():
            return None
        if not self.model and not self.reasoning_effort:
            return self.compact_value()
        return self.model_dump(mode="json", exclude_none=True)

    def resolved(self, fallback: "ExecutorSpec | None" = None) -> "ExecutorSpec":
        if self.is_explicit():
            return self
        if fallback is not None and fallback.is_explicit():
            return fallback
        return ExecutorSpec.default()


class PatternDefaultEvaluateConfig(BaseModel):
    """Pattern-owned default evaluator configuration."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    mode: EvaluateMode = DEFAULT_EVALUATE_MODE
    resources: list[str] = Field(default_factory=list)
    prompts: list[str] = Field(
        default_factory=list,
        validation_alias=AliasChoices("prompts", "prompt"),
    )
    skills: list[str] = Field(
        default_factory=list,
        validation_alias=AliasChoices("skills", "skill"),
    )

    @field_validator("mode", mode="before")
    @classmethod
    def _normalize_mode(cls, value: object) -> EvaluateMode:
        return normalize_evaluate_mode(value)

    @field_validator("resources", "prompts", "skills", mode="before")
    @classmethod
    def _normalize_resources(cls, value: object) -> list[str]:
        return _normalize_string_list(value)

    def resource_refs(self) -> list[str]:
        refs = list(self.resources)
        refs.extend(f"prompt:{name}" for name in self.prompts)
        refs.extend(f"skill:{name}" for name in self.skills)
        return normalize_task_resource_list(refs)


class PatternExecutionSpec(BaseModel):
    """Unified pattern-backed execution contract for both tasks and direct runs."""

    model_config = ConfigDict(extra="forbid")

    pattern: str = "ralphloop"
    task_md: str = ""
    max_steps: int = 0
    context_mode: ContextMode = "continuous"
    runtime_location: RuntimeLocation = "auto"
    instance_scope: InstanceScope = "session"
    concurrency_mode: ConcurrencyMode = "serialized"
    notebook_mode: NotebookMode = "session"
    node_context: dict[str, list[str]] = Field(default_factory=dict)
    tools: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    default_evaluate_mode: EvaluateMode | None = None
    default_evaluate_resources: list[str] | None = None
    node_evaluate_modes: dict[str, EvaluateMode] = Field(default_factory=dict)
    node_evaluate_resources: dict[str, list[str]] = Field(default_factory=dict)
    task_id: str = ""
    task_name: str = ""

    @field_validator("default_evaluate_mode", mode="before")
    @classmethod
    def _normalize_default_mode(
        cls, value: object,
    ) -> EvaluateMode | None:
        if value is None:
            return None
        return normalize_evaluate_mode(value)

    @field_validator("tools", "skills", mode="before")
    @classmethod
    def _normalize_named_resources(cls, value: object) -> list[str]:
        return _normalize_string_list(value)

    @field_validator("default_evaluate_resources", mode="before")
    @classmethod
    def _normalize_default_resources(
        cls, value: object,
    ) -> list[str] | None:
        if value is None:
            return None
        return _normalize_string_list(value)


class ExecutionRequest(BaseModel):
    """The single execution envelope used by all ingress paths.

    This is a pure routing signal. Checkpoint resume uses the typed
    ``checkpoint_resume`` mechanism envelope; checkpoint message content stays
    semantic.

    ``metadata`` is for truly ad-hoc pass-through only (sender_id, media, etc.).
    Well-known routing/scheduling fields are typed below.
    """

    model_config = ConfigDict(extra="forbid")

    source: str = ""
    ingress_kind: IngressKind = "channel"
    interaction_mode: InteractionMode = "task"
    channel: str
    session_id: str
    content: str
    publish_outbound: bool = False
    allow_delegation: bool = True
    task_id: str = ""
    binding: BindingMeta = Field(default_factory=BindingMeta)
    execution: PatternExecutionSpec | None = None
    executor: ExecutorSpec = Field(default_factory=ExecutorSpec)
    parent_executor: ExecutorSpec = Field(default_factory=ExecutorSpec)
    checkpoint_resume: Checkpoint | None = None
    ioa: IOARequestContext = Field(default_factory=IOARequestContext)

    # Typed routing/scheduling fields (promoted from metadata)
    trigger: str = ""
    resume_from_session: str = ""
    parent_session_id: str = ""
    resolved_task_session_id: str = ""
    ingress_session_id: str = ""
    workspace_name: str = ""
    task_name: str = ""
    task_pattern: str = ""

    # Ad-hoc pass-through only (sender_id, media, subagent_*, etc.)
    metadata: JsonObject = Field(default_factory=dict)

    @property
    def source_name(self) -> str:
        """Canonical source identifier for route matching.

        Connectors use ``source`` (the connector name);
        channels and internal requests use ``channel``.
        """
        return self.source if self.ingress_kind == "connector" else self.channel


_EXECUTION_METADATA_RESERVED_KEYS = frozenset(
    key for key in ExecutionRequest.model_fields if key != "metadata"
)


def strip_execution_metadata(metadata: JsonObject | None) -> JsonObject:
    payload = dict(metadata or {})
    if not payload:
        return {}
    return {
        key: value
        for key, value in payload.items()
        if key not in _EXECUTION_METADATA_RESERVED_KEYS
    }
