import json

from google.protobuf.timestamp_pb2 import Timestamp

from intent_core.aop import content_pb2, event_pb2
from intent_core.models.event import EventRequestContext, TextPartEvent
from intent_core.web.protocol import serialize_event


def test_serialize_pydantic_event_uses_request_context_session() -> None:
    event = TextPartEvent(
        turn_id="turn-1",
        agent_name="deepseek",
        message_index=0,
        content="hello",
        timestamp="2026-08-13T00:00:00Z",
    )
    event.bind_request_context(EventRequestContext(session_id="session-1"))

    payload = json.loads(serialize_event(event))

    assert payload["event_type"] == "TextPartEvent"
    assert payload["session_id"] == "session-1"
    assert payload["data"]["content"] == "hello"


def test_serialize_native_aop_event_as_history_envelope() -> None:
    emitted_at = Timestamp()
    emitted_at.FromJsonString("2026-08-13T00:00:00Z")
    event = event_pb2.Event(
        id="event-1",
        emitted_at=emitted_at,
        session_id="session-2",
        emitter="deepseek",
        seq=1,
        message=content_pb2.Message(
            id="message-1",
            role="assistant",
            content=[content_pb2.Content(text=content_pb2.TextContent(text="PONG"))],
        ),
    )

    payload = json.loads(serialize_event(event))

    assert payload["event_type"] == "AOPEvent"
    assert payload["session_id"] == "session-2"
    assert payload["data"]["sessionId"] == "session-2"
    assert payload["data"]["message"]["content"][0]["text"]["text"] == "PONG"


def test_agent_response_renders_runtime_error_before_empty_data() -> None:
    from intent_core.models.agent import AgentResponse

    response = AgentResponse(data={}, error="provider failed")

    assert response.to_markdown() == "provider failed"
