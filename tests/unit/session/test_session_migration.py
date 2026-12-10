from __future__ import annotations

import json

from intent_core.tracing.models import EventRecord


def test_merge_split_session_files_merges_companion_events(tmp_path):
    from intent_claw.session.manager import SessionManager
    from intent_claw.session.migration import merge_split_session_files

    manager = SessionManager(tmp_path)
    session_id = "task:asset-discovery:2026-04-02"

    # Write a SessionMetadataEvent as the session's anchor record
    manager.append_event(session_id, EventRecord(
        event_type="SessionMetadataEvent",
        session_id=session_id,
        timestamp="2026-04-02T02:42:10.000000",
        data={"session_id": session_id, "created_at": "2026-04-02T02:42:10.000000"},
    ))

    companion_id = "3411b602-025e-4eb8-954c-3edef73b5833"
    manager.append_event(companion_id, EventRecord(
        event_type="ExecutionGraphEvent",
        session_id=companion_id,
        timestamp="2026-04-02T02:42:11.776437",
        data={
            "execution_id": "exec-1",
            "session_id": session_id,
            "timestamp": "2026-04-01T18:42:04.757754+00:00",
            "event_name": "execution.started",
            "kind": "execution",
            "phase": "started",
            "entity_id": "exec-1",
            "parent_id": None,
            "node_id": None,
            "label": "ralphloop",
            "status": "running",
            "data": {"graph_name": "ralphloop", "total_steps": 4},
        },
    ))
    manager.append_event(companion_id, EventRecord(
        event_type="ConversationTurnStartEvent",
        session_id=companion_id,
        timestamp="2026-04-02T02:42:12.661570",
        data={
            "turn_id": "turn-1",
            "agent_name": "PydanticExecutor",
            "user_prompt": "<prompt><user-message>start asset-discovery</user-message></prompt>",
            "timestamp": "2026-04-01T18:42:04.757754+00:00",
        },
    ))

    stats = merge_split_session_files(tmp_path)

    assert stats.candidate_files == 1
    assert stats.migrated_files == 1
    assert stats.merged_events == 2
    assert stats.archived_files == 1

    canonical_records = manager.read_event_records(session_id)
    execution_events = [
        record
        for record in canonical_records
        if record.event_type == "ExecutionGraphEvent"
    ]
    agent_events = [
        record
        for record in canonical_records
        if record.event_type == "ConversationTurnStartEvent"
    ]
    assert len(execution_events) == 1
    assert len(agent_events) == 1

    archived = manager.layout.conflicts_root / "split_session_archive" / "3411b602-025e-4eb8-954c-3edef73b5833.jsonl"
    assert archived.exists()
    assert json.loads(archived.read_text(encoding="utf-8").splitlines()[0])["event_type"] == "ExecutionGraphEvent"


def test_read_event_records_migrates_nested_turn_messages_to_top_level(tmp_path):
    from intent_claw.session.manager import SessionManager

    manager = SessionManager(tmp_path)
    session_id = "sess:migrate-inline"

    manager.append_event(session_id, EventRecord(
        event_type="ConversationTurnStartEvent",
        session_id=session_id,
        timestamp="2026-04-15T00:00:00Z",
        data={
            "turn_id": "turn-1",
            "agent_name": "CodexExecutor",
            "user_prompt": "hello",
            "timestamp": "2026-04-15T00:00:00Z",
        },
    ))
    manager.append_event(session_id, EventRecord(
        event_type="TextPartEvent",
        session_id=session_id,
        timestamp="2026-04-15T00:00:01Z",
        data={
            "turn_id": "turn-1",
            "agent_name": "CodexExecutor",
            "message_kind": "response",
            "content": "partial",
            "timestamp": "2026-04-15T00:00:01Z",
        },
    ))
    manager.append_event(session_id, EventRecord(
        event_type="ConversationTurnCompleteEvent",
        session_id=session_id,
        timestamp="2026-04-15T00:00:02Z",
        data={
            "turn_id": "turn-1",
            "agent_name": "CodexExecutor",
            "total_messages": 2,
            "messages": [
                {
                    "message_kind": "request",
                    "parts": [{"part_kind": "user-prompt", "content": "hello"}],
                    "timestamp": "2026-04-15T00:00:00Z",
                },
                {
                    "message_kind": "response",
                    "parts": [{"part_kind": "text", "content": "world"}],
                    "timestamp": "2026-04-15T00:00:02Z",
                },
            ],
            "timestamp": "2026-04-15T00:00:02Z",
        },
    ))

    records = manager.read_event_records(session_id)

    assert [record.event_type for record in records] == [
        "ConversationTurnStartEvent",
        "ModelRequestEvent",
        "ModelResponseEvent",
        "ConversationTurnCompleteEvent",
    ]
    assert records[1].data["parts"][0]["content"] == "hello"
    assert records[2].data["parts"][0]["content"] == "world"
    assert "messages" not in records[-1].data

    raw_lines = manager._path(session_id).read_text(encoding="utf-8").splitlines()
    assert "TextPartEvent" not in "".join(raw_lines)
    assert '"messages"' not in raw_lines[-1]
