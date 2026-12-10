"""Task data models — task-centric execution definitions."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from intent_claw.models.checkpoint import Checkpoint
from intent_claw.models.execution import ContextMode, ExecutorSpec
from intent_claw.models.route import RouteCreate, RouteInfo
from intent_claw.models.types import JsonObject
from intent_claw.task.resource_refs import DEFAULT_EVALUATE_MODE, EvaluateMode

from intent_claw.models.db import TaskRecord as TaskRecord


# ── Enums ────────────────────────────────────────────────────────────


class TaskStatus(StrEnum):
    IDLE = "idle"
    RUNNING = "running"
    HITL = "hitl"


class PoolLifecycleState(StrEnum):
    RUNNING = "running"
    DRAINING = "draining"
    ABORTING = "aborting"
    STOPPED = "stopped"


# ── Task config (shared fields) ─────────────────────────────────────


class TaskConfig(BaseModel):
    """Editable task configuration. Shared across Create / Info."""

    name: str
    description: str = ""
    task_md: str = ""
    session_mode: str = "new"
    session_id_override: str = ""
    executor: ExecutorSpec = Field(default_factory=ExecutorSpec)
    pattern: str = "ralphloop"
    max_steps: int = 0
    context_mode: ContextMode = "continuous"
    node_context: dict[str, list[str]] = Field(default_factory=dict)
    tools: list[str] = Field(default_factory=list)
    default_evaluate_mode: EvaluateMode = DEFAULT_EVALUATE_MODE
    default_evaluate_resources: list[str] = Field(default_factory=list)
    node_evaluate_modes: dict[str, EvaluateMode] = Field(default_factory=dict)
    node_evaluate_resources: dict[str, list[str]] = Field(default_factory=dict)
    publish_outbound: bool = True
    cron_expr: str = ""
    enabled: bool = True


# ── Request models ───────────────────────────────────────────────────


class TaskCreate(TaskConfig):
    """POST /workspaces/{name}/tasks"""

    model_config = ConfigDict(extra="forbid")

    routes: list[RouteCreate] = Field(default_factory=list)


class TaskUpdate(BaseModel):
    """PUT /workspaces/{name}/tasks/{id} — all fields optional."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    description: str | None = None
    task_md: str | None = None
    session_mode: str | None = None
    session_id_override: str | None = None
    executor: ExecutorSpec | None = None
    pattern: str | None = None
    max_steps: int | None = None
    context_mode: ContextMode | None = None
    node_context: dict[str, list[str]] | None = None
    tools: list[str] | None = None
    default_evaluate_mode: EvaluateMode | None = None
    default_evaluate_resources: list[str] | None = None
    node_evaluate_modes: dict[str, EvaluateMode] | None = None
    node_evaluate_resources: dict[str, list[str]] | None = None
    publish_outbound: bool | None = None
    cron_expr: str | None = None
    enabled: bool | None = None


class TaskRunRequest(BaseModel):
    """POST /workspaces/{name}/tasks/{id}/run"""

    model_config = ConfigDict(extra="forbid")

    source_data: str = ""
    skills: list[str] = Field(default_factory=list)
    executor: ExecutorSpec = Field(default_factory=ExecutorSpec)
    metadata: JsonObject = Field(default_factory=dict)


class PoolSubmitRequest(BaseModel):
    """POST /workspaces/{name}/pool/items"""

    model_config = ConfigDict(extra="forbid")

    task_name: str = ""
    source_data: str = ""
    priority: int = 0


# ── Response / domain models ────────────────────────────────────────


class TaskInfo(TaskConfig):
    """Full task state returned by GET endpoints."""

    id: str
    workspace: str = ""
    task_dir: str = ""
    status: TaskStatus = TaskStatus.IDLE
    active_session_id: str | None = None
    pending_checkpoints: int = 0
    last_run_at: str | None = None
    run_count: int = 0
    error_count: int = 0
    last_error: str | None = None
    created_at: str = ""
    updated_at: str = ""
    routes: list[RouteInfo] = Field(default_factory=list)


class TaskRunResponse(BaseModel):
    """Response for POST /workspaces/{name}/tasks/{id}/run"""

    session_id: str
    detail: str = ""


class PoolItemInfo(BaseModel):
    """Single worker pool item — maps to a session execution."""

    model_config = ConfigDict(extra="forbid")

    item_id: str
    task_id: str
    task_name: str
    status: str  # SessionStatus value — import-free to avoid circular dep
    priority: int = 0
    source_data: str = ""
    session_id: str = ""
    error: str = ""
    submitted_at: str = ""
    started_at: str = ""
    completed_at: str = ""


class PoolStatusResponse(BaseModel):
    """GET /workspaces/{name}/pool/status"""

    model_config = ConfigDict(extra="forbid")

    state: PoolLifecycleState
    max_concurrent: int
    active: int
    pending: int
    suspended: int = 0
    completed: int
    failed: int
    available: int
    total_submitted: int


class TaskSessionInfo(BaseModel):
    """Session summary linked to a task."""

    session_id: str
    status: str = ""  # SessionStatus value — import-free to avoid circular dep
    trigger: str = ""
    created_at: str = ""
    checkpoints: list[Checkpoint] = Field(default_factory=list)
