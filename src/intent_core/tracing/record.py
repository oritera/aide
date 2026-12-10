"""Recorder — sink-based event recording and parsing utilities."""

from __future__ import annotations

import logging
import uuid
from datetime import datetime
from pathlib import Path
from typing import Iterator

from intent_core.aop.event_pb2 import Event as AOPEvent
from google.protobuf.json_format import MessageToDict

from intent_config.paths import AIDE_WORKSPACE_DIRNAME
from pydantic import BaseModel, ConfigDict, Field, SkipValidation

from intent_core.models.event import BaseEvent, EventType
from intent_core.models.types import RuntimeMap
from intent_core.runtime.event import EventBusLike
from intent_core.tracing.models import (
    EventRecord,
    ParseError,
    RecordSink,
    safe_session_name,
)
from intent_core.tracing.jsonl import append_event_record, load_event_records

log = logging.getLogger(__name__)


class Recorder(BaseModel):
    """EventBus subscriber + sink dispatcher.

    Subscribes to an EventBus, filters events by metadata,
    and dispatches EventRecords to registered sinks.

    Callers provide sinks explicitly. For JSONL persistence,
    construct a JournalSink and pass it in ``sinks``.
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    session_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    graph_name: str = Field(...)
    started_at: str = Field(default_factory=lambda: datetime.now().isoformat())
    context_file: Path | None = Field(default=None)
    base_dir: Path | None = Field(default=None)
    metadata: RuntimeMap = Field(default_factory=dict)
    event_bus: SkipValidation[EventBusLike | None] = Field(default=None, exclude=True)
    sinks: SkipValidation[list[RecordSink]] = Field(default_factory=list, exclude=True)
    context_bus: SkipValidation[object | None] = Field(default=None, exclude=True)
    session_manager: SkipValidation[object | None] = Field(default=None, exclude=True)
    _recording: bool = False

    def model_post_init(self, __context: object) -> None:
        # Derive context_file from base_dir or graph_name
        if self.context_file is not None:
            return

        if self.base_dir is not None:
            self.context_file = (
                self.base_dir / f"{safe_session_name(self.session_id)}.jsonl"
            )
            return

        timestamp = datetime.now().strftime("%Y%m%d%H%M")
        context_dir = Path(AIDE_WORKSPACE_DIRNAME) / self.graph_name

        index = 1
        if context_dir.exists():
            for path in context_dir.glob("*.jsonl"):
                stem = path.stem
                if "-" not in stem:
                    continue
                suffix = stem.rsplit("-", 1)[-1]
                try:
                    idx = int(suffix)
                except ValueError:
                    continue
                if idx >= index:
                    index = idx + 1

        self.context_file = context_dir / f"{timestamp}-{index}.jsonl"

    def attach(self, event_bus: EventBusLike) -> None:
        self.event_bus = event_bus

    def start(self) -> None:
        event_bus = self.event_bus
        if self._recording or event_bus is None:
            return
        event_bus.subscribe_all(self._on_event)
        self._recording = True

    def stop(self) -> None:
        event_bus = self.event_bus
        if not self._recording or event_bus is None:
            return
        event_bus.unsubscribe_all(self._on_event)
        self._recording = False

    def record(self, event: BaseModel) -> None:
        """Create EventRecord and dispatch to all sinks."""
        try:
            data = event.model_dump(mode="json")
        except Exception:
            # Serialization can fail when tool returns contain non-serializable
            # objects (e.g. unawaited coroutines).  Fall back to a safe repr.
            data = {"_serialization_error": True, "event_repr": repr(event)[:500]}
            log.debug(
                "Event serialization failed for %s", type(event).__name__, exc_info=True
            )
        event_record = EventRecord(
            event_type=type(event).__name__,
            session_id=self.session_id,
            timestamp=datetime.now().isoformat(),
            data=data,
        )
        self._dispatch(event_record, event=event)

    def _dispatch(self, event_record: EventRecord, *, event: object) -> None:
        """Dispatch a serialized event through this recorder's sinks."""
        for sink in self.sinks:
            try:
                sink.on_record(self.session_id, event_record, event=event)
            except Exception:
                log.warning(
                    "Sink %s failed for session=%s event=%s",
                    type(sink).__name__,
                    self.session_id,
                    event_record.event_type,
                    exc_info=True,
                )
        if not self.sinks and self.context_file is not None:
            append_event_record(self.context_file, event_record)

    def load_events(self) -> Iterator[EventRecord]:
        """Load events from the first JournalSink or context file."""
        from intent_core.tracing.journal import JournalSink

        for sink in self.sinks:
            if isinstance(sink, JournalSink):
                events = sink.load_events(self.session_id)
                if events:
                    return iter(events)

        context_file = self.context_file
        if context_file is None or not context_file.exists():
            return iter(())
        events, _ = self.parse_events(context_file)
        return iter(events)

    @staticmethod
    def parse_events(context_file: Path) -> tuple[list[EventRecord], list[ParseError]]:
        """Compatibility wrapper for the shared core JSONL event loader."""
        return load_event_records(context_file).as_tuple()

    def _on_event(self, event: object) -> None:
        if isinstance(event, AOPEvent):
            self._record_aop(event)
            return
        if not isinstance(event, BaseEvent):
            return
        if event.event_type not in (EventType.RUNTIME, EventType.AGENT):
            return
        if self._is_streaming_only(event):
            return
        if not self._matches_request(event):
            return
        self.record(event)

    def _record_aop(self, event: AOPEvent) -> None:
        if not event.session_id:
            return

        timestamp = (
            event.emitted_at.ToJsonString()
            if event.HasField("emitted_at")
            else datetime.now().isoformat()
        )
        event_record = EventRecord(
            event_type="AOPEvent",
            session_id=event.session_id,
            timestamp=timestamp,
            data=MessageToDict(event, preserving_proto_field_name=False),
        )

        # Execution-scoped recorders own the durable AOP journal for their
        # concrete session. They do not need Claw's side-band request context.
        if self.session_id:
            if event.session_id != self.session_id:
                return
            self._dispatch(event_record, event=event)
            return

        # Workspace-scoped recorders only maintain the BaseEvent index. AOP
        # protocol and worker ingress persist their events before publishing,
        # while GraphRunner owns execution-scoped AOP persistence above.

    @staticmethod
    def _is_streaming_only(event: BaseEvent) -> bool:
        if not getattr(type(event), "durable", True):
            return True
        from intent_core.models.events.channel import ClawOutboundEvent, OutboundKind

        if (
            isinstance(event, ClawOutboundEvent)
            and event.kind == OutboundKind.TEXT_DELTA
        ):
            return True
        return False

    def _matches_request(self, event: BaseEvent) -> bool:
        return self._matches_context(event.request_context)

    def _matches_context(self, request_context: object) -> bool:
        expected_channel = self._metadata_string("channel")
        expected_session_id = self._metadata_string("session_id")
        expected_workspace = self._metadata_string("workspace_name")
        if (
            expected_channel is None
            and expected_session_id is None
            and expected_workspace is None
        ):
            return True
        channel = getattr(request_context, "channel", "")
        session_id = getattr(request_context, "session_id", "")
        metadata = getattr(request_context, "metadata", {})
        workspace_name = getattr(request_context, "workspace_name", "")
        if expected_channel is not None and channel != expected_channel:
            return False
        if expected_session_id is not None and session_id != expected_session_id:
            return False
        if expected_workspace is not None:
            event_workspace = workspace_name or (
                metadata.get("workspace_name") if isinstance(metadata, dict) else None
            )
            if event_workspace != expected_workspace:
                return False
        return True

    def _metadata_string(self, key: str) -> str | None:
        value = self.metadata.get(key)
        return value if isinstance(value, str) and value else None
