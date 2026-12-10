"""Typed tracing record models shared by recorder and session persistence."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator

JsonMap = dict[str, JsonValue]


class EventRecord(BaseModel):
    """Serialized event record stored in jsonl."""

    model_config = ConfigDict(extra="forbid", strict=True)

    event_type: str
    session_id: str | None = None
    timestamp: str | None = None
    data: JsonMap = Field(default_factory=dict)

    @field_validator("event_type")
    @classmethod
    def _event_type_must_be_present(cls, value: str) -> str:
        event_type = value.strip()
        if not event_type:
            raise ValueError("event_type is required")
        return event_type

    @field_validator("session_id", "timestamp", mode="before")
    @classmethod
    def _optional_string(cls, value: object) -> str | None:
        return value if isinstance(value, str) and value else None

    @field_validator("data", mode="before")
    @classmethod
    def _data_must_be_object(cls, value: object) -> JsonMap:
        if value is None:
            return {}
        if not isinstance(value, dict):
            raise ValueError("data must be a JSON object")
        return {str(key): item for key, item in value.items()}


class ParseError(BaseModel):
    """JSONL parse error."""

    model_config = ConfigDict(extra="forbid", strict=True)

    line: int
    error: str
    raw: str


# ── Protocols ────────────────────────────────────────────────────────


def safe_session_name(value: str) -> str:
    """Convert a session_id to a safe filename stem."""
    normalized = value.replace("\\", "_").replace(":", "_")
    return normalized or "session"


@runtime_checkable
class RecordSink(Protocol):
    """Event consumer interface. Recorder dispatches to registered sinks."""

    def on_record(
        self,
        session_id: str,
        event_record: EventRecord,
        *,
        event: object,
    ) -> None: ...


@runtime_checkable
class EventSink(Protocol):
    """JSONL session persistence interface (satisfied by SessionManager)."""

    def append_event(self, session_id: str, record: EventRecord) -> None: ...

    def read_event_records(self, session_id: str) -> list[EventRecord]: ...


# ── Shared helpers ──────────────────────────────────────────────────


def string_value(value: object) -> str:
    """Return *value* if it is a non-empty string, else ``""``."""
    return value if isinstance(value, str) else ""
