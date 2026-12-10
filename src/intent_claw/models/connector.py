"""Connector data models, job state, and EventBus event types."""

from typing import ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field

from intent_core.models.event import BaseEvent, EventType
from intent_claw.models.ingress import SourceConfig
from intent_claw.models.types import JsonObject


# ── User data models ──────────────────────────────────────────────────


class ConnectorEvent(BaseModel):
    """Single event produced by connector.fetch()."""

    model_config = ConfigDict(extra="forbid")

    content: str
    key: str = ""
    metadata: JsonObject = Field(default_factory=dict)
    updated_at: str = ""


class ConnectorConfig(SourceConfig):
    """Connector execution configuration — inherits from SourceConfig."""

    model_config = ConfigDict(extra="forbid")

    # Execution parameters
    mode: Literal["sequential", "parallel"] = "sequential"
    concurrency: int = 5
    timeout_per_event: int = 300
    retry: int = 0
    stop_on_failure: bool = False


# ── Job runtime state ─────────────────────────────────────────────────


from intent_claw.models.session import SessionStatus as JobStatus


class EventResult(BaseModel):
    """Execution result for a single event."""

    model_config = ConfigDict(extra="forbid")

    index: int
    key: str = ""
    status: Literal["success", "error", "skipped"] = "success"
    result: str = ""
    error: str | None = None
    duration_ms: int = 0


class ConnectorJob(BaseModel):
    """Job runtime state (maintained in-memory, persisted to store on completion)."""

    model_config = ConfigDict(extra="forbid")

    id: str
    connector_name: str
    status: JobStatus = JobStatus.PENDING
    trigger: Literal["manual", "scheduled"] = "manual"
    created_at: str = ""
    started_at: str | None = None
    completed_at: str | None = None
    total_events: int = 0
    completed_events: int = 0
    failed_events: int = 0
    results: list[EventResult] = Field(default_factory=list)
    error: str | None = None

    def to_info(self) -> 'JobInfo':
        return JobInfo(
            id=self.id,
            connector_name=self.connector_name,
            status=self.status.value,
            trigger=self.trigger,
            total_events=self.total_events,
            completed_events=self.completed_events,
            failed_events=self.failed_events,
            created_at=self.created_at,
            started_at=self.started_at,
            completed_at=self.completed_at,
            error=self.error,
        )


# ── API response models ──────────────────────────────────────────────


class ConnectorInfo(BaseModel):
    """Serialisable connector summary for API responses."""

    model_config = ConfigDict(extra="forbid")

    name: str
    description: str = ""
    enabled: bool = True
    mode: str = "sequential"

    @classmethod
    def from_config(cls, cfg: ConnectorConfig) -> 'ConnectorInfo':
        return cls(
            name=cfg.name,
            description=cfg.description,
            enabled=cfg.enabled,
            mode=cfg.mode,
        )


class JobInfo(BaseModel):
    """Serialisable job summary for API responses (shared by active + stored jobs)."""

    model_config = ConfigDict(extra="forbid")

    id: str
    connector_name: str
    status: str
    trigger: str
    total_events: int = 0
    completed_events: int = 0
    failed_events: int = 0
    created_at: str = ""
    started_at: str | None = None
    completed_at: str | None = None
    error: str | None = None


# ── EventBus observability events ─────────────────────────────────────


class ConnectorJobStartEvent(BaseEvent):
    event_type: ClassVar[EventType] = EventType.RUNTIME
    job_id: str
    connector_name: str
    total_events: int


class ConnectorJobProgressEvent(BaseEvent):
    event_type: ClassVar[EventType] = EventType.RUNTIME
    job_id: str
    completed: int
    total: int
    failed: int


class ConnectorJobCompleteEvent(BaseEvent):
    event_type: ClassVar[EventType] = EventType.RUNTIME
    job_id: str
    connector_name: str
    status: str
    total: int
    succeeded: int
    failed: int
    duration_ms: int
