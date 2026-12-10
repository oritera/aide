"""Shared JSONL loaders for tracing event records."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from intent_core.tracing.models import EventRecord, ParseError, string_value


class JsonlLine(BaseModel):
    """One physical JSONL line with enough context to report parse errors."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    line_number: int
    raw: str

    def is_blank(self) -> bool:
        return not self.raw.strip()

    def parse_error(self, error: str) -> ParseError:
        return ParseError(line=self.line_number, error=error, raw=self.raw[:200])


class EventRecordPayload(EventRecord):
    """JSON object shape accepted as a canonical tracing event record."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        populate_by_name=True,
        strict=True,
    )

    record_type: Literal["event"] = Field(default="event", alias="_type")

    def to_event_record(self, *, default_session_id: str = "") -> EventRecord:
        """Build the runtime event record represented by this JSONL payload."""
        return EventRecord(
            event_type=self.event_type,
            session_id=self.session_id or string_value(default_session_id) or None,
            timestamp=self.timestamp,
            data=dict(self.data),
        )

    @classmethod
    def from_event_record(cls, record: EventRecord) -> "EventRecordPayload":
        """Build the canonical JSONL payload for one event record."""
        event_record = EventRecord.model_validate(record)
        return cls(
            event_type=event_record.event_type,
            session_id=event_record.session_id,
            timestamp=event_record.timestamp,
            data=dict(event_record.data),
        )


class JsonlEventLoadResult(BaseModel):
    """Result of loading canonical tracing event records from JSONL."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    records: list[EventRecord] = Field(default_factory=list)
    errors: list[ParseError] = Field(default_factory=list)

    def as_tuple(self) -> tuple[list[EventRecord], list[ParseError]]:
        """Return list copies for legacy tuple-based call sites."""
        return list(self.records), list(self.errors)


def load_event_records(
    path: str | Path,
    *,
    missing_ok: bool = False,
    default_session_id: str = "",
) -> JsonlEventLoadResult:
    """Load tracing ``EventRecord`` values from a JSONL file.

    Malformed lines and unsupported record shapes are collected as parse
    errors instead of aborting the whole load.
    """
    context_file = Path(path)
    if not context_file.exists():
        if missing_ok:
            return JsonlEventLoadResult()
        raise FileNotFoundError(f"Context 文件不存在: {context_file}")

    records: list[EventRecord] = []
    errors: list[ParseError] = []

    for line in iter_jsonl_lines(context_file):
        if line.is_blank():
            continue
        try:
            records.append(parse_event_record_line(line, default_session_id=default_session_id))
        except ValidationError as exc:
            errors.append(line.parse_error(_validation_error_message(exc)))

    return JsonlEventLoadResult(records=records, errors=errors)


def serialize_event_record(record: EventRecord) -> str:
    """Serialize one event record as one canonical JSONL line without newline."""
    payload = EventRecordPayload.from_event_record(record)
    return payload.model_dump_json(
        by_alias=True,
        exclude_none=True,
        ensure_ascii=False,
    )


def append_event_record(path: str | Path, record: EventRecord) -> None:
    """Append one event record to a JSONL file."""
    event_path = Path(path)
    _ensure_parent_dir(event_path)
    _ensure_trailing_newline(event_path)
    try:
        with event_path.open("a", encoding="utf-8") as handle:
            handle.write(serialize_event_record(record) + "\n")
    except FileNotFoundError:
        _ensure_parent_dir(event_path)
        with event_path.open("a", encoding="utf-8") as handle:
            handle.write(serialize_event_record(record) + "\n")


def write_event_records(path: str | Path, records: list[EventRecord]) -> None:
    """Overwrite a JSONL file with canonical event records."""
    event_path = Path(path)
    _ensure_parent_dir(event_path)
    with event_path.open("w", encoding="utf-8") as handle:
        for record in records:
            handle.write(serialize_event_record(record) + "\n")


def iter_jsonl_lines(path: str | Path) -> Iterator[JsonlLine]:
    """Read a JSONL file into typed physical line records."""
    context_file = Path(path)
    with context_file.open("r", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, 1):
            yield JsonlLine(line_number=line_number, raw=line)


def parse_event_record_line(
    line: JsonlLine,
    *,
    default_session_id: str = "",
) -> EventRecord:
    """Deserialize one JSONL line as an ``EventRecord``."""
    payload = EventRecordPayload.model_validate_json(line.raw)
    return payload.to_event_record(default_session_id=default_session_id)


def _validation_error_message(exc: ValidationError) -> str:
    messages: list[str] = []
    for error in exc.errors():
        message = error.get("msg")
        if isinstance(message, str) and message:
            messages.append(message)
    return "; ".join(messages) or str(exc)


def _ensure_parent_dir(path: Path) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except FileExistsError:
        if not path.parent.is_dir():
            raise


def _ensure_trailing_newline(path: Path) -> None:
    if not path.exists() or path.stat().st_size == 0:
        return
    with path.open("rb") as handle:
        handle.seek(-1, 2)
        if handle.read(1) in {b"\n", b"\r"}:
            return
    with path.open("a", encoding="utf-8") as writer:
        writer.write("\n")


__all__ = [
    "EventRecordPayload",
    "JsonlEventLoadResult",
    "JsonlLine",
    "append_event_record",
    "iter_jsonl_lines",
    "load_event_records",
    "parse_event_record_line",
    "serialize_event_record",
    "write_event_records",
]
