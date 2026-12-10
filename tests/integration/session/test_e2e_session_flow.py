"""End-to-end session management verification.

Validates the unified session architecture:
- EventBus → WorkspaceRecorder → DB SessionRecord (index only)
- EventBus → Recorder → SessionManager.append_event → JSONL (events)
- AgentLoop → SessionManager.save → JSONL (messages + metadata)
- JSONL is the single source of truth
- DB index can be rebuilt from JSONL via reindex
- No agent_events table exists
"""

from __future__ import annotations

import json

import pytest

from intent_core.models.event import (
    ClawOutboundEvent,
    ExecutionCompleteEvent,
    MessagePart,
    ModelRequestEvent,
    OutboundKind,
)
from intent_core.runtime.aio import run_sync
from intent_core.runtime.event import EventBus
from intent_core.tracing.models import EventRecord
from intent_claw.context import (
    ContextAwareEventBus,
    RequestContext,
    _current_request,
)
from intent_claw.session.index_sink import SessionIndexSink as WorkspaceRecorder
from intent_claw.session.index import SessionIndexStore
from intent_claw.session.manager import SessionManager
from intent_claw.store import get_workspace_engine, init_workspace_db
from intent_claw.workspace.db import SessionRecord
from intent_claw.workspace.layout import ensure_workspace_layout


class TestEndToEndSessionFlow:
    """Full lifecycle: publish events → verify DB index + JSONL → reindex."""

    def test_full_session_lifecycle(self, tmp_path):
        ensure_workspace_layout(tmp_path)
        init_workspace_db(tmp_path)

        # ── 1. Setup ────────────────────────────────────────────────
        from intent_core.tracing.record import Recorder
        from intent_claw.session.index_sink import SessionIndexSink

        eb = EventBus()
        index_sink = SessionIndexSink(workspace=tmp_path)
        recorder = Recorder(session_id="", graph_name="workspace", sinks=[index_sink])
        recorder.attach(eb)
        ctx_bus = ContextAwareEventBus(eb)
        index_sink._context_bus = ctx_bus
        recorder.start()

        # ── 2. Publish events via EventBus ──────────────────────────
        ctx_token = _current_request.set(
            RequestContext(channel="e2e", session_id="verify-001"),
        )
        ctx_bus.publish(ModelRequestEvent(
            turn_id="t1", agent_name="test", message_index=0,
            parts=[MessagePart(part_kind="user-prompt", content="hello")],
            timestamp="2026-04-04T00:00:00",
        ))
        ctx_bus.publish(ClawOutboundEvent(
            channel="e2e", session_id="verify-001",
            content="world", kind=OutboundKind.FINAL,
        ))
        ctx_bus.publish(ExecutionCompleteEvent(step_count=1, success=True))
        run_sync(eb.flush(), timeout=3.0)
        _current_request.reset(ctx_token)

        # ── 3. Verify: DB has SessionRecord, no agent_events table ──
        from sqlalchemy import inspect
        from sqlmodel import Session as DBSession

        engine = get_workspace_engine(tmp_path)
        inspector = inspect(engine)
        tables = inspector.get_table_names()
        assert "sessions" in tables
        assert "agent_events" not in tables

        with DBSession(engine) as s:
            row = s.get(SessionRecord, "verify-001")
        assert row is not None
        assert row.status == "completed"
        assert row.result == "world"

        # ── 4. Write events to JSONL (event-only format) ────────────
        sm = SessionManager(tmp_path)
        sm.append_event("e2e:verify-001", EventRecord(
            event_type="SessionMetadataEvent",
            session_id="e2e:verify-001",
            timestamp="2026-04-04T00:00:00",
            data={
                "session_id": "e2e:verify-001",
                "created_at": "2026-04-04T00:00:00",
                "task_id": "task-e2e",
                "trigger": "manual",
            },
        ))
        sm.append_event("e2e:verify-001", EventRecord(
            event_type="ConversationTurnStartEvent",
            session_id="e2e:verify-001",
            timestamp="2026-04-04T00:00:01",
            data={
                "turn_id": "t1", "agent_name": "test",
                "user_prompt": "hello",
                "timestamp": "2026-04-04T00:00:01",
            },
        ))
        sm.append_event("e2e:verify-001", EventRecord(
            event_type="ConversationTurnCompleteEvent",
            session_id="e2e:verify-001",
            timestamp="2026-04-04T00:00:02",
            data={
                "turn_id": "t1", "agent_name": "test",
                "total_messages": 2,
                "messages": [
                    {"message_kind": "request", "parts": [{"content": "hello"}]},
                    {"message_kind": "response", "parts": [{"content": "world"}]},
                ],
                "timestamp": "2026-04-04T00:00:02",
            },
        ))

        # ── 5. Verify JSONL content (all events) ──────────────────
        jsonl_path = sm._path("e2e:verify-001")
        assert jsonl_path.exists()

        with jsonl_path.open() as f:
            lines = [l.strip() for l in f if l.strip()]
        raw_records = [json.loads(line) for line in lines]
        assert all(isinstance(record.get("event_type"), str) and record.get("event_type") for record in raw_records)

        # Read back session from events
        loaded = sm.load("e2e:verify-001")
        assert loaded is not None
        assert len(loaded.messages) == 2
        assert loaded.messages[0] == {"role": "user", "content": "hello"}
        assert loaded.messages[1] == {"role": "assistant", "content": "world"}
        assert loaded.task_id == "task-e2e"

        # Read back event records
        events = sm.read_event_records("e2e:verify-001")
        assert len(events) == 5

        # ── 6. Reindex from JSONL ───────────────────────────────────
        index = SessionIndexStore(tmp_path)
        index.delete_session("e2e:verify-001")
        assert index.get_session("e2e:verify-001") is None

        stats = index.reindex_from_manager(sm)
        assert stats.created == 1

        reindexed = index.get_session("e2e:verify-001")
        assert reindexed is not None
        assert reindexed.task_id == "task-e2e"
        assert reindexed.source == "manual"

        recorder.stop()
        run_sync(eb.shutdown(), timeout=3.0)
