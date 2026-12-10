"""Throughput test for SessionIndexSink — verifies burst writes complete within flush budget."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest
from sqlmodel import Session, SQLModel

from intent_core.models.event import (
    BaseEvent,
    EventRequestContext,
    EventType,
    SessionMetadataEvent,
    ExecutionCompleteEvent,
)
from intent_core.runtime.event import EventBus
from intent_core.tracing.models import EventRecord
from intent_core.tracing.record import Recorder
from intent_claw.session.index_sink import SessionIndexSink
from intent_claw.store import get_workspace_engine
from intent_claw.workspace.db import SessionRecord


def _init_db(workspace: Path) -> None:
    """Create the sessions table in a fresh workspace DB."""
    engine = get_workspace_engine(workspace)
    SQLModel.metadata.create_all(engine, tables=[SessionRecord.__table__])


def _make_event(session_id: str, event_cls=SessionMetadataEvent, **kwargs) -> BaseEvent:
    """Create a minimal event with request context bound."""
    if "session_id" not in kwargs and "session_id" in event_cls.model_fields:
        kwargs["session_id"] = session_id
    event = event_cls(**kwargs)
    event.bind_request_context(EventRequestContext(
        channel="test",
        session_id=session_id,
        metadata={},
    ))
    return event


def _make_record(event: BaseEvent) -> EventRecord:
    return EventRecord(
        event_type=type(event).__name__,
        session_id="test",
        timestamp="2026-01-01T00:00:00",
        data=event.model_dump(mode="json"),
    )


class TestSinkThroughput:
    """Verify SessionIndexSink handles burst writes without blocking."""

    def test_100_events_under_1_second(self, tmp_path: Path) -> None:
        """100 sequential on_record calls should complete well under 1s."""
        workspace = tmp_path / ".aide"
        _init_db(workspace)
        sink = SessionIndexSink(workspace)

        events = []
        for i in range(100):
            sid = f"sess-{i:04d}"
            event = _make_event(sid, SessionMetadataEvent, task_id=f"task-{i}")
            events.append((sid, event))

        t0 = time.monotonic()
        for sid, event in events:
            sink.on_record(sid, _make_record(event), event=event)
        elapsed = time.monotonic() - t0

        assert elapsed < 1.0, f"100 events took {elapsed:.2f}s (expected <1s)"

        # Verify all rows written
        engine = get_workspace_engine(workspace)
        with Session(engine) as s:
            count = len(s.query(SessionRecord).all())
        assert count == 100

    def test_repeated_updates_same_session(self, tmp_path: Path) -> None:
        """50 updates to the same session_id should reuse the cached row."""
        workspace = tmp_path / ".aide"
        _init_db(workspace)
        sink = SessionIndexSink(workspace)

        sid = "sess-repeated"
        for i in range(50):
            event = _make_event(sid, SessionMetadataEvent, task_id=f"task-{i}")
            sink.on_record(sid, _make_record(event), event=event)

        engine = get_workspace_engine(workspace)
        with Session(engine) as s:
            row = s.get(SessionRecord, sid)
        assert row is not None
        assert row.task_id == "task-49"  # last update wins

    def test_session_reused_across_calls(self, tmp_path: Path) -> None:
        """The SQLAlchemy Session object should be created once and reused."""
        workspace = tmp_path / ".aide"
        _init_db(workspace)
        sink = SessionIndexSink(workspace)

        assert sink._session is None
        event = _make_event("sess-1", SessionMetadataEvent, task_id="t1")
        sink.on_record("sess-1", _make_record(event), event=event)
        first_session = sink._session
        assert first_session is not None

        event2 = _make_event("sess-2", SessionMetadataEvent, task_id="t2")
        sink.on_record("sess-2", _make_record(event2), event=event2)
        assert sink._session is first_session  # same object


class TestEventBusThroughput:
    """End-to-end: EventBus → Recorder → SessionIndexSink under burst load."""

    @pytest.mark.asyncio
    async def test_burst_50_events_flush_within_budget(self, tmp_path: Path) -> None:
        """Publish 50 events through EventBus and flush within 5s budget."""
        workspace = tmp_path / ".aide"
        _init_db(workspace)

        bus = EventBus()
        sink = SessionIndexSink(workspace)
        recorder = Recorder(session_id="burst-test", graph_name="test", sinks=[sink], event_bus=bus)
        recorder.start()

        try:
            for i in range(50):
                event = _make_event(
                    f"sess-{i:04d}",
                    SessionMetadataEvent,
                    task_id=f"task-{i}",
                )
                bus.publish(event)

            t0 = time.monotonic()
            await bus.flush(timeout=5.0)
            flush_elapsed = time.monotonic() - t0

            assert flush_elapsed < 5.0, f"flush took {flush_elapsed:.2f}s (budget=5s)"
        finally:
            recorder.stop()
            await bus.shutdown()

        # Verify all 50 sessions indexed
        engine = get_workspace_engine(workspace)
        with Session(engine) as s:
            count = len(s.query(SessionRecord).all())
        assert count == 50

