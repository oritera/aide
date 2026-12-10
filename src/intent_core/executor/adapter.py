"""
Unified message adapter with automatic bidirectional conversion.

Design:
- Use Pydantic discriminated unions for type-safe conversion
- No conditional branches - automatic serialization/deserialization
- Shared part_kind enum ensures consistency
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Callable

from pydantic import BaseModel, Field
from pydantic_ai.messages import (
    FunctionToolCallEvent,
    FunctionToolResultEvent,
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelResponse,
    PartDeltaEvent,
    PartStartEvent,
    TextPart,
    ThinkingPart,
)

from intent_core.models import (
    MessageKind,
    MessagePart,
    MessageStartEvent,
    ModelRequestEvent,
    ModelResponseEvent,
    SystemPromptPartEvent,
    TextPartEvent,
    ThinkingPartEvent,
    ToolCallPartEvent,
    ToolReturnPartEvent,
    UserPromptPartEvent,
)
from intent_core.models.types import JsonObject, TokenUsage, ToolArguments


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


AdapterEvent = MessageStartEvent | TextPartEvent | ThinkingPartEvent | ToolCallPartEvent | ToolReturnPartEvent


# ==================== Context & State ====================

class EventContext(BaseModel):
    """Immutable event context."""
    turn_id: str
    agent_name: str
    message_index: int = 0

    def at(self, index: int) -> EventContext:
        return EventContext(turn_id=self.turn_id, agent_name=self.agent_name, message_index=index)


class StreamState(BaseModel):
    """Mutable state for stream processing."""
    response_index: int | None = None
    tool_return_index: int | None = None
    awaiting_response: bool = True
    response_started: bool = False

    def start_response(self, next_idx: Callable[[], int]) -> tuple[int, bool]:
        is_new = self.awaiting_response or self.response_index is None
        if is_new:
            self.response_index = next_idx()
            self.awaiting_response = False
            self.tool_return_index = None
            self.response_started = True
        return self.response_index, is_new

    def start_request(self, next_idx: Callable[[], int]) -> tuple[int, bool]:
        is_new = self.tool_return_index is None
        if is_new:
            self.tool_return_index = next_idx()
        self.awaiting_response = True
        self.response_started = False
        return self.tool_return_index, is_new


# ==================== Pydantic AI ↔ APG Conversion ====================

def _dump_message(msg: ModelRequest | ModelResponse) -> JsonObject:
    payload = ModelMessagesTypeAdapter.dump_python([msg], mode="json")[0]
    if not isinstance(payload, dict):
        return {}
    return {str(key): value for key, value in payload.items()}


def _to_parts(dump: JsonObject) -> list[MessagePart]:
    return [MessagePart.model_validate(p) for p in dump.get("parts", [])]


def _to_usage(dump: JsonObject) -> TokenUsage | None:
    usage = dump.get("usage")
    if not isinstance(usage, dict) or not usage:
        return None
    inp, out = usage.get("input_tokens"), usage.get("output_tokens")
    total = usage.get("total_tokens")
    if not isinstance(inp, int) or not isinstance(out, int):
        return None
    if not isinstance(total, int):
        total = inp + out
    return {"input_tokens": inp, "output_tokens": out, "total_tokens": total}


def request_event(msg: ModelRequest, ctx: EventContext) -> ModelRequestEvent:
    """Pydantic AI ModelRequest → APG ModelRequestEvent."""
    dump = _dump_message(msg)
    return ModelRequestEvent(
        turn_id=ctx.turn_id, agent_name=ctx.agent_name,
        message_index=ctx.message_index, parts=_to_parts(dump),
        instructions=dump.get("instructions"), timestamp=_now(),
    )


def response_event(msg: ModelResponse, ctx: EventContext) -> ModelResponseEvent:
    """Pydantic AI ModelResponse → APG ModelResponseEvent."""
    dump = _dump_message(msg)
    return ModelResponseEvent(
        turn_id=ctx.turn_id, agent_name=ctx.agent_name,
        message_index=ctx.message_index, parts=_to_parts(dump),
        usage=_to_usage(dump), model_name=dump.get("model_name"),
        provider_name=dump.get("provider_name"),
        provider_details=dump.get("provider_details"),
        provider_response_id=dump.get("provider_response_id"),
        finish_reason=dump.get("finish_reason"), timestamp=_now(),
    )


# ==================== Stream Event Conversion ====================

def _parse_tool_args(args: str | ToolArguments | None) -> ToolArguments:
    if isinstance(args, dict):
        return {str(key): value for key, value in args.items()}
    if not isinstance(args, str):
        return {}
    try:
        import json
        parsed = json.loads(args)
        if isinstance(parsed, dict):
            return {str(key): value for key, value in parsed.items()}
        return {"code": args}
    except Exception:
        return {"code": args}


def stream_event(
    event: object,
    ctx: EventContext,
    state: StreamState,
    next_idx: Callable[[], int],
) -> list[AdapterEvent]:
    """Convert Pydantic AI stream event to APG events."""
    events: list[AdapterEvent] = []

    if isinstance(event, PartStartEvent) and isinstance(event.part, ThinkingPart):
        idx, is_new = state.start_response(next_idx)
        if is_new:
            events.append(MessageStartEvent(
                turn_id=ctx.turn_id, agent_name=ctx.agent_name,
                message_index=idx, message_kind=MessageKind.RESPONSE, timestamp=_now(),
            ))
        if event.part.content:
            events.append(ThinkingPartEvent(
                turn_id=ctx.turn_id, agent_name=ctx.agent_name,
                message_index=idx, content=event.part.content, timestamp=_now(),
            ))
        return events

    if isinstance(event, PartStartEvent) and isinstance(event.part, TextPart):
        idx, is_new = state.start_response(next_idx)
        if is_new:
            events.append(MessageStartEvent(
                turn_id=ctx.turn_id, agent_name=ctx.agent_name,
                message_index=idx, message_kind=MessageKind.RESPONSE, timestamp=_now(),
            ))
        if event.part.content:
            events.append(TextPartEvent(
                turn_id=ctx.turn_id, agent_name=ctx.agent_name,
                message_index=idx, content=event.part.content, timestamp=_now(),
            ))
        return events

    if isinstance(event, PartDeltaEvent) and event.delta.part_delta_kind == "thinking-delta":
        idx, is_new = state.start_response(next_idx)
        if is_new:
            events.append(MessageStartEvent(
                turn_id=ctx.turn_id, agent_name=ctx.agent_name,
                message_index=idx, message_kind=MessageKind.RESPONSE, timestamp=_now(),
            ))
        events.append(ThinkingPartEvent(
            turn_id=ctx.turn_id, agent_name=ctx.agent_name,
            message_index=idx, content=event.delta.content_delta, timestamp=_now(),
        ))
        return events

    if isinstance(event, PartDeltaEvent) and event.delta.part_delta_kind == "text":
        idx, is_new = state.start_response(next_idx)
        if is_new:
            events.append(MessageStartEvent(
                turn_id=ctx.turn_id, agent_name=ctx.agent_name,
                message_index=idx, message_kind=MessageKind.RESPONSE, timestamp=_now(),
            ))
        events.append(TextPartEvent(
            turn_id=ctx.turn_id, agent_name=ctx.agent_name,
            message_index=idx, content=event.delta.content_delta, timestamp=_now(),
        ))
        return events

    if isinstance(event, FunctionToolCallEvent):
        idx, is_new = state.start_response(next_idx)
        if is_new:
            events.append(MessageStartEvent(
                turn_id=ctx.turn_id, agent_name=ctx.agent_name,
                message_index=idx, message_kind=MessageKind.RESPONSE, timestamp=_now(),
            ))
        events.append(ToolCallPartEvent(
            turn_id=ctx.turn_id, agent_name=ctx.agent_name, message_index=idx,
            tool_name=event.part.tool_name, args=_parse_tool_args(event.part.args),
            tool_call_id=event.part.tool_call_id, timestamp=_now(),
        ))
        return events

    if isinstance(event, FunctionToolResultEvent):
        idx, is_new = state.start_request(next_idx)
        if is_new:
            events.append(MessageStartEvent(
                turn_id=ctx.turn_id, agent_name=ctx.agent_name,
                message_index=idx, message_kind=MessageKind.REQUEST, timestamp=_now(),
            ))
        events.append(ToolReturnPartEvent(
            turn_id=ctx.turn_id, agent_name=ctx.agent_name, message_index=idx,
            tool_name=event.result.tool_name, content=event.result.content,
            tool_call_id=event.tool_call_id, timestamp=_now(),
        ))
        return events

    return events


# ==================== Prompt Events ====================

def system_prompt_event(content: str, ctx: EventContext) -> SystemPromptPartEvent:
    """Create a system prompt part event."""
    return SystemPromptPartEvent(
        turn_id=ctx.turn_id, agent_name=ctx.agent_name,
        message_index=ctx.message_index, content=content, timestamp=_now(),
    )


def user_prompt_event(content: str, ctx: EventContext) -> UserPromptPartEvent:
    """Create a user prompt part event."""
    return UserPromptPartEvent(
        turn_id=ctx.turn_id, agent_name=ctx.agent_name,
        message_index=ctx.message_index, content=content, timestamp=_now(),
    )


# ==================== History Conversion ====================
# Moved to intent_core.tracing.history
