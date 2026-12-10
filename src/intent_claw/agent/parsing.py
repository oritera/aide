"""Stateless parsing helpers — extracted from AgentLoop.

Pure functions for message/event/tool payload construction.
No class state, no side effects.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from intent_core.models.event import (
    MtpToolCallCompleteEvent,
    MtpToolCallStartEvent,
)

if TYPE_CHECKING:
    from intent_core.models.event import ModelRequestEvent, ModelResponseEvent
    from mtp.runtime.hook_payloads import MtpToolCallAfterPayload, MtpToolCallPayload
    from pydantic_ai.messages import ModelRequest, ModelResponse


def conv_id(channel: str, session_id: str) -> str:
    """Build canonical conversation ID."""
    _ = channel
    return session_id


def current_tool_call_target() -> tuple[str, str]:
    """Get (channel, session_id) from the current tool context."""
    from intent_claw.tools.context import get_channel, get_session_id

    channel = get_channel()
    session_id = get_session_id()
    if channel or session_id:
        return channel or "", session_id or ""

    from intent_claw.context import get_request_context

    try:
        ctx = get_request_context()
    except RuntimeError:
        return "", ""
    return ctx.channel, ctx.session_id


def mtp_tool_start_event(payload: "MtpToolCallPayload") -> MtpToolCallStartEvent:
    """Build MtpToolCallStartEvent from typed hook payload."""
    channel, session_id = current_tool_call_target()
    return MtpToolCallStartEvent(
        call_id=payload["call_id"],
        parent_call_id=payload["parent_call_id"],
        call_depth=payload["call_depth"],
        namespace=payload["namespace"],
        toolset=payload["toolset"],
        tool_name=payload["tool_name"],
        qualified_name=payload["qualified_name"],
        infra_type=payload["infra_type"],
        cwd=payload.get("cwd", ""),
        args=payload["args"],
        kwargs=payload["kwargs"],
        channel=channel,
        session_id=session_id,
    )


def mtp_tool_complete_event(payload: "MtpToolCallAfterPayload") -> MtpToolCallCompleteEvent:
    """Build MtpToolCallCompleteEvent from typed hook payload."""
    channel, session_id = current_tool_call_target()
    return MtpToolCallCompleteEvent(
        call_id=payload["call_id"],
        parent_call_id=payload["parent_call_id"],
        call_depth=payload["call_depth"],
        namespace=payload["namespace"],
        toolset=payload["toolset"],
        tool_name=payload["tool_name"],
        qualified_name=payload["qualified_name"],
        infra_type=payload["infra_type"],
        cwd=payload.get("cwd", ""),
        args=payload["args"],
        kwargs=payload["kwargs"],
        result=payload.get("result"),
        error=payload["error"],
        duration_ms=payload["duration_ms"],
        channel=channel,
        session_id=session_id,
    )


def to_pydantic_history(
    events: "list[ModelRequestEvent | ModelResponseEvent] | None",
) -> "list[ModelRequest | ModelResponse] | None":
    """Convert event history to pydantic-ai message format."""
    from intent_core.tracing.history import events_to_pydantic_history

    return events_to_pydantic_history(events) if events else None
