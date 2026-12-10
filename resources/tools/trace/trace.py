"""Read-only trace tools."""

from __future__ import annotations

from mtp.core.docgen import namespace, tool, toolset

from intent_claw.tools.trace import (
    trace_events as _trace_events,
    trace_evidence as _trace_evidence,
    trace_summary as _trace_summary,
)
from intent_core.tracing.analysis import JsonMap

namespace("aide")
toolset("trace")


@tool()
def trace_summary(*, session_id: str | None = None) -> JsonMap:
    """Read session trace counts, ids, status, and warnings."""
    return _trace_summary(session_id=session_id)


@tool()
def trace_evidence(
    *,
    session_id: str | None = None,
    node_id: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> JsonMap:
    """Read node, tool-call, report, and evaluation evidence."""
    return _trace_evidence(
        session_id=session_id,
        node_id=node_id,
        limit=limit,
        offset=offset,
    )


@tool()
def trace_events(
    *,
    session_id: str | None = None,
    node_id: str | None = None,
    turn_id: str | None = None,
    event_types: list[str] | None = None,
    limit: int = 50,
    offset: int = 0,
    include_payload: bool = False,
) -> JsonMap:
    """Read filtered raw trace events."""
    return _trace_events(
        session_id=session_id,
        node_id=node_id,
        turn_id=turn_id,
        event_types=event_types,
        limit=limit,
        offset=offset,
        include_payload=include_payload,
    )


__all__ = ["trace_summary", "trace_evidence", "trace_events"]
