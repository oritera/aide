from __future__ import annotations

from intent_claw.session.manager import SessionManager
from intent_core.tracing.models import EventRecord


def test_session_load_does_not_synthesize_subagent_notifications(tmp_path):
    manager = SessionManager(tmp_path)
    manager.append_event(
        "cli:parent",
        EventRecord(
            event_type="SessionMetadataEvent",
            session_id="cli:parent",
            timestamp="2026-04-06T12:00:00+00:00",
            data={
                "session_id": "cli:parent",
                "created_at": "2026-04-06T12:00:00+00:00",
            },
        ),
    )
    manager.append_event(
        "cli:parent",
        EventRecord(
            event_type="SubagentSpawnedEvent",
            session_id="cli:parent",
            timestamp="2026-04-06T12:00:01+00:00",
            data={
                "session_id": "child-1",
                "parent_session_id": "cli:parent",
                "description": "Research auth flow",
            },
        ),
    )
    manager.append_event(
        "cli:parent",
        EventRecord(
            event_type="SubagentResultEvent",
            session_id="cli:parent",
            timestamp="2026-04-06T12:00:02+00:00",
            data={
                "session_id": "child-1",
                "parent_session_id": "cli:parent",
                "status": "completed",
                "message": "Found the root cause",
            },
        ),
    )

    session = manager.load("cli:parent")

    assert session is not None
    assert session.messages == []
