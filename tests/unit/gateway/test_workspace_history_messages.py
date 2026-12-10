from __future__ import annotations

from types import SimpleNamespace

from intent_core.tracing.models import EventRecord

from intent_claw.gateway.routes import workspace as workspace_routes
from intent_claw.models.history import ExecutionEventView
from intent_claw.models.session import Session


class _FakeSessionManager:
    def __init__(self, records):
        self._records = records

    def read_event_records(self, _sid: str):
        return self._records


def test_load_session_history_rebuilds_visible_messages_from_events(monkeypatch) -> None:
    records = [
        EventRecord(
            event_type="ConversationTurnStartEvent",
            timestamp="2026-04-02T14:00:00Z",
            data={"turn_id": "turn-1", "user_prompt": "latest request"},
        ),
        EventRecord(
            event_type="ModelResponseEvent",
            timestamp="2026-04-02T14:00:01Z",
            data={
                "turn_id": "turn-1",
                "agent_name": "PydanticExecutor",
                "message_index": 1,
                "message_kind": "response",
                "parts": [{"part_kind": "text", "content": "final reply"}],
                "timestamp": "2026-04-02T14:00:01Z",
            },
        ),
    ]
    monkeypatch.setattr(
        "intent_claw.gateway.services.session_service.session_manager",
        lambda _name, _mgr: _FakeSessionManager(records),
    )
    session = Session(
        id="sess-1",
        messages=[
            {"role": "user", "content": "stale request"},
            {"role": "assistant", "content": "Checkpoint boundary reached"},
        ],
        created_at="2026-04-02T14:00:00Z",
    )

    history = workspace_routes._load_session_history(
        "ws1",
        "sess-1",
        SimpleNamespace(),
        session,
    )

    assert history.session.messages == [
        {"role": "user", "content": "latest request"},
        {"role": "assistant", "content": "final reply"},
    ]
    assert history.mtp_tool_calls == []
    assert history.execution_events == []
    assert len(history.events) == 2


def test_load_session_history_ignores_non_event_records(monkeypatch) -> None:
    """Non-event records from older formats are skipped in event-only JSONL."""
    records = [
        EventRecord(
            event_type="ConversationTurnStartEvent",
            timestamp="2026-04-02T14:00:00Z",
            data={"turn_id": "turn-1", "user_prompt": "checkpoint prompt"},
        ),
        EventRecord(
            event_type="ModelResponseEvent",
            timestamp="2026-04-02T14:00:01Z",
            data={
                "turn_id": "turn-1",
                "agent_name": "PydanticExecutor",
                "message_index": 1,
                "message_kind": "response",
                "parts": [{"part_kind": "text", "content": "checkpoint response"}],
                "timestamp": "2026-04-02T14:00:01Z",
            },
        ),
    ]
    monkeypatch.setattr(
        "intent_claw.gateway.services.session_service.session_manager",
        lambda _name, _mgr: _FakeSessionManager(records),
    )
    session = Session(
        id="sess-2",
        messages=[],
        created_at="2026-04-02T14:00:00Z",
    )

    history = workspace_routes._load_session_history(
        "ws1",
        "sess-2",
        SimpleNamespace(),
        session,
    )

    # Only event-derived messages, no pre-event-format message records
    assert history.session.messages == [
        {"role": "user", "content": "checkpoint prompt"},
        {"role": "assistant", "content": "checkpoint response"},
    ]
    assert history.mtp_tool_calls == []
    assert history.execution_events == []
    assert len(history.events) == 2


