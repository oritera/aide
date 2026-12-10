"""
Event serialization protocol for WebSocket transport.

Uses the same EventRecord format as the JSONL Recorder so that
live WebSocket events and saved history files share one schema:

    {"event_type": "<ClassName>", "session_id": "...", "timestamp": "...", "data": {...}}
"""

import json
from datetime import datetime, timezone

from google.protobuf.json_format import MessageToDict
from google.protobuf.message import Message
from pydantic import BaseModel

from intent_core.aop.event_pb2 import Event as AOPEvent
from intent_core.models.events import BaseEvent


def _event_data(event: BaseModel | Message) -> dict:
    if isinstance(event, Message):
        return MessageToDict(event, preserving_proto_field_name=False)
    return event.model_dump(mode="json")


def _event_session_id(event: BaseModel | Message, fallback: str = "") -> str:
    if isinstance(event, AOPEvent) and event.session_id:
        return event.session_id

    if isinstance(event, BaseEvent):
        request_context = event.request_context
        if request_context is not None and request_context.session_id:
            return request_context.session_id

    payload = _event_data(event)
    session_id = payload.get("session_id")
    if not session_id:
        session_id = payload.get("sessionId")
    if isinstance(session_id, str) and session_id:
        return session_id

    return fallback


def serialize_event(event: BaseModel | Message, session_id: str = "") -> str:
    """
    Serialize an event to JSON string matching the EventRecord JSONL format.
    """
    return json.dumps(
        {
            "event_type": (
                "AOPEvent" if isinstance(event, AOPEvent) else type(event).__name__
            ),
        "session_id": _event_session_id(event, session_id),
        "timestamp": datetime.now(timezone.utc).isoformat(),
            "data": _event_data(event),
        },
        ensure_ascii=False,
    )
