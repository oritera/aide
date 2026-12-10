"""Tests for session reindex: iter_session_metadata → reindex_from_manager pipeline."""

from __future__ import annotations

import pytest

from intent_claw.session.manager import SessionManager
from intent_claw.workspace.layout import ensure_workspace_layout
from intent_core.tracing.models import EventRecord


def _write_metadata_event(manager: SessionManager, session_id: str, **kwargs) -> None:
    """Helper: write a SessionMetadataEvent to JSONL."""
    data = {"session_id": session_id, "created_at": "2025-01-01T00:00:00", **kwargs}
    manager.append_event(session_id, EventRecord(
        event_type="SessionMetadataEvent",
        session_id=session_id,
        timestamp="2025-01-01T00:00:00",
        data=data,
    ))


class TestIterSessionMetadata:
    """Verify iter_session_metadata yields metadata from JSONL files."""

    def test_yields_metadata_from_jsonl(self, tmp_path):
        ensure_workspace_layout(tmp_path)
        manager = SessionManager(tmp_path)

        _write_metadata_event(manager, "task:scan:abc123", task_id="task-001", trigger="cron")
        _write_metadata_event(manager, "api:chat42", trigger="manual")

        results = list(manager.iter_session_metadata())
        assert len(results) == 2

        meta_ids = {meta.get("id") for _, meta in results}
        assert "task:scan:abc123" in meta_ids
        assert "api:chat42" in meta_ids

    def test_skips_empty_and_malformed_files(self, tmp_path):
        ensure_workspace_layout(tmp_path)
        manager = SessionManager(tmp_path)

        _write_metadata_event(manager, "valid:session")

        # Create empty file
        (manager.sessions_root / "empty.jsonl").write_text("")
        # Create malformed file
        (manager.sessions_root / "bad.jsonl").write_text("not json\n")
        # Create file without event_type
        (manager.sessions_root / "notype.jsonl").write_text('{"id": "x"}\n')

        results = list(manager.iter_session_metadata())
        assert len(results) == 1
        assert results[0][1].get("id") == "valid:session"

    def test_preserves_parent_session_id(self, tmp_path):
        ensure_workspace_layout(tmp_path)
        manager = SessionManager(tmp_path)

        _write_metadata_event(
            manager,
            "subagent:child",
            parent_session_id="cli:parent",
            trigger="subagent",
        )

        loaded = manager.load("subagent:child")
        assert loaded is not None
        assert loaded.parent_session_id == "cli:parent"

        results = list(manager.iter_session_metadata())
        assert results[0][1]["parent_session_id"] == "cli:parent"

    def test_load_requires_exact_canonical_session_id(self, tmp_path):
        ensure_workspace_layout(tmp_path)
        manager = SessionManager(tmp_path)

        _write_metadata_event(manager, "persistent-live", task_id="task-001", trigger="manual")

        loaded = manager.load("persistent-live")
        assert loaded is not None
        assert loaded.id == "persistent-live"