def test_load_session_history_uses_top_level_message_events_for_tool_turns(monkeypatch) -> None:
    records = [
        EventRecord(
            event_type="ConversationTurnStartEvent",
            timestamp="2026-04-02T14:00:00Z",
            data={"turn_id": "turn-1", "user_prompt": "latest request"},
        ),
        EventRecord(
            event_type="ModelRequestEvent",
            timestamp="2026-04-02T14:00:00Z",
            data={
                "turn_id": "turn-1",
                "agent_name": "CodexExecutor",
                "message_index": 0,
                "message_kind": "request",
                "parts": [{"part_kind": "user-prompt", "content": "latest request"}],
                "timestamp": "2026-04-02T14:00:00Z",
            },
        ),
        EventRecord(
            event_type="ModelResponseEvent",
            timestamp="2026-04-02T14:00:01Z",
            data={
                "turn_id": "turn-1",
                "agent_name": "CodexExecutor",
                "message_index": 1,
                "message_kind": "response",
                "parts": [{"part_kind": "tool-call", "tool_name": "python_exec", "tool_call_id": "call-1", "args": {"code": "print('hi')"}}],
                "timestamp": "2026-04-02T14:00:01Z",
            },
        ),
        EventRecord(
            event_type="ModelRequestEvent",
            timestamp="2026-04-02T14:00:02Z",
            data={
                "turn_id": "turn-1",
                "agent_name": "CodexExecutor",
                "message_index": 2,
                "message_kind": "request",
                "parts": [{"part_kind": "tool-return", "tool_name": "python_exec", "tool_call_id": "call-1", "content": {"stdout": "hi\\n", "stderr": "", "result": None}}],
                "timestamp": "2026-04-02T14:00:02Z",
            },
        ),
        EventRecord(
            event_type="ModelResponseEvent",
            timestamp="2026-04-02T14:00:03Z",
            data={
                "turn_id": "turn-1",
                "agent_name": "CodexExecutor",
                "message_index": 3,
                "message_kind": "response",
                "parts": [{"part_kind": "text", "content": "final reply"}],
                "timestamp": "2026-04-02T14:00:03Z",
            },
        ),
        EventRecord(
            event_type="ConversationTurnCompleteEvent",
            timestamp="2026-04-02T14:00:04Z",
            data={
                "turn_id": "turn-1",
                "agent_name": "CodexExecutor",
                "total_messages": 4,
            },
        ),
    ]
    monkeypatch.setattr(
        "intent_claw.gateway.services.session_service.session_manager",
        lambda _name, _mgr: _FakeSessionManager(records),
    )
    session = Session(
        id="sess-3",
        messages=[],
        created_at="2026-04-02T14:00:00Z",
    )

    history = workspace_routes._load_session_history(
        "ws1",
        "sess-3",
        SimpleNamespace(),
        session,
    )

    assert history.session.messages == [
        {"role": "user", "content": "latest request"},
        {"role": "assistant", "content": "final reply"},
    ]
    assert len(history.events) == 6


def test_load_session_history_accepts_null_execution_graph_parent_and_node(monkeypatch) -> None:
    records = [
        EventRecord(
            event_type="ExecutionGraphEvent",
            timestamp="2026-04-02T14:00:05Z",
            data={
                "execution_id": "exec-1",
                "session_id": "api:task:__default__",
                "timestamp": "2026-04-02T14:00:05Z",
                "event_name": "execution.completed",
                "kind": "execution",
                "phase": "completed",
                "entity_id": "exec-1",
                "parent_id": None,
                "node_id": None,
                "label": "ralphloop",
                "status": "error",
                "data": {"success": False},
            },
        ),
    ]
    monkeypatch.setattr(
        "intent_claw.gateway.services.session_service.session_manager",
        lambda _name, _mgr: _FakeSessionManager(records),
    )
    session = Session(
        id="task:__default__",
        messages=[],
        created_at="2026-04-02T14:00:00Z",
    )

    history = workspace_routes._load_session_history(
        "ws1",
        "task:__default__",
        SimpleNamespace(),
        session,
    )

    assert len(history.execution_events) == 1
    assert history.execution_events[0].parent_id is None
    assert history.execution_events[0].node_id is None


