"""SSE formatting and streaming for workspace sessions."""

from __future__ import annotations

import asyncio
import json as _json
from datetime import datetime, timezone

from intent_core.models.event import EventRequestContext
from intent_core.aop.event_pb2 import Event as AOPEvent
from google.protobuf.json_format import MessageToJson


def _event_context_target(ctx: EventRequestContext | None) -> str:
    if ctx is None:
        return ""
    return ctx.session_id


def format_sse_event(event) -> str | None:
    """Convert intent_core event to SSE string."""
    from intent_core.models import (
        ExecutionGraphEvent,
        MtpToolCallStartEvent,
        MtpToolCallCompleteEvent,
    )

    if isinstance(event, AOPEvent):
        payload = MessageToJson(
            event,
            preserving_proto_field_name=False,
            ensure_ascii=False,
            indent=None,
        )
        return f"event: aop\ndata: {payload}\n\n"

    if isinstance(event, MtpToolCallStartEvent):
        payload = {
            "call_id": event.call_id,
            "parent_call_id": event.parent_call_id,
            "call_depth": event.call_depth,
            "qualified_name": event.qualified_name,
            "tool_name": event.tool_name,
            "namespace": event.namespace,
            "toolset": event.toolset,
            "infra_type": event.infra_type,
            "cwd": event.cwd,
            "args": event.args,
            "kwargs": event.kwargs,
            "channel": event.channel,
            "session_id": event.session_id,
            "started_at": datetime.now(timezone.utc).isoformat(),
            "status": "running",
        }
        return f"event: mtp_tool_call\ndata: {_json.dumps(payload, ensure_ascii=False)}\n\n"
    elif isinstance(event, MtpToolCallCompleteEvent):
        payload = {
            "call_id": event.call_id,
            "parent_call_id": event.parent_call_id,
            "call_depth": event.call_depth,
            "qualified_name": event.qualified_name,
            "tool_name": event.tool_name,
            "namespace": event.namespace,
            "toolset": event.toolset,
            "infra_type": event.infra_type,
            "cwd": event.cwd,
            "args": event.args,
            "kwargs": event.kwargs,
            "result": event.result,
            "duration_ms": event.duration_ms,
            "error": event.error,
            "channel": event.channel,
            "session_id": event.session_id,
            "finished_at": datetime.now(timezone.utc).isoformat(),
            "status": "error" if event.error else "done",
        }
        return f"event: mtp_tool_call_done\ndata: {_json.dumps(payload, ensure_ascii=False)}\n\n"
    elif isinstance(event, ExecutionGraphEvent):
        payload = {
            "timestamp": event.timestamp,
            "execution_id": event.execution_id,
            "session_id": event.session_id,
            "event_name": event.event_name,
            "kind": event.kind,
            "phase": event.phase,
            "entity_id": event.entity_id,
            "parent_id": event.parent_id,
            "node_id": event.node_id,
            "label": event.label,
            "status": event.status,
            "data": event.data,
        }
        return f"event: {event.event_name}\ndata: {_json.dumps(payload, ensure_ascii=False, default=str)}\n\n"

    from intent_core.models.event import TaskCustomEvent
    if isinstance(event, TaskCustomEvent):
        payload = {'task_name': event.task_name, 'event_name': event.event_name, 'data': event.data}
        return f"event: task_event\ndata: {_json.dumps(payload, ensure_ascii=False)}\n\n"

    return None


async def sse_generator(event_bus, target: str, context_bus):
    """Async generator that yields SSE-formatted events for a session stream."""
    from intent_core.models import (
        ExecutionGraphEvent,
        MtpToolCallStartEvent, MtpToolCallCompleteEvent,
    )
    from intent_core.models.event import TaskCustomEvent

    stream = event_bus.stream(
        filter=lambda e: isinstance(e, (
            AOPEvent,
            ExecutionGraphEvent,
            MtpToolCallStartEvent, MtpToolCallCompleteEvent,
            TaskCustomEvent,
        ))
    )
    try:
        async for event in stream:
            if isinstance(event, AOPEvent):
                event_target = event.session_id
                if event_target != target:
                    continue
                formatted = format_sse_event(event)
                if formatted:
                    yield formatted
                continue
            if isinstance(event, (MtpToolCallStartEvent, MtpToolCallCompleteEvent)):
                event_target = _event_context_target(event.request_context)
                if event_target != target:
                    continue
            elif isinstance(event, ExecutionGraphEvent):
                event_target = _event_context_target(event.request_context)
                if event_target != target:
                    continue
            elif isinstance(event, TaskCustomEvent):
                event_target = _event_context_target(event.request_context)
                if event_target != target:
                    continue

            formatted = format_sse_event(event)
            if formatted:
                yield formatted
    except asyncio.CancelledError:
        pass
    finally:
        stream.stop()
