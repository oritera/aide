"""Message history extraction and conversion."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Iterable

from pydantic_ai.messages import (
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelResponse,
)

from intent_core.models.event import (
    MessageKind,
    MessagePart,
    ModelRequestEvent,
    ModelResponseEvent,
)
from intent_core.tracing.reconstitute import reconstitute_event

_MESSAGE_EVENT_TYPES = {"ModelRequestEvent", "ModelResponseEvent"}


def extract_message_history(
    records: Iterable[tuple[str, dict]],
) -> list[ModelRequestEvent | ModelResponseEvent]:
    """Extract message events from (event_type, data) pairs.

    Data-source agnostic -- works with (event_type, data) pairs from any source.
    """
    result: list[ModelRequestEvent | ModelResponseEvent] = []
    for event_type, data in records:
        if event_type not in _MESSAGE_EVENT_TYPES:
            continue
        event = reconstitute_event(event_type, data)
        if isinstance(event, (ModelRequestEvent, ModelResponseEvent)):
            result.append(event)
    return result


def request_prompt_text(event: ModelRequestEvent) -> str:
    """Extract the visible user prompt text from a request event."""
    parts = event.parts or []
    texts = [
        str(part.content)
        for part in parts
        if part.part_kind == "user-prompt" and isinstance(part.content, str) and part.content
    ]
    return "".join(texts)


def response_text(event: ModelResponseEvent) -> str:
    """Extract the visible assistant text from a response event."""
    parts = event.parts or []
    texts = [
        str(part.content)
        for part in parts
        if part.part_kind == "text" and isinstance(part.content, str) and part.content
    ]
    return "".join(texts)


def visible_turn_texts(
    events: Iterable[ModelRequestEvent | ModelResponseEvent],
    *,
    fallback_user_prompt: str = "",
) -> tuple[str, str]:
    """Extract visible user/assistant text for a turn from message events."""
    user_text = fallback_user_prompt
    assistant_text = ""
    for event in events:
        if isinstance(event, ModelRequestEvent) and not user_text:
            prompt_text = request_prompt_text(event)
            if prompt_text:
                user_text = prompt_text
        elif isinstance(event, ModelResponseEvent):
            text = response_text(event)
            if text:
                assistant_text = text
    return user_text, assistant_text


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def messages_to_events(
    messages: list[dict[str, str]],
) -> list[ModelRequestEvent | ModelResponseEvent]:
    """Convert simple [{role, content}] session messages to APG message events.

    Synthesises ModelRequestEvent (user-prompt) and ModelResponseEvent (text) parts.
    """
    events: list[ModelRequestEvent | ModelResponseEvent] = []
    for idx, msg in enumerate(messages):
        role = msg.get("role", "")
        content = msg.get("content", "")
        if not content:
            continue

        ts = _now()
        if role == "user":
            events.append(ModelRequestEvent(
                turn_id="session",
                agent_name="session",
                message_index=idx,
                parts=[MessagePart(part_kind="user-prompt", content=content)],
                timestamp=ts,
            ))
        elif role == "assistant":
            events.append(ModelResponseEvent(
                turn_id="session",
                agent_name="session",
                message_index=idx,
                parts=[MessagePart(part_kind="text", content=content)],
                timestamp=ts,
            ))
    return events


def events_to_pydantic_history(
    events: list[ModelRequestEvent | ModelResponseEvent],
) -> list[ModelRequest | ModelResponse]:
    """Convert APG events to pydantic-ai message_history.

    Moved from executor/adapter.py for consolidation.
    """
    raw = []
    for evt in events:
        if isinstance(evt, ModelRequestEvent):
            d: dict = {"kind": "request", "parts": [p.model_dump(exclude_none=True) for p in evt.parts]}
            if evt.instructions:
                d["instructions"] = evt.instructions
            raw.append(d)
        elif isinstance(evt, ModelResponseEvent):
            d = {"kind": "response", "parts": [p.model_dump(exclude_none=True) for p in evt.parts]}
            if evt.model_name:
                d["model_name"] = evt.model_name
            raw.append(d)
    return ModelMessagesTypeAdapter.validate_python(raw)