def test_load_session_history_ignores_malformed_tool_and_turn_records(monkeypatch) -> None:
    records = [
        EventRecord(
            event_type="MtpToolCallStartEvent",
            timestamp="2026-04-02T14:00:00Z",
            data={"call_id": "call-bad", "args": None},
        ),
        EventRecord(
            event_type="ConversationTurnStartEvent",
            timestamp="2026-04-02T14:00:01Z",
            data={"turn_id": None, "user_prompt": None},
        ),
    ]
    monkeypatch.setattr(
        "intent_claw.gateway.services.session_service.session_manager",
        lambda _name, _mgr: _FakeSessionManager(records),
    )
    session = Session(
        id="sess-malformed",
        messages=[{"role": "user", "content": "existing message"}],
        created_at="2026-04-02T14:00:00Z",
    )

    history = workspace_routes._load_session_history(
        "ws1",
        "sess-malformed",
        SimpleNamespace(),
        session,
    )

    assert history.session.messages == [{"role": "user", "content": "existing message"}]
    assert history.mtp_tool_calls == []
    assert history.execution_events == []
    assert [event.event_type for event in history.events] == [
        "MtpToolCallStartEvent",
        "ConversationTurnStartEvent",
    ]


def test_load_session_history_deduplicates_replayed_execution_graph_records(monkeypatch) -> None:
    graph_record = EventRecord(
        event_type="ExecutionGraphEvent",
        timestamp="2026-04-02T14:00:00Z",
        data={
            "timestamp": "2026-04-02T14:00:00Z",
            "execution_id": "exec-1",
            "session_id": "sess-graph",
            "event_name": "node.started",
            "kind": "node",
            "phase": "started",
            "entity_id": "node-1",
            "parent_id": "",
            "node_id": "node-1",
            "label": "Node 1",
            "status": "running",
            "data": {"attempt": 1},
        },
    )
    records = [graph_record, graph_record]
    monkeypatch.setattr(
        "intent_claw.gateway.services.session_service.session_manager",
        lambda _name, _mgr: _FakeSessionManager(records),
    )
    session = Session(id="sess-graph", messages=[], created_at="2026-04-02T14:00:00Z")

    history = workspace_routes._load_session_history(
        "ws1",
        "sess-graph",
        SimpleNamespace(),
        session,
    )

    assert len(history.events) == 1
    assert len(history.execution_events) == 1
    assert history.execution_events[0].entity_id == "node-1"


def test_load_session_history_deduplicates_checkpoint_and_ignores_empty_feedback(
    monkeypatch,
) -> None:
    records = [
        EventRecord(
            event_type="CheckpointSubmittedEvent",
            timestamp="2026-04-02T14:00:00Z",
            data={
                "entity_id": "cp-1",
                "kind": "checkpoint",
                "title": "first title",
                "content": "initial content",
                "options": ["approve"],
                "source_node_id": "node-1",
            },
        ),
        EventRecord(
            event_type="CheckpointSubmittedEvent",
            timestamp="2026-04-02T14:00:01Z",
            data={
                "entity_id": "cp-1",
                "kind": "checkpoint",
                "title": "duplicate title",
                "content": "duplicate content",
                "options": ["reject"],
                "source_node_id": "node-2",
            },
        ),
        EventRecord(
            event_type="CheckpointFeedbackEvent",
            timestamp="2026-04-02T14:00:02Z",
            data={"entity_id": "cp-1", "feedback": ""},
        ),
        EventRecord(
            event_type="CheckpointFeedbackEvent",
            timestamp="2026-04-02T14:00:03Z",
            data={"entity_id": "", "feedback": "missing checkpoint id"},
        ),
        EventRecord(
            event_type="CheckpointFeedbackEvent",
            timestamp="2026-04-02T14:00:04Z",
            data={"entity_id": "cp-1", "feedback": "needs revision"},
        ),
    ]
    monkeypatch.setattr(
        "intent_claw.gateway.services.session_service.session_manager",
        lambda _name, _mgr: _FakeSessionManager(records),
    )
    session = Session(id="sess-cp", messages=[], created_at="2026-04-02T14:00:00Z")

    history = workspace_routes._load_session_history(
        "ws1",
        "sess-cp",
        SimpleNamespace(),
        session,
    )

    assert len(history.session.checkpoints) == 1
    checkpoint = history.session.checkpoints[0]
    assert checkpoint.entity_id == "cp-1"
    assert checkpoint.title == "first title"
    assert checkpoint.content == "initial content"
    assert checkpoint.human_feedback == "needs revision"