class TestReindexFromManager:
    """Verify reindex_from_manager rebuilds DB index from JSONL files."""

    def test_reindex_populates_db_from_jsonl(self, tmp_path):
        from intent_claw.session.index import SessionIndexStore
        from intent_claw.store import init_workspace_db

        ensure_workspace_layout(tmp_path)
        init_workspace_db(tmp_path)
        manager = SessionManager(tmp_path)

        _write_metadata_event(manager, "task:scan:abc123", task_id="task-001", trigger="cron")
        _write_metadata_event(manager, "api:chat42", trigger="manual")

        index = SessionIndexStore(tmp_path)
        stats = index.reindex_from_manager(manager)

        assert stats.scanned == 2
        assert stats.created == 2
        assert stats.errors == 0

        r1 = index.get_session("task:scan:abc123")
        assert r1 is not None
        assert r1.task_id == "task-001"
        assert r1.source == "cron"

        r2 = index.get_session("api:chat42")
        assert r2 is not None
        assert r2.source == "manual"

    def test_reindex_is_idempotent(self, tmp_path):
        from intent_claw.session.index import SessionIndexStore
        from intent_claw.store import init_workspace_db

        ensure_workspace_layout(tmp_path)
        init_workspace_db(tmp_path)
        manager = SessionManager(tmp_path)

        _write_metadata_event(manager, "idempotent:session", task_id="task-x", trigger="manual")

        index = SessionIndexStore(tmp_path)

        stats1 = index.reindex_from_manager(manager)
        assert stats1.created == 1

        stats2 = index.reindex_from_manager(manager)
        assert stats2.created == 0
        assert stats2.skipped == 1

    def test_reindex_updates_changed_metadata(self, tmp_path):
        from intent_claw.session.index import SessionIndexStore
        from intent_claw.store import init_workspace_db

        ensure_workspace_layout(tmp_path)
        init_workspace_db(tmp_path)
        manager = SessionManager(tmp_path)

        _write_metadata_event(manager, "update:session", trigger="manual")

        index = SessionIndexStore(tmp_path)
        index.reindex_from_manager(manager)

        # Append updated metadata event
        _write_metadata_event(manager, "update:session", trigger="manual", task_id="task-new")

        stats = index.reindex_from_manager(manager)
        assert stats.updated == 1

        row = index.get_session("update:session")
        assert row is not None
        assert row.task_id == "task-new"


class TestNoAgentEventsTable:
    """Verify agent_events table is not created by WorkspaceRecorder."""

    def test_workspace_db_has_no_agent_events_table(self, tmp_path):
        from sqlalchemy import inspect
        from intent_core.runtime.event import EventBus
        from intent_claw.session.index_sink import SessionIndexSink as WorkspaceRecorder
        from intent_claw.store import get_workspace_engine, init_workspace_db

        init_workspace_db(tmp_path)
        eb = EventBus()
        recorder = WorkspaceRecorder(workspace=tmp_path)

        engine = get_workspace_engine(tmp_path)
        inspector = inspect(engine)
        tables = inspector.get_table_names()

        assert "sessions" in tables
        assert "agent_events" not in tables


    def test_on_event_writes_session_record_only(self, tmp_path):
        """Publish event → verify only SessionRecord updated, no AgentEventRecord."""
        from sqlalchemy import inspect, text
        from sqlmodel import Session as DBSession
        from intent_core.models.event import MessagePart, ModelRequestEvent
        from intent_core.runtime.event import EventBus
        from intent_core.runtime.aio import run_sync
        from intent_claw.context import (
            ContextAwareEventBus,
            RequestContext,
            _current_request,
        )
        from intent_core.tracing.record import Recorder
        from intent_claw.session.index_sink import SessionIndexSink
        from intent_claw.store import get_workspace_engine, init_workspace_db
        from intent_claw.workspace.db import SessionRecord

        init_workspace_db(tmp_path)
        eb = EventBus()
        index_sink = SessionIndexSink(workspace=tmp_path)
        recorder = Recorder(session_id="", graph_name="workspace", sinks=[index_sink])
        recorder.attach(eb)
        context_bus = ContextAwareEventBus(eb)
        index_sink._context_bus = context_bus
        recorder.start()

        ctx_token = _current_request.set(
            RequestContext(channel="test", session_id="verify42"),
        )
        event = ModelRequestEvent(
            turn_id="t1", agent_name="test", message_index=0,
            parts=[MessagePart(part_kind="user-prompt", content="hi")],
            timestamp="2024-01-01T00:00:00",
        )
        context_bus.publish(event)
        run_sync(eb.flush(), timeout=2.0)

        engine = get_workspace_engine(tmp_path)

        with DBSession(engine) as s:
            row = s.get(SessionRecord, "verify42")
        assert row is not None

        inspector = inspect(engine)
        assert "agent_events" not in inspector.get_table_names()

        _current_request.reset(ctx_token)
