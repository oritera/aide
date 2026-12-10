import json

from google.protobuf.timestamp_pb2 import Timestamp

from intent_core.aop import content_pb2, event_pb2
from intent_claw.gateway.services.sse_service import format_sse_event
from intent_core.models import ExecutionGraphEvent, TextPartEvent


def test_sse_serializes_native_aop_without_legacy_agent_fallback() -> None:
    emitted_at = Timestamp()
    emitted_at.FromJsonString("2026-07-20T00:00:00Z")
    event = event_pb2.Event(
        id="event-1",
        emitted_at=emitted_at,
        session_id="session-1",
        emitter="aiscan",
        seq=1,
        message=content_pb2.Message(
            id="message-1",
            role="assistant",
            content=[content_pb2.Content(text=content_pb2.TextContent(text="hello"))],
        ),
    )
    encoded = format_sse_event(event)
    assert encoded is not None
    assert encoded.startswith("event: aop\ndata: ")
    assert json.loads(encoded.removeprefix("event: aop\ndata: ").removesuffix("\n\n")) == {
        "id": "event-1",
        "emittedAt": "2026-07-20T00:00:00Z",
        "sessionId": "session-1",
        "emitter": "aiscan",
        "seq": "1",
        "message": {
            "id": "message-1",
            "role": "assistant",
            "content": [{"text": {"text": "hello"}}],
        },
    }

    legacy = TextPartEvent(
        turn_id="turn-1",
        agent_name="aiscan",
        message_index=0,
        content="hello",
        timestamp="2026-07-20T00:00:00Z",
    )
    assert format_sse_event(legacy) is None


def test_sse_serializes_execution_graph_event() -> None:
    event = ExecutionGraphEvent(
        timestamp="2026-07-20T00:00:00Z",
        execution_id="exec-1",
        session_id="session-1",
        event_name="node.started",
        kind="node",
        phase="started",
        entity_id="node-1",
        node_id="node-1",
        label="Node 1",
        status="running",
        data={},
    )

    encoded = format_sse_event(event)

    assert encoded is not None
    assert encoded.startswith("event: node.started\n")
